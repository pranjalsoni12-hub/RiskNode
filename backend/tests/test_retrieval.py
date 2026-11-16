"""Phase 2: document chunking, hybrid search, matter tenancy, cleanup and the no-text rule."""

import hashlib
import re

import pytest
from qdrant_client import QdrantClient, models

from db import connect
from ingestion.chunk import CHILD_OVERLAP, CHILD_WORDS, MAX_PARENT_WORDS
from ingestion.embed import DENSE_DIM
from retrieval import collections as mc
from retrieval.chunk_document import chunk_document, parent_spans
from retrieval.encoder import Vectors
from retrieval.hybrid import search
from retrieval.matter_index import close_matter, expire_matters, index_document, parents, search_matter, sweep_orphans
from evals.retrieval_recall import covered_chars, exit_check, gold_units, is_recalled


class HashEncoder:
    """Deterministic bag-of-words stand-in for fastembed: shared words give similar vectors."""

    def _vectors(self, text: str) -> Vectors:
        dense = [0.0] * DENSE_DIM
        counts: dict[int, float] = {}
        for word in re.findall(r"[a-z]+", text.lower()):
            h = int(hashlib.md5(word.encode()).hexdigest(), 16)
            dense[h % DENSE_DIM] += 1.0
            counts[h % 50_000] = counts.get(h % 50_000, 0.0) + 1.0
        dense[0] += 1e-3  # never a zero vector
        return Vectors(dense, models.SparseVector(indices=list(counts), values=list(counts.values())))

    def documents(self, texts):
        return [self._vectors(t) for t in texts]

    def query(self, text):
        return self._vectors(text)


def words(n, prefix="w"):
    return " ".join(f"{prefix}{i}" for i in range(n))


# --- chunking ---------------------------------------------------------------------------

def test_chunks_are_verbatim_slices_with_overlap():
    text = "Preamble here.\n\n" + words(400) + "\n\n  " + words(50, "z") + "  "
    chunks = chunk_document("doc", text)
    assert chunks[0].start == 0
    for c in chunks:
        assert text[c.start : c.end] == text[c.start : c.end].strip()
        assert c.parent_start <= c.start < c.end <= c.parent_end
        assert len(text[c.start : c.end].split()) <= CHILD_WORDS
    first, second = text[chunks[0].start : chunks[0].end].split(), text[chunks[1].start : chunks[1].end].split()
    assert second[:CHILD_OVERLAP] == first[-CHILD_OVERLAP:]
    assert text[chunks[-1].start : chunks[-1].end].endswith("z49")
    assert len({c.id for c in chunks}) == len(chunks)


def test_parents_respect_size_and_article_breaks():
    text = "\n\n".join([words(500, "a"), words(500, "b"), "ARTICLE VII\nTERMINATION", words(30, "c"), words(2000, "d")])
    spans = parent_spans(text)
    assert all(len(text[s.start : s.end].split()) <= MAX_PARENT_WORDS for s in spans)
    assert any(text[s.start :].startswith("ARTICLE VII") for s in spans)
    assert not any("b0" in text[s.start : s.end] and "ARTICLE" in text[s.start : s.end] for s in spans)


def test_children_split_to_fit_token_limit_and_keep_offsets():
    text = "x" * 3000 + " " + words(139)
    chunks = chunk_document("doc", text, count_tokens=lambda t: len(t) // 4 + 2)
    assert all(len(text[c.start : c.end]) // 4 + 2 <= 256 for c in chunks)
    assert chunks[0].start == 0 and max(c.end for c in chunks) == len(text)


# --- payload guard ----------------------------------------------------------------------

def test_payload_guard_rejects_text_and_unknown_keys():
    good = {"matter_id": "m1", "document_id": "d1", "chunk_id": "abc123"}
    assert mc.check_payload(good) == good
    for bad in (
        {**good, "text": "Seller shall indemnify"},
        {"matter_id": "m1", "document_id": "d1"},
        {**good, "chunk_id": "Seller shall indemnify Buyer"},
        {**good, "document_id": "x" * 65},
    ):
        with pytest.raises(mc.PayloadError):
            mc.check_payload(bad)


# --- matter index -----------------------------------------------------------------------

DOC_M1 = (
    "Section 6.1 Conduct of Business. The Company shall conduct its business in the ordinary course.\n\n"
    "Section 7.2 Material Adverse Effect means any change that is materially adverse to the Company.\n\n"
    "Section 8.3 Termination Fee. The Company shall pay Parent a termination fee of $10 million."
)
DOC_M2 = "Section 1.1 Material Adverse Effect excludes pandemics and changes in law."


@pytest.fixture
def env(tmp_path):
    conn = connect(tmp_path / "t.db")
    client = QdrantClient(":memory:")
    for matter, doc, text in (("m1", "d1", DOC_M1), ("m2", "d2", DOC_M2)):
        conn.execute("INSERT INTO matters (id, name, created_at, expires_at) VALUES (?, ?, 0, ?)", (matter, matter, 100.0 if matter == "m2" else None))
        conn.execute(
            "INSERT INTO documents (id, matter_id, filename, data_class, sha256, text, created_at) VALUES (?, ?, 'f', 'private', 's', ?, 0)",
            (doc, matter, text),
        )
    conn.commit()
    encoder = HashEncoder()
    for doc in ("d1", "d2"):
        index_document(conn, client, encoder, doc)
    return conn, client, encoder


def test_search_is_tenant_isolated_and_returns_verbatim_text(env):
    conn, client, encoder = env
    q = [encoder.query("material adverse effect pandemics")]
    for mode in ("rrf", "dense", "bm25"):
        hits = search_matter(conn, client, "m1", q, limit=10, mode=mode)
        assert hits and all(h.document_id == "d1" for h in hits)
        assert all(h.text == DOC_M1[h.start : h.end] and h.parent_text == DOC_M1[h.parent_start : h.parent_end] for h in hits)
    assert len(parents(hits)) == 1  # the small document is a single parent section
    assert all(h.document_id == "d2" for h in search_matter(conn, client, "m2", q, limit=10))


def test_matter_chunks_hold_no_text(env):
    _, client, _ = env
    assert mc.audit_no_text(client) == []
    [point], _ = client.scroll(mc.MATTER_COLLECTION, limit=1, with_payload=True)
    assert set(point.payload) == mc.PAYLOAD_KEYS
    client.set_payload(mc.MATTER_COLLECTION, payload={"text": "leaked clause"}, points=[point.id])
    assert len(mc.audit_no_text(client)) == 1


def test_reindex_is_idempotent(env):
    conn, client, encoder = env
    before = mc.count_points(client, "m1")
    index_document(conn, client, encoder, "d1")
    assert mc.count_points(client, "m1") == before
    assert conn.execute("SELECT COUNT(*) FROM chunks WHERE document_id = 'd1'").fetchone()[0] == before


def test_close_expire_and_orphan_sweep(env):
    conn, client, encoder = env
    assert expire_matters(conn, client, now=50.0) == []
    assert expire_matters(conn, client, now=200.0) == ["m2"]
    assert mc.count_points(client, "m2") == 0
    assert conn.execute("SELECT status FROM matters WHERE id = 'm2'").fetchone()[0] == "closed"
    with pytest.raises(ValueError):
        index_document(conn, client, encoder, "d2")  # closed matters can't be re-indexed

    # A delete that failed after the matter was marked closed leaves orphans; the sweep removes them.
    mc.upsert_chunks(client, "m2", "d2", ["deadbeef"], encoder.documents(["orphan"]))
    mc.upsert_chunks(client, "ghost", "dx", ["cafe"], encoder.documents(["orphan"]))
    assert sweep_orphans(conn, client) == ["ghost", "m2"]
    assert mc.indexed_matters(client) == {"m1"}

    close_matter(conn, client, "m1")
    assert mc.count_points(client) == 0
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0


def test_rrf_fuses_both_retrievers(env):
    _, client, encoder = env
    q = [encoder.query("termination fee"), encoder.query("ordinary course")]
    flt = mc.tenant_filter("m1")
    for mode in ("rrf", "dense", "bm25"):
        points = search(client, mc.MATTER_COLLECTION, q, limit=5, mode=mode, query_filter=flt)
        assert points and all(p.payload["matter_id"] == "m1" for p in points)
    with pytest.raises(ValueError):
        search(client, mc.MATTER_COLLECTION, [], limit=5)


# --- recall metric ----------------------------------------------------------------------

def test_recall_coverage_rules():
    assert covered_chars((100, 200), [(50, 150), (140, 170)]) == 70
    assert is_recalled((100, 200), [(100, 150)])          # 50% of a short span
    assert not is_recalled((100, 200), [(100, 149)])
    assert is_recalled((0, 5000), [(1000, 1250)])          # 250 chars of a long span
    assert not is_recalled((0, 5000), [(0, 100), (5000, 6000)])


def test_gold_units_dedupe_and_skip_unaligned():
    rows = [
        {"contract": "c", "dimension": "deal_protection", "alignment": "exact", "spans": [[1, 9]]},
        {"contract": "c", "dimension": "deal_protection", "alignment": "exact", "spans": [[1, 9], [20, 30]]},
        {"contract": "c", "dimension": "deal_protection", "alignment": "none", "spans": []},
    ]
    assert gold_units(rows) == {("c", "deal_protection"): {(1, 9), (20, 30)}}


def test_exit_check_compares_rrf_with_best_single():
    table = {"macro": {"rrf": {"R@10": 0.7}, "dense": {"R@10": 0.6}, "bm25": {"R@10": 0.72}}}
    assert exit_check(table)["passed"] is False
    table["macro"]["rrf"]["R@10"] = 0.72
    assert exit_check(table)["passed"] is True
