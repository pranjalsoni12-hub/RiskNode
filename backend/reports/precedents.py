"""Deal memory: a precedent log of reviewer decisions, searchable while reviewing other deals.

Written automatically when a reviewer verifies or overrules a finding, or triages it with a
protection or a note. A precedent keeps structured fields and counsel's own words only: the
deal's name, jurisdiction, type and side, the dimension, the model's rating and the reviewer's,
the protection, the recommended action and the note. It never copies quotes or rationale from the
deal's documents (another client's data room), and it is never training data.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Sequence

from app.schemas import PrecedentOut
from rag.signatures import DIMENSION_NAMES
from reports.assemble import matter_profile

RATINGS = {"red": "Red", "amber": "Amber", "green": "Green"}
SEARCH_LIMIT = 100


def _rating(value: str | None) -> str | None:
    return RATINGS.get((value or "").strip().lower())


def record(conn: sqlite3.Connection, finding_id: str, kind: str, *, now: float, protection: str | None = None,
           note: str | None = None, reviewer_rating: str | None = None) -> None:
    """Upsert one precedent inside the caller's transaction (one row per finding and kind)."""
    finding = conn.execute("SELECT * FROM findings WHERE id = ?", (finding_id,)).fetchone()
    matter = conn.execute("SELECT * FROM matters WHERE id = ?", (finding["matter_id"],)).fetchone()
    profile = matter_profile(matter)
    conn.execute(
        "INSERT INTO precedents (id, matter_id, finding_id, kind, deal_name, jurisdiction, deal_type, side, dimension,"
        " rating, reviewer_rating, protection, position, counsel_note, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(finding_id, kind) DO UPDATE SET deal_name = excluded.deal_name, deal_type = excluded.deal_type,"
        " side = excluded.side, reviewer_rating = excluded.reviewer_rating, protection = excluded.protection,"
        " counsel_note = excluded.counsel_note, updated_at = excluded.updated_at",
        (uuid.uuid4().hex, matter["id"], finding_id, kind, matter["name"], matter["jurisdiction"], profile.deal_type,
         profile.side, finding["dimension"], finding["rating"], _rating(reviewer_rating), protection,
         finding["recommended_action"], (note or "").strip() or None, now, now),
    )


def record_triage(conn: sqlite3.Connection, finding_id: str, *, protection: str, note: str | None, now: float) -> None:
    """A triage is a precedent once it carries a protection or a note; clearing both removes it."""
    if protection == "none" and not (note or "").strip():
        conn.execute("DELETE FROM precedents WHERE finding_id = ? AND kind = 'triaged'", (finding_id,))
        return
    record(conn, finding_id, "triaged", now=now, protection=protection, note=note)


def search(conn: sqlite3.Connection, *, q: str | None = None, dimensions: Sequence[str] = (),
           exclude_matter: str | None = None, limit: int = SEARCH_LIMIT) -> list[PrecedentOut]:
    where, params = [], []
    if exclude_matter:
        where.append("matter_id <> ?")
        params.append(exclude_matter)
    if dimensions:
        where.append(f"dimension IN ({','.join('?' * len(dimensions))})")
        params.extend(dimensions)
    for word in (q or "").split()[:8]:
        where.append("(LOWER(deal_name) LIKE ? OR LOWER(position) LIKE ? OR LOWER(COALESCE(counsel_note, '')) LIKE ?)")
        params.extend([f"%{word.lower()}%"] * 3)
    rows = conn.execute(
        f"SELECT * FROM precedents{' WHERE ' + ' AND '.join(where) if where else ''}"
        f" ORDER BY updated_at DESC, id LIMIT ?", (*params, min(limit, SEARCH_LIMIT)))
    return [PrecedentOut(id=r["id"], matter_id=r["matter_id"], deal_name=r["deal_name"], jurisdiction=r["jurisdiction"],
                         deal_type=r["deal_type"], side=r["side"], dimension=r["dimension"],
                         dimension_name=DIMENSION_NAMES.get(r["dimension"], r["dimension"]), kind=r["kind"],
                         rating=r["rating"], reviewer_rating=r["reviewer_rating"], protection=r["protection"],
                         position=r["position"], counsel_note=r["counsel_note"], updated_at=r["updated_at"])
            for r in rows]
