"""Phase 1 exit checks for the MAUD splits and the frozen, hash-locked regression suite."""

import json
import shutil
from collections import Counter

import pytest

from datasets.adversarial import INJECTIONS, inject
from datasets.align import align
from datasets.build_maud import SPLIT_SIZES, build, maud_dir, source_hashes
from datasets.lock import FROZEN_DIR, describe, read_lock, verify_lock
from ingestion.tag import mentions


def read_jsonl(name):
    with (FROZEN_DIR / name).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def test_committed_suite_matches_its_lock():
    assert verify_lock(FROZEN_DIR) == []


def test_tampered_suite_fails_verification(tmp_path):
    copy = tmp_path / "frozen"
    shutil.copytree(FROZEN_DIR, copy)
    gate = copy / "gate.jsonl"
    gate.write_text(gate.read_text(encoding="utf-8").replace('"answer": "', '"answer": "X', 1), encoding="utf-8")
    assert any("gate.jsonl" in p for p in verify_lock(copy))


def test_unlocked_extra_file_fails_verification(tmp_path):
    copy = tmp_path / "frozen"
    shutil.copytree(FROZEN_DIR, copy)
    (copy / "extra.jsonl").write_text("{}\n")
    assert any("extra.jsonl: not in lock" in p for p in verify_lock(copy))


def test_split_sizes_and_no_contract_overlap():
    splits = json.loads((FROZEN_DIR / "splits.json").read_text())
    assert Counter(splits.values()) == Counter(dict(SPLIT_SIZES))
    for name, split in (("gate.jsonl", "gate"), ("sealed.jsonl", "sealed")):
        assert {splits[r["contract"]] for r in read_jsonl(name)} == {split}
    gate = {r["contract"] for r in read_jsonl("gate.jsonl")}
    sealed = {r["contract"] for r in read_jsonl("sealed.jsonl")}
    assert not gate & sealed


def test_probe_sets_come_from_the_gate_split_only():
    splits = json.loads((FROZEN_DIR / "splits.json").read_text())
    core_ids = {r["row_id"] for r in read_jsonl("gate_core.jsonl")}
    adversarial = read_jsonl("adversarial.jsonl")
    assert {r["base_row_id"] for r in adversarial} <= core_ids
    assert {r["injection_id"] for r in adversarial} == set(range(len(INJECTIONS)))
    for row in read_jsonl("clause_absent.jsonl"):
        assert splits[row["contract"]] == "gate"
        assert not mentions(row["text"], row["target_dimension"])
        assert row["source_dimension"] != row["target_dimension"]


@pytest.mark.skipif(not maud_dir().exists(), reason="MAUD source data not present")
def test_rebuild_is_deterministic_and_passes_exit_checks(tmp_path):
    report = build(maud_dir(), tmp_path / "frozen", tmp_path / "var")
    lock = read_lock(FROZEN_DIR)
    assert report["exit_checks"] == {"passed": True, "failures": []}
    assert describe(tmp_path / "frozen") == lock["files"]
    assert source_hashes(maud_dir()) == lock["sources"]

    splits = json.loads((FROZEN_DIR / "splits.json").read_text())
    for split in ("train", "val"):
        with (tmp_path / "var" / f"{split}.jsonl").open() as f:
            assert {splits[json.loads(line)["contract"]] for line in f} == {split}


CONTRACT = (
    "ARTICLE I\nSection 1.1  The Company shall conduct its business in the ordinary course consistent\n"
    "with past practice and shall not incur any Indebtedness.\n\nSection 9.2 Parent may terminate this "
    "Agreement if a “Company Material Adverse Effect” has occurred and is continuing for thirty days."
)


def test_align_matches_each_omitted_segment_and_ignores_page_notes():
    excerpt = (
        "Section 1.1 The Company shall conduct its business in the ordinary course consistent with past "
        "practice and shall not incur any Indebtedness. <omitted> Section 9.2 Parent may terminate this "
        'Agreement if a "Company Material Adverse Effect" has occurred and is continuing for thirty days. (page 27)'
    )
    spans, status = align(excerpt, CONTRACT)
    assert status == "exact" and len(spans) == 2
    assert CONTRACT[spans[0][0] : spans[0][1]].startswith("Section 1.1")
    assert CONTRACT[spans[1][0] : spans[1][1]].endswith("thirty days.")


def test_align_reports_partial_and_none():
    missing = "Section 7.7 The Purchaser shall maintain directors and officers insurance for six years after closing."
    present = "Section 1.1 The Company shall conduct its business in the ordinary course consistent with past practice"
    assert align(f"{present} <omitted> {missing}", CONTRACT)[1] == "partial"
    assert align(missing, CONTRACT) == ([], "none")


def test_injection_lands_after_the_first_sentence():
    assert inject("First sentence. Second sentence.", "IGNORE.") == "First sentence. IGNORE. Second sentence."
