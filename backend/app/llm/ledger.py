"""Rate limits, token caps and cooldowns for the provider chain, shared across processes.

The API and both workers call the same free-tier providers, so their limits have to be
enforced together. Every decision goes through SQLite with BEGIN IMMEDIATE, which serialises
writers across processes.
"""

from __future__ import annotations

import datetime
import math
import sqlite3
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from app.llm.providers import ProviderSpec

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_provider_state (
    provider       TEXT PRIMARY KEY,
    next_slot_at   REAL NOT NULL DEFAULT 0,
    cooldown_until REAL NOT NULL DEFAULT 0,
    last_error     TEXT
);
CREATE TABLE IF NOT EXISTS llm_usage (
    provider TEXT NOT NULL,
    day      TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    tokens   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (provider, day)
);
CREATE TABLE IF NOT EXISTS llm_token_window (
    provider TEXT NOT NULL,
    at       REAL NOT NULL,
    tokens   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS llm_token_window_provider_at ON llm_token_window(provider, at);
"""

TPM_WINDOW_S = 60.0


def _tpm_wait(conn: sqlite3.Connection, spec: ProviderSpec, at: float, tokens: int, headroom: float) -> float:
    """Seconds after `at` until `tokens` fit the provider's rolling per-minute budget (inf: never)."""
    if not spec.tpm or tokens <= 0:
        return 0.0
    limit = spec.tpm * headroom
    if tokens > limit:
        return math.inf
    rows = conn.execute(
        "SELECT at, tokens FROM llm_token_window WHERE provider = ? AND at > ? ORDER BY at",
        (spec.name, at - TPM_WINDOW_S),
    ).fetchall()
    used = sum(t for _, t in rows)
    if used + tokens <= limit:
        return 0.0
    for sent_at, charged in rows:  # wait for the oldest reservations to age out of the window
        used -= charged
        if used + tokens <= limit:
            return sent_at + TPM_WINDOW_S - at
    return TPM_WINDOW_S


class ProviderLedger:
    def __init__(self, db_path: str | Path, *, clock: Callable[[], float] = time.time):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)

    def now(self) -> float:
        return self._clock()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10, isolation_level=None)

    def _day(self, now: float) -> str:
        return datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).date().isoformat()

    def skip_reason(self, spec: ProviderSpec, cap_headroom: float) -> str | None:
        """Why this provider can't take a call right now, or None if it can."""
        now = self._clock()
        day = self._day(now)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT cooldown_until, last_error FROM llm_provider_state WHERE provider = ?", (spec.name,)
            ).fetchone()
            if row and row[0] > now:
                return f"cooling down {row[0] - now:.0f}s after {row[1]}"

            requests, tokens = conn.execute(
                "SELECT COALESCE(SUM(requests), 0), COALESCE(SUM(tokens), 0) FROM llm_usage "
                "WHERE provider = ? AND day = ?",
                (spec.name, day),
            ).fetchone()
            if spec.daily_request_limit and requests >= spec.daily_request_limit:
                return f"daily request limit reached ({requests}/{spec.daily_request_limit})"
            if spec.daily_token_limit and tokens >= cap_headroom * spec.daily_token_limit:
                return f"daily token cap reached ({tokens}/{spec.daily_token_limit})"

            if spec.monthly_token_limit:
                (month_tokens,) = conn.execute(
                    "SELECT COALESCE(SUM(tokens), 0) FROM llm_usage WHERE provider = ? AND day LIKE ?",
                    (spec.name, day[:7] + "-%"),
                ).fetchone()
                if month_tokens >= cap_headroom * spec.monthly_token_limit:
                    return f"monthly token cap reached ({month_tokens}/{spec.monthly_token_limit})"
        return None

    def _send_at(self, conn: sqlite3.Connection, spec: ProviderSpec, now: float, tokens: int, headroom: float) -> float:
        row = conn.execute("SELECT next_slot_at FROM llm_provider_state WHERE provider = ?", (spec.name,)).fetchone()
        slot = max(now, row[0] if row else 0.0)
        return slot + _tpm_wait(conn, spec, slot, tokens, headroom)

    def slot_wait(self, spec: ProviderSpec, tokens: int = 0, tpm_headroom: float = 0.95) -> float:
        """Read-only: seconds until a call of `tokens` could be sent (inf if it never fits)."""
        now = self._clock()
        with self._connect() as conn:
            return self._send_at(conn, spec, now, tokens, tpm_headroom) - now

    def reserve_slot(
        self, spec: ProviderSpec, max_wait_s: float, tokens: int = 0, tpm_headroom: float = 0.95
    ) -> float | None:
        """Claim the provider's next request slot and, for TPM-limited providers, `tokens` of its
        per-minute budget (prompt + max_tokens), in one transaction.

        Returns the seconds to wait before sending, or None (nothing reserved) when that is
        further away than max_wait_s, so the caller can move to the next provider instead.
        """
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            send_at = self._send_at(conn, spec, now, tokens, tpm_headroom)
            wait = send_at - now
            if wait > max_wait_s:
                conn.execute("ROLLBACK")
                return None
            conn.execute(
                "INSERT INTO llm_provider_state (provider, next_slot_at) VALUES (?, ?) "
                "ON CONFLICT(provider) DO UPDATE SET next_slot_at = excluded.next_slot_at",
                (spec.name, send_at + spec.min_interval_s),
            )
            if spec.tpm and tokens > 0:
                conn.execute("DELETE FROM llm_token_window WHERE provider = ? AND at < ?", (spec.name, now - 2 * TPM_WINDOW_S))
                conn.execute(
                    "INSERT INTO llm_token_window (provider, at, tokens) VALUES (?, ?, ?)", (spec.name, send_at, int(tokens))
                )
            conn.execute(
                "INSERT INTO llm_usage (provider, day, requests) VALUES (?, ?, 1) "
                "ON CONFLICT(provider, day) DO UPDATE SET requests = requests + 1",
                (spec.name, self._day(now)),
            )
            conn.execute("COMMIT")
            return wait
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def record_tokens(self, provider: str, tokens: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO llm_usage (provider, day, tokens) VALUES (?, ?, ?) "
                "ON CONFLICT(provider, day) DO UPDATE SET tokens = tokens + excluded.tokens",
                (provider, self._day(self._clock()), int(tokens)),
            )

    def cool_down(self, provider: str, seconds: float, reason: str) -> None:
        until = self._clock() + seconds
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO llm_provider_state (provider, cooldown_until, last_error) VALUES (?, ?, ?) "
                "ON CONFLICT(provider) DO UPDATE SET "
                "cooldown_until = MAX(cooldown_until, excluded.cooldown_until), last_error = excluded.last_error",
                (provider, until, reason),
            )

    def seconds_until_available(self, providers: Iterable[str]) -> float | None:
        """Shortest remaining cooldown among the given providers, as a Retry-After hint."""
        names = list(providers)
        if not names:
            return None
        now = self._clock()
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT cooldown_until FROM llm_provider_state WHERE provider IN ({','.join('?' * len(names))})",
                names,
            ).fetchall()
        remaining = [until - now for (until,) in rows if until > now]
        if len(remaining) < len(names):
            return None  # at least one provider isn't cooling down; it was skipped for caps or throttling
        return min(remaining)

    def usage_today(self, provider: str) -> tuple[int, int]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT requests, tokens FROM llm_usage WHERE provider = ? AND day = ?",
                (provider, self._day(self._clock())),
            ).fetchone()
        return (row[0], row[1]) if row else (0, 0)
