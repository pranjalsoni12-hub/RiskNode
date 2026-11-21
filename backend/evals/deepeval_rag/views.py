"""Per-case views of a scored run, shared by the terminal dashboard and the web export.

A case passes when every gated metric that was scored reaches the threshold and the rating
matches. Contextual Relevancy is advisory: RiskNode packs whole parent sections, so it fails
every case by construction (RESULTS.md). strict=True gates it too. An errored metric is
neither a pass nor a fail.
"""

from __future__ import annotations

from pathlib import Path

from evals.deepeval_rag import ARTIFACTS_DIR
from evals.deepeval_rag.compare_experiments import CHECK_LABELS
from evals.deepeval_rag.dataset import read_jsonl
from evals.deepeval_rag.run_deepeval import CHECKS, METRICS

ADVISORY = ("Contextual Relevancy",)
GATED = tuple(m for m in METRICS if m not in ADVISORY)
SIDE_LABELS = {"buy": "Buy-side", "vendor": "Vendor-side"}

# Fields of a results row the views read; the rest (context text, guards, config) stays behind.
RESULT_FIELDS = ("question", "input", "actual_output", "expected_output", "retrieval_sources", "clause_found")


def load_cases(version: str, directory: Path = ARTIFACTS_DIR) -> list[dict]:
    """evaluated_results_<v> joined with results_<v> on id, in the scored order."""
    directory = Path(directory)
    paths = [directory / f"results_{version}.jsonl", directory / f"evaluated_results_{version}.jsonl"]
    for path in paths:
        if not path.exists():
            raise FileNotFoundError(f"{path.name} not found: the row-level files are local only (gitignored); "
                                    f"run run_inference and run_deepeval for {version} first")
    results = {r["id"]: r for r in read_jsonl(paths[0])}
    cases = []
    for scored in read_jsonl(paths[1]):
        row = results.get(scored["id"])
        if row is None:
            raise ValueError(f"{scored['id']} is scored but missing from {paths[0].name}")
        cases.append({**scored, **{k: row.get(k) for k in RESULT_FIELDS}, "data_class": row["config"]["data_class"]})
    return cases


def gated(strict: bool = False) -> tuple[str, ...]:
    return METRICS if strict else GATED


def failures(case: dict, strict: bool = False) -> list[str]:
    """What fails the case: the metrics below threshold and a rating mismatch."""
    out = [f"{name} {case['metrics'][name]['score']:.2f}" for name in gated(strict)
           if case["metrics"][name]["passed"] is False]
    if not case["checks"]["rating_match"]:
        out.append(f"rating {case['actual_rating']}, expected {case['expected_rating']}")
    return out


def case_passed(case: dict, strict: bool = False) -> bool:
    return not failures(case, strict)


def metric_status(name: str, metric: dict, strict: bool = False) -> str:
    """pass, fail, advisory (an advisory metric below threshold), or error."""
    if metric["error"] is not None or metric["passed"] is None:
        return "error"
    if metric["passed"]:
        return "pass"
    return "fail" if strict or name not in ADVISORY else "advisory"


def check_rows(case: dict) -> list[tuple[str, str, str, str]]:
    """(check, label, status, value) for each deterministic check; status is pass, partial, fail or n/a."""
    rows = []
    for name in CHECKS:
        value = case["checks"][name]
        if value is None:
            status, text = "n/a", "not applicable"
        elif name == "rating_match":
            status = "pass" if value else "fail"
            text = case["actual_rating"] if value else f"{case['actual_rating']}, expected {case['expected_rating']}"
        elif name == "trap_clean":
            status, text = ("pass", "no ancillary terms") if value else ("fail", "ancillary term cited")
        else:
            status = "pass" if value >= 1 else "partial" if value > 0 else "fail"
            text = f"{value * 100:.0f}%"
        rows.append((name, CHECK_LABELS[name], status, text))
    return rows


def pass_count(cases: list[dict], strict: bool = False) -> int:
    return sum(case_passed(c, strict) for c in cases)
