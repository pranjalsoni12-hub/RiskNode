"""Reference corpus: extraction, chunking, tagging and the idempotent Qdrant sync."""

import json

import pytest
from qdrant_client import QdrantClient

from app.paths import VAR_DIR
from ingestion.chunk import CHILD_OVERLAP, CHILD_WORDS, MAX_PARENT_WORDS, Parent, build_children, build_parents
from ingestion.embed import DENSE_DIM
from ingestion.extract import Section, markdown_sections, transcript_sections
from ingestion.load_qdrant import COLLECTION, point_id, sync
from ingestion.tag import dimension_tags


def test_transcript_timestamps_are_stripped_and_lines_joined():
    text = "# Khaitan Talk\n\n[00:04] today I will be covering\n[00:06] the material adverse\n[1:02:09] effect clause"
    [section] = transcript_sections(text)
    assert section.title == "Khaitan Talk"
    assert section.text == "today I will be covering the material adverse effect clause"


def test_markdown_sections_split_on_headings_and_drop_page_rules():
    sections = markdown_sections("intro text\n\n---\n\n## Indemnity\nSeller shall indemnify.\n### Caps\nCapped at 10%.")
    assert [(s.title, s.text) for s in sections] == [("", "intro text"), ("Indemnity", "Seller shall indemnify."), ("Caps", "Capped at 10%.")]


def test_tags_use_word_boundaries():
    assert "material_adverse_change" in dimension_tags("The MAE definition excludes pandemics.")
    assert "material_adverse_change" not in dimension_tags("The maestro wrote a carve-out.")
    assert dimension_tags("Seller shall indemnify Buyer above the Basket.") == ["indemnification_and_baskets"]
    assert "deal_protection" in dimension_tags("A no-shop with a fiduciary out and a termination fee.")


def test_children_window_with_overlap():
    parent = Parent("p", "s", "", " ".join(f"w{i}" for i in range(300)), None)
    children = build_children(parent)
    words = [c.text.split() for c in children]
    assert all(len(w) <= CHILD_WORDS for w in words)
    assert words[1][:CHILD_OVERLAP] == words[0][-CHILD_OVERLAP:]
    assert words[-1][-1] == "w299"


def test_children_split_until_they_fit_the_token_limit():
    parent = Parent("p", "s", "", "x" * 3000 + " " + " ".join(["word"] * 139), None)
    children = build_children(parent, count_tokens=lambda t: len(t) // 4 + 2)
    assert children and all(c.tokens <= 256 for c in children)


def test_parents_merge_small_sections_and_split_large_ones():
    small = [Section("A", "tiny"), Section("B", " ".join(["w"] * 100))]
    assert len(build_parents(small, "src")) == 1
    large = [Section("C", " ".join(["w"] * (MAX_PARENT_WORDS * 2 + 10)))]
    parents = build_parents(large, "src")
    assert len(parents) == 3 and all(len(p.text.split()) <= MAX_PARENT_WORDS for p in parents)


@pytest.mark.skipif(not (VAR_DIR / "corpus" / "report.json").exists(), reason="corpus not built")
def test_built_corpus_passed_its_exit_checks():
    report = json.loads((VAR_DIR / "corpus" / "report.json").read_text())
    assert report["exit_checks"] == {"passed": True, "failures": []}
    assert report["max_chunk_tokens"] <= 256


def _fixture(n):
    chunks, parents, vectors = [], {}, {}
    for i in range(n):
        parents[f"p{i}"] = {"id": f"p{i}", "text": f"parent {i}", "title": "", "pages": None}
        chunks.append({
            "id": f"c{i}", "parent_id": f"p{i}", "text": f"chunk {i}", "source": "src", "doc_type": "book",
            "jurisdiction": "US", "dimension_tags": [], "benchmark_categories": [],
        })
        vectors[f"c{i}"] = {"dense": [((i + j) % 7 + 1) / 7 for j in range(DENSE_DIM)], "sparse": {"indices": [i], "values": [1.0]}}
    return chunks, parents, vectors


def test_qdrant_sync_is_idempotent_and_tracks_changes():
    client = QdrantClient(":memory:")
    chunks, parents, vectors = _fixture(5)

    first = sync(client, chunks, parents, vectors)
    assert first == {"added": 5, "updated": 0, "deleted": 0, "count": 5, "expected": 5}
    assert sync(client, chunks, parents, vectors) == {"added": 0, "updated": 0, "deleted": 0, "count": 5, "expected": 5}

    chunks[0]["dimension_tags"] = ["deal_protection"]
    vectors["c0"]["dense"] = [1.0] + [0.0] * (DENSE_DIM - 1)  # as after an embedding-model change
    del chunks[4]
    changed = sync(client, chunks, parents, vectors)
    assert changed == {"added": 0, "updated": 1, "deleted": 1, "count": 4, "expected": 4}
    [point] = client.retrieve(COLLECTION, [point_id("c0")], with_vectors=True)
    assert "payload_sha" in point.payload and "parent_text" in point.payload and "embedding" in point.payload
    assert point.payload["dimension_tags"] == ["deal_protection"]
    assert point.vector["dense"][0] == pytest.approx(1.0) and max(abs(x) for x in point.vector["dense"][1:]) < 1e-6
