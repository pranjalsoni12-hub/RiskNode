"""The eval dashboards: per-case views, the Rich terminal dashboard and the web export.

Synthetic artifacts in tmp_path only; no LLM, judge or network call, and no deepeval import.
"""

import json
import re
from pathlib import Path

import pytest
from rich.console import Console

from evals.deepeval_rag import dashboard, export_dashboard_data as export
from evals.deepeval_rag.dataset import write_json, write_jsonl
from evals.deepeval_rag.views import ADVISORY, GATED, case_passed, check_rows, failures, load_cases, metric_status

LEAK_SCAN = Path(__file__).resolve().parents[2] / "frontend" / "scripts" / "leak_scan.mjs"
MODEL = "deploy/zai-org/glm-5.3-flash"


def metric(score, reason="because", error=None):
    return {"score": score, "passed": None if score is None else score >= 0.7, "reason": reason, "error": error}


def scored_row(cid, *, side="buy", expected="Red", actual="Red", scores=(0.9, 1.0, 0.2, 0.8), checks=None):
    names = ("Answer Relevancy", "Faithfulness", "Contextual Relevancy", "Legal Correctness")
    return {
        "id": cid, "case_type": "core", "dimension": "deal_protection", "side": side,
        "expected_rating": expected, "actual_rating": actual,
        "config": {"version": "v9", "model": MODEL}, "judge": MODEL, "threshold": 0.7,
        "metrics": {n: metric(s) for n, s in zip(names, scores)},
        "checks": {"rating_match": expected == actual, "agreement_scope": 1.0, "trap_clean": None,
                   "figures_present": 0.5, **(checks or {})},
    }


def result_row(cid, data_class="public"):
    return {
        "id": cid, "question": f"Question {cid}?", "input": f"[Deal Protection; client: buy-side] Question {cid}?",
        "actual_output": "Rating: Amber\nRationale: [E1] the fee is INR 15 crore.", "expected_output": "Rating: Red\nRed.",
        "retrieval_context": ["SECRET CONTEXT TEXT"], "retrieval_sources": [
            {"document": "05_Draft_SPA_NexaPay.pdf", "start": 0, "end": 10},
            {"document": "05_Draft_SPA_NexaPay.pdf", "start": 20, "end": 30},
            {"document": "01_Enterprise_MSA_ApexBank.pdf", "start": 0, "end": 5}],
        "clause_found": True, "guards": ["buy_side_floor"], "served_by": MODEL,
        "config": {"version": "v9", "model": MODEL, "data_class": data_class},
    }


def experiment(version, scope="agreement", top_k=8, cr=0.2, agreement=1.0):
    metrics = {n: {"mean": m, "passed": 1, "failed": 1, "errors": 0, "pass_rate": 0.5}
               for n, m in (("Answer Relevancy", 0.9), ("Faithfulness", 0.99), ("Contextual Relevancy", cr),
                            ("Legal Correctness", 0.6))}
    return {"version": version, "scope": scope, "top_k": top_k, "model": MODEL, "judge": MODEL,
            "timestamp": f"2026-11-21T13:00:0{version[-1]}+00:00", "threshold": 0.7, "cases": 2, "data_class": "public",
            "metrics": metrics, "checks": {"rating_match": {"mean": 0.5, "cases": 2},
                                           "agreement_scope": {"mean": agreement, "cases": 2},
                                           "trap_clean": {"mean": 1.0, "cases": 1},
                                           "figures_present": {"mean": 0.5, "cases": 2}},
            "by_dimension": {}, "by_side": {}}


def write_run(directory, version, scored, results=None, **exp):
    write_jsonl(directory / f"evaluated_results_{version}.jsonl", scored)
    write_jsonl(directory / f"results_{version}.jsonl", results or [result_row(r["id"]) for r in scored])
    write_json(directory / f"experiment_{version}.json", experiment(version, **exp))


@pytest.fixture
def artifacts(tmp_path):
    write_run(tmp_path, "v1", [scored_row("a-pass"), scored_row("b-lenient", actual="Amber")],
              scope="all", cr=0.2, agreement=0.6)
    write_run(tmp_path, "v2", [scored_row("a-pass"), scored_row("b-lenient", scores=(0.9, 1.0, 0.2, 0.3))],
              cr=0.25)
    return tmp_path


# --- views ------------------------------------------------------------------------------------

def test_gated_metrics_leave_contextual_relevancy_advisory():
    assert ADVISORY == ("Contextual Relevancy",)
    assert GATED == ("Answer Relevancy", "Faithfulness", "Legal Correctness")


def test_load_cases_joins_by_id_in_scored_order(artifacts):
    cases = load_cases("v1", artifacts)
    assert [c["id"] for c in cases] == ["a-pass", "b-lenient"]
    assert cases[0]["input"].startswith("[Deal Protection")
    assert cases[0]["data_class"] == "public"
    assert "retrieval_context" not in cases[0] and "guards" not in cases[0]


def test_load_cases_names_the_missing_local_file(tmp_path):
    with pytest.raises(FileNotFoundError, match="results_v7.jsonl not found.*local only"):
        load_cases("v7", tmp_path)


def test_pass_rule_advisory_by_default_and_strict_on_request():
    case = scored_row("x")  # Contextual Relevancy 0.2, the rest pass, rating matches
    assert case_passed(case) and not case_passed(case, strict=True)
    assert failures(case, strict=True) == ["Contextual Relevancy 0.20"]
    assert metric_status("Contextual Relevancy", case["metrics"]["Contextual Relevancy"]) == "advisory"
    assert metric_status("Contextual Relevancy", case["metrics"]["Contextual Relevancy"], strict=True) == "fail"


def test_rating_mismatch_fails_and_errored_metric_is_neither():
    lenient = scored_row("x", actual="Amber")
    assert failures(lenient) == ["rating Amber, expected Red"]
    errored = scored_row("y", scores=(None, 1.0, 0.2, 0.9))
    errored["metrics"]["Answer Relevancy"]["error"] = "timeout"
    assert case_passed(errored)
    assert metric_status("Answer Relevancy", errored["metrics"]["Answer Relevancy"]) == "error"


def test_check_rows_statuses():
    case = scored_row("x", actual="Amber", checks={"agreement_scope": 1.0, "trap_clean": False, "figures_present": 0.0})
    rows = {name: (status, text) for name, _label, status, text in check_rows(case)}
    assert rows["rating_match"] == ("fail", "Amber, expected Red")
    assert rows["agreement_scope"] == ("pass", "100%")
    assert rows["trap_clean"] == ("fail", "ancillary term cited")
    assert rows["figures_present"] == ("fail", "0%")
    assert check_rows(scored_row("y"))[3][2] == "partial"
    assert check_rows(scored_row("z", checks={"trap_clean": None}))[2][2] == "n/a"


# --- terminal dashboard -------------------------------------------------------------------------

def render(artifacts, **kwargs) -> str:
    console = Console(record=True, width=120, color_system=None)
    code = dashboard.render(console, directory=artifacts, **{"version": None, "compare": False, "strict": False,
                                                             **kwargs})
    assert code == 0
    return console.export_text()


def test_cli_collapses_passes_and_opens_failures(artifacts):
    text = render(artifacts, version="v1")
    assert "✓ a-pass (Passed 3/3 gated metrics · rating Red)" in text
    assert "✗ b-lenient · Deal Protection · Buy-side · core" in text
    for heading in ("Input", "Actual Output", "Expected Output", "Status", "Metric", "Score", "Threshold", "Reason"):
        assert heading in text
    assert "⚠ advisory" in text and "rating_match" in text and "Amber, expected Red" in text
    assert "[E1] the fee is INR 15 crore." in text  # brackets in outputs are text, not markup
    assert "Aggregate Metrics · v1" in text and "Passed / Failed / Total" in text
    assert "1/2 cases pass" in text


def test_cli_strict_opens_every_case(artifacts):
    text = render(artifacts, version="v1", strict=True)
    assert "✗ a-pass" in text and "0/2 cases pass" in text


def test_cli_compare_shows_versions_and_deltas(artifacts):
    text = render(artifacts, compare=True)
    assert "Version comparison" in text
    assert "0.250 (+0.050)" in text  # Contextual Relevancy v2 against v1
    assert "100% (+40pp)" in text    # agreement scope
    assert re.search(r"Cases passing\s*│\s*1/2\s*│\s*1/2", text)


def test_cli_without_row_files_shows_the_aggregate(artifacts):
    (artifacts / "results_v2.jsonl").unlink()
    text = render(artifacts, version="v2")
    assert "local only" in text and "Aggregate Metrics · v2" in text


# --- web export ---------------------------------------------------------------------------------

def test_export_copies_named_fields_only(artifacts):
    data = export.build(artifacts)
    assert [v["id"] for v in data["versions"]] == ["v1", "v2"]
    assert [v["label"] for v in data["versions"]] == ["All docs, k=8", "SPA only, k=8"]
    text = json.dumps(data)
    for leaked in ("SECRET CONTEXT TEXT", "buy_side_floor", "zai-org", '"config"', '"judge"', '"model"', "served_by"):
        assert leaked not in text
    case = data["versions"][0]["cases"][0]
    assert case["sources"] == [{"document": "05_Draft_SPA_NexaPay.pdf", "passages": 2},
                               {"document": "01_Enterprise_MSA_ApexBank.pdf", "passages": 1}]
    assert set(case["metrics"]["Faithfulness"]) == {"score", "passed", "reason", "error"}
    assert data["rule"] == {"gated": list(GATED), "advisory": list(ADVISORY)}
    assert export.leak_hits(data) == []


def test_export_refuses_private_rows(artifacts):
    write_jsonl(artifacts / "results_v2.jsonl", [result_row("a-pass", "private"), result_row("b-lenient")])
    with pytest.raises(export.ExportError, match="private"):
        export.build(artifacts)


def test_export_refuses_leaked_terms(artifacts):
    rows = [result_row("a-pass"), result_row("b-lenient")]
    rows[0]["actual_output"] = "served by Gemini"
    write_jsonl(artifacts / "results_v1.jsonl", rows)
    with pytest.raises(export.ExportError, match="gemini"):
        export.build(artifacts)


def test_findings_are_computed_from_the_data(artifacts):
    data = export.build(artifacts)
    detail = {f["title"].split(" (")[0]: f["detail"] for f in data["findings"]}
    assert "v1 (all documents) took 40% of its passages" in detail["Agreement scope removes ancillary passages"]
    assert "+0.050 over v1 (+25% relative)" in detail["Fewer, tighter passages lift Contextual Relevancy"]
    assert "1 of v1's 1 rating misses" in detail["Buy-side leniency is the next accuracy lever"]


def test_leak_terms_match_the_frontend_scan():
    source = LEAK_SCAN.read_text(encoding="utf-8")
    block = re.search(r"const TERMS = \[(.*?)\];", source, re.S).group(1)
    assert tuple(re.findall(r'"([^"]+)"', block)) == export.LEAK_TERMS
