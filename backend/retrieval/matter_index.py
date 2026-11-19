"""Index, search and clean up a matter's documents (SQLite holds text, Qdrant holds vectors).

Cleanup order makes failures safe: a matter is marked closed in SQLite first, then its points
are deleted by filter. If the delete fails, the startup orphan sweep removes the points of any
matter that is not open.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from qdrant_client import QdrantClient

from retrieval import collections as mc
from retrieval.chunk_document import chunk_document
from retrieval.encoder import Encoder, Vectors
from retrieval.hybrid import Mode, search


@dataclass(frozen=True)
class Hit:
    chunk_id: str
    document_id: str
    score: float
    start: int
    end: int
    text: str
    parent_start: int
    parent_end: int
    parent_text: str


def index_document(
    conn: sqlite3.Connection,
    client: QdrantClient,
    encoder: Encoder,
    document_id: str,
    count_tokens: Callable[[str], int] | None = None,
) -> int:
    """(Re)index one stored document. Idempotent: old chunks and points are replaced."""
    row = conn.execute(
        "SELECT d.matter_id, d.text, m.status FROM documents d JOIN matters m ON m.id = d.matter_id WHERE d.id = ?",
        (document_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"document {document_id!r} not found")
    if row["status"] != "open":
        raise ValueError(f"matter {row['matter_id']!r} is closed")
    matter_id, text = row["matter_id"], row["text"]
    chunks = chunk_document(document_id, text, count_tokens)
    vectors = encoder.documents([text[c.start : c.end] for c in chunks]) if chunks else []

    mc.ensure_matter_collection(client)
    mc.delete_points(client, matter_id, document_id)
    with conn:
        conn.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))
        conn.executemany(
            'INSERT INTO chunks (id, matter_id, document_id, position, start, "end", parent_start, parent_end)'
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(c.id, matter_id, document_id, c.position, c.start, c.end, c.parent_start, c.parent_end) for c in chunks],
        )
    return mc.upsert_chunks(client, matter_id, document_id, [c.id for c in chunks], vectors)


def search_matter(
    conn: sqlite3.Connection,
    client: QdrantClient,
    matter_id: str,
    queries: Sequence[Vectors],
    *,
    limit: int,
    mode: Mode = "rrf",
    document_ids: Sequence[str] | None = None,
) -> list[Hit]:
    """Search one matter, optionally limited to some of its documents (the transaction agreement)."""
    points = search(
        client, mc.MATTER_COLLECTION, queries, limit=limit, mode=mode,
        query_filter=mc.tenant_filter(matter_id, document_ids=document_ids), with_payload=["matter_id", "chunk_id"],
    )
    ids = [p.payload["chunk_id"] for p in points if p.payload.get("matter_id") == matter_id]
    if not ids:
        return []
    rows = {
        r["id"]: r
        for r in conn.execute(
            f"SELECT c.*, d.text AS doc_text FROM chunks c JOIN documents d ON d.id = c.document_id"
            f" WHERE c.matter_id = ? AND c.id IN ({','.join('?' * len(ids))})",
            (matter_id, *ids),
        )
    }
    hits = []
    for p in points:
        r = rows.get(p.payload["chunk_id"])
        if r is None:  # point without a chunk row: stale, swept on the next reindex
            continue
        doc = r["doc_text"]
        hits.append(Hit(
            r["id"], r["document_id"], p.score, r["start"], r["end"], doc[r["start"] : r["end"]],
            r["parent_start"], r["parent_end"], doc[r["parent_start"] : r["parent_end"]],
        ))
    return hits


def parents(hits: Sequence[Hit]) -> list[Hit]:
    """Small-to-big: one hit per parent section, in rank order."""
    seen, out = set(), []
    for h in hits:
        key = (h.document_id, h.parent_start)
        if key not in seen:
            seen.add(key)
            out.append(h)
    return out


def close_matter(conn: sqlite3.Connection, client: QdrantClient, matter_id: str, *, now: float | None = None) -> None:
    with conn:
        conn.execute(
            "UPDATE matters SET status = 'closed', closed_at = COALESCE(closed_at, ?) WHERE id = ?",
            (now if now is not None else time.time(), matter_id),
        )
    if client.collection_exists(mc.MATTER_COLLECTION):
        mc.delete_points(client, matter_id)
    with conn:
        conn.execute("DELETE FROM chunks WHERE matter_id = ?", (matter_id,))


def expire_matters(conn: sqlite3.Connection, client: QdrantClient, *, now: float | None = None) -> list[str]:
    now = now if now is not None else time.time()
    expired = [
        r["id"]
        for r in conn.execute("SELECT id FROM matters WHERE status = 'open' AND expires_at IS NOT NULL AND expires_at <= ?", (now,))
    ]
    for matter_id in expired:
        close_matter(conn, client, matter_id, now=now)
    return expired


def sweep_orphans(conn: sqlite3.Connection, client: QdrantClient) -> list[str]:
    """Delete points of every matter that is not open in SQLite (run on startup)."""
    if not client.collection_exists(mc.MATTER_COLLECTION):
        return []
    open_ids = {r["id"] for r in conn.execute("SELECT id FROM matters WHERE status = 'open'")}
    orphans = sorted(mc.indexed_matters(client) - open_ids)
    for matter_id in orphans:
        mc.delete_points(client, matter_id)
    return orphans
