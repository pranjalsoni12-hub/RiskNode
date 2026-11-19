"""Database access shared by the API and workers.

Deployed, the app runs on Neon Postgres (DATABASE_URL; see db/postgres.py). Without it, and for
every caller that passes an explicit path (tests, evals, local tools), it is one SQLite file in
WAL mode. The SQL below is written once, in the dialect both accept.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from app.paths import db_path

# Phases 2-5 tables, the deal memory and the outreach log. Later phases add eval and learning tables
# (architecture.md section 11). Chunk text is never copied out of `documents.text`: chunks
# store character offsets, so every retrieved passage is a verbatim slice of the upload.
SCHEMA = """
CREATE TABLE IF NOT EXISTS matters (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    jurisdiction  TEXT NOT NULL DEFAULT 'US',
    org_region    TEXT,
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    created_at    REAL NOT NULL,
    expires_at    REAL,
    closed_at     REAL
);
CREATE TABLE IF NOT EXISTS documents (
    id            TEXT PRIMARY KEY,
    matter_id     TEXT NOT NULL REFERENCES matters(id),
    filename      TEXT NOT NULL,
    data_class    TEXT NOT NULL CHECK (data_class IN ('public', 'private')),
    doc_type      TEXT NOT NULL DEFAULT 'unknown',
    scope         TEXT NOT NULL DEFAULT 'in_scope' CHECK (scope IN ('in_scope', 'out_of_scope')),
    scope_reason  TEXT,
    sha256        TEXT NOT NULL,
    text          TEXT NOT NULL,
    created_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS documents_matter ON documents(matter_id);
CREATE TABLE IF NOT EXISTS chunks (
    id            TEXT PRIMARY KEY,
    matter_id     TEXT NOT NULL,
    document_id   TEXT NOT NULL REFERENCES documents(id),
    position      INTEGER NOT NULL,
    start         INTEGER NOT NULL,
    "end"         INTEGER NOT NULL,     -- quoted: END is reserved in Postgres
    parent_start  INTEGER NOT NULL,
    parent_end    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_matter ON chunks(matter_id);
CREATE INDEX IF NOT EXISTS chunks_document ON chunks(document_id);
CREATE TABLE IF NOT EXISTS job_queue (
    id            TEXT PRIMARY KEY,
    matter_id     TEXT NOT NULL REFERENCES matters(id),
    kind          TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed')),
    error         TEXT,
    result_json   TEXT,
    created_at    REAL NOT NULL,
    started_at    REAL,
    finished_at   REAL
);
CREATE TABLE IF NOT EXISTS findings (
    id                  TEXT PRIMARY KEY,
    matter_id           TEXT NOT NULL REFERENCES matters(id),
    job_id              TEXT NOT NULL REFERENCES job_queue(id),
    position            INTEGER NOT NULL,
    dimension           TEXT NOT NULL,
    rating              TEXT NOT NULL CHECK (rating IN ('Red', 'Amber', 'Green')),
    rationale           TEXT NOT NULL,
    recommended_action  TEXT NOT NULL,
    clause_found        INTEGER NOT NULL,
    facts_json          TEXT NOT NULL,      -- verified facts with (document_id, start, end)
    answers_json        TEXT NOT NULL,      -- MAUD deal-point answers
    fact_ids_json       TEXT NOT NULL,
    served_by_json      TEXT NOT NULL,      -- internal provenance; never in public DTOs
    certified           INTEGER NOT NULL,
    dropped_facts       INTEGER NOT NULL,
    dropped_answers     INTEGER NOT NULL,
    created_at          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS findings_matter ON findings(matter_id);
CREATE TABLE IF NOT EXISTS hil_events (
    id                 TEXT PRIMARY KEY,
    finding_id         TEXT NOT NULL REFERENCES findings(id),
    action             TEXT NOT NULL CHECK (action IN ('verify', 'overrule', 'flag')),
    corrected_value    TEXT,
    reason             TEXT,
    reviewer           TEXT,
    training_eligible  INTEGER NOT NULL DEFAULT 0,
    created_at         REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS hil_events_finding ON hil_events(finding_id);
CREATE TABLE IF NOT EXISTS reports (
    id               TEXT PRIMARY KEY,
    matter_id        TEXT NOT NULL REFERENCES matters(id),
    job_id           TEXT NOT NULL REFERENCES job_queue(id),
    summary_json     TEXT NOT NULL,      -- checked sentences: text, finding_ids, generated
    summary_dropped  INTEGER NOT NULL,
    gaps_json        TEXT NOT NULL,      -- Missing Documents Schedule at analysis time
    checks_json      TEXT NOT NULL,      -- internal: raw summary and check outcome; never in public DTOs
    created_at       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS reports_matter ON reports(matter_id);
CREATE TABLE IF NOT EXISTS finding_triage (
    finding_id             TEXT PRIMARY KEY REFERENCES findings(id),
    protection             TEXT NOT NULL,   -- cp | cs | specific_warranty | ... (reports/protection.py)
    include_in_disclosure  INTEGER NOT NULL DEFAULT 0,
    note                   TEXT,
    updated_at             REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS requisitions (
    id             TEXT PRIMARY KEY,
    matter_id      TEXT NOT NULL REFERENCES matters(id),
    key            TEXT NOT NULL,           -- checklist item, schedule or expiry key; manual ones are unique
    category       TEXT NOT NULL,
    category_name  TEXT NOT NULL,
    workstream     TEXT NOT NULL,
    priority       TEXT NOT NULL CHECK (priority IN ('high', 'normal', 'low')),
    text           TEXT NOT NULL,
    reference      TEXT,
    source         TEXT NOT NULL CHECK (source IN ('checklist', 'schedule', 'expired', 'finding', 'manual')),
    finding_id     TEXT REFERENCES findings(id),
    status         TEXT NOT NULL CHECK (status IN ('open', 'sent', 'answered', 'received', 'not_provided', 'closed')),
    note           TEXT,
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL,
    UNIQUE (matter_id, key)
);
CREATE INDEX IF NOT EXISTS requisitions_matter ON requisitions(matter_id);
-- Deal memory: reviewer decisions on findings, searchable from other deals. Structured fields and
-- counsel's own words only: no quotes or rationale from a deal's documents. Never training data.
CREATE TABLE IF NOT EXISTS precedents (
    id               TEXT PRIMARY KEY,
    matter_id        TEXT NOT NULL REFERENCES matters(id),
    finding_id       TEXT NOT NULL REFERENCES findings(id),
    kind             TEXT NOT NULL CHECK (kind IN ('verified', 'overruled', 'triaged')),
    deal_name        TEXT NOT NULL,
    jurisdiction     TEXT NOT NULL,
    deal_type        TEXT,
    side             TEXT NOT NULL,
    dimension        TEXT NOT NULL,
    rating           TEXT NOT NULL,
    reviewer_rating  TEXT,                  -- an Overrule's corrected rating, when it is one
    protection       TEXT,
    position         TEXT NOT NULL,         -- the finding's recommended action
    counsel_note     TEXT,                  -- the triage note or the Overrule/Verify reason
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL,
    UNIQUE (finding_id, kind)
);
CREATE INDEX IF NOT EXISTS precedents_dimension ON precedents(dimension);
-- Outreach audit log: every email sent through Postmark (OUTREACH_MODE=live). Never training data.
CREATE TABLE IF NOT EXISTS outreach_log (
    id                    TEXT PRIMARY KEY,
    matter_id             TEXT NOT NULL REFERENCES matters(id),
    idempotency_key       TEXT NOT NULL UNIQUE,
    channel               TEXT NOT NULL CHECK (channel IN ('email')),
    recipient             TEXT NOT NULL,
    subject               TEXT NOT NULL,
    body                  TEXT NOT NULL,
    requisition_ids_json  TEXT NOT NULL,
    status                TEXT NOT NULL CHECK (status IN ('pending', 'sent', 'failed')),
    message_ref           TEXT,
    error                 TEXT,
    created_at            REAL NOT NULL,
    updated_at            REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS outreach_log_matter ON outreach_log(matter_id);
"""

# Columns added after a table was first created: (table, column, definition). `connect` adds any
# that are missing, so an existing database upgrades in place.
_MIGRATIONS = (
    ("job_queue", "progress_json", "TEXT"),
    ("matters", "profile_json", "TEXT"),
)


def migrate(conn: sqlite3.Connection) -> None:
    for table, column, ddl in _MIGRATIONS:
        if column not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    conn.commit()


def database_url() -> str | None:
    """DATABASE_URL when it is set. A malformed value fails loudly but never echoes the URL, which
    carries the password."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return None
    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql") or not parts.hostname:
        raise ValueError("DATABASE_URL must be a postgresql:// connection string")
    return url


def connect(path: Path | str | None = None):
    """Open the app database: an explicit `path` is always SQLite; otherwise DATABASE_URL (Neon
    Postgres) when set, then RISKNODE_DB_PATH."""
    if path is None and (url := database_url()):
        from db import postgres

        return postgres.connect(url)
    return _sqlite(path)


def _sqlite(path: Path | str | None) -> sqlite3.Connection:
    path = Path(path) if path is not None else db_path()
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn
