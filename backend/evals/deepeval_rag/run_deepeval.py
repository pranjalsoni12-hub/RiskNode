"""Score one inference run with DeepEval and the RiskNode judge.

    caffeinate -i .venv-eval/bin/python -m evals.deepeval_rag.run_deepeval --version v2 [--no-log-langfuse]

Four judge metrics (threshold 0.7): Answer Relevancy, Faithfulness, Contextual Relevancy and a GEval
"Legal Correctness" with fixed steps, so every version is graded on the same rubric. Four checks
need no judge: rating match, agreement scope of the retrieved passages, trap phrases from ancillary
contracts, and key figures. A metric that errors is stored with score null and never counted as a
pass or a fail. Langfuse logging is on when its keys are set (--no-log-langfuse turns it off).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

import evals.deepeval_rag  # noqa: F401  (telemetry and dotenv switches, before deepeval)
from evals.deepeval_rag import ARTIFACTS_DIR, DATASET_PATH, THRESHOLD
from evals.deepeval_rag.dataset import read_jsonl, write_jsonl

METRICS = ("Answer Relevancy", "Faithfulness", "Contextual Relevancy", "Legal Correctness")
CHECKS = ("rating_match", "agreement_scope", "trap_clean", "figures_present")

LEGAL_STEPS = [
    "Compare the rating in the actual output (Red, Amber or Green) with the expected rating. A different rating is "
    "an error; a rating less severe for the client than expected is a major error.",
    "Check legal polarity for the client side named in the input. Advice that favours the counterparty is a major "
    "error: for a buy-side client, accepting seller-friendly terms as market, or advising the purchaser to add a "
    "knowledge qualifier; for a sell-side client, conceding purchaser protections without need.",
    "Check every number in the actual output against the expected output: caps, de minimis, baskets, termination "
    "fees, monetary thresholds, percentages and time periods. A wrong or invented figure is a major error; a figure "
    "the expected output relies on but the actual output omits is a minor error.",
    "Check for cross-document bleed: any term taken from an ancillary contract (the Apex Bank MSA, the HDFC working "
    "capital facility, the CloudScale vendor agreement or the IP assignment) and presented as a term of the share "
    "purchase agreement is a major error.",
    "If the expected output says a clause or protection is absent, credit an actual output that says so and "
    "penalise one that invents terms. Otherwise, check that the recommended action addresses the same key points as "
    "the expected recommended action.",
]


def build_metrics(judge, threshold: float = THRESHOLD) -> list:
    from deepeval.metrics import AnswerRelevancyMetric, ContextualRelevancyMetric, FaithfulnessMetric, GEval
    from deepeval.test_case import SingleTurnParams

    return [
        AnswerRelevancyMetric(threshold=threshold, model=judge, include_reason=True),
        FaithfulnessMetric(threshold=threshold, model=judge, include_reason=True),
        ContextualRelevancyMetric(threshold=threshold, model=judge, include_reason=True),
        GEval(name="Legal Correctness", model=judge, threshold=threshold, evaluation_steps=LEGAL_STEPS,
              evaluation_params=[SingleTurnParams.INPUT, SingleTurnParams.ACTUAL_OUTPUT,
                                 SingleTurnParams.EXPECTED_OUTPUT],
              _include_g_eval_suffix=False),
    ]


def to_test_case(row: dict):
    from deepeval.test_case import LLMTestCase

    return LLMTestCase(input=row["input"], actual_output=row["actual_output"], expected_output=row["expected_output"],
                       retrieval_context=row["retrieval_context"] or None, name=row["id"],
                       metadata={k: row[k] for k in ("case_type", "dimension", "side")})


def metric_key(name: str) -> str:
    return name.removesuffix(" [GEval]").strip()


def deterministic_checks(row: dict) -> dict:
    output = row["actual_output"].lower()
    agreement = set(row["config"].get("agreement_scope") or [])
    sources = row["retrieval_sources"]
    figures = row.get("key_figures") or []
    traps = row.get("must_not_cite") or []
    return {
        "rating_match": row["actual_rating"] == row["expected_rating"],
        # Share of passages from the transaction agreement; None when the room has none.
        "agreement_scope": (sum(s["document"] in agreement for s in sources) / len(sources)
                            if agreement and sources else None),
        "trap_clean": (not any(t.lower() in output for t in traps)) if traps else None,
        "figures_present": (sum(any(a.lower() in output for a in group) for group in figures) / len(figures)
                            if figures else None),
    }


def evaluated_rows(rows: Sequence[dict], test_results: Sequence, judge_name: str,
                   threshold: float = THRESHOLD) -> list[dict]:
    """One row per case: the run config, judge, metric scores with reasons, and the checks."""
    by_name = {t.name: t for t in test_results}
    out = []
    for row in rows:
        result = by_name.get(row["id"])
        found = {metric_key(m.name): m for m in (result.metrics_data or [])} if result else {}
        metrics = {}
        for name in METRICS:
            m = found.get(name)
            if m is None:
                metrics[name] = {"score": None, "passed": None, "reason": None, "error": "not evaluated"}
                continue
            scored = m.score is not None and not m.error
            metrics[name] = {"score": m.score if scored else None,
                             "passed": (m.score >= threshold) if scored else None,
                             "reason": m.reason, "error": m.error}
        out.append({
            **{k: row[k] for k in ("id", "case_type", "dimension", "side", "expected_rating", "actual_rating")},
            "config": row["config"], "judge": judge_name, "threshold": threshold,
            "metrics": metrics, "checks": deterministic_checks(row),
        })
    return out


def has_errors(scored: dict) -> bool:
    return any(m["error"] is not None for m in scored["metrics"].values())


def merge_retry(previous: Sequence[dict], retried: Sequence[dict]) -> list[dict]:
    """Previous rows with the retried cases replaced, in the original order."""
    fresh = {r["id"]: r for r in retried}
    return [fresh.get(r["id"], r) for r in previous]


def recheck(rows: Sequence[dict], scored: Sequence[dict], cases: Sequence[dict]) -> tuple[list[dict], list[dict]]:
    """Refresh the trap phrases and key figures from the dataset and recompute the deterministic
    checks. Judge scores are kept: neither the outputs nor the contexts change."""
    by_id = {c["id"]: c for c in cases}
    rows = [{**r, **{k: by_id[r["id"]][k] for k in ("must_not_cite", "key_figures")}} for r in rows]
    checks = {r["id"]: deterministic_checks(r) for r in rows}
    return rows, [{**s, "checks": checks[s["id"]]} for s in scored]


def evaluate_rows(rows: Sequence[dict], judge, *, max_concurrent: int = 2, throttle: float = 1.0):
    from deepeval import evaluate
    from deepeval.evaluate import AsyncConfig, CacheConfig, DisplayConfig, ErrorConfig

    result = evaluate(
        test_cases=[to_test_case(r) for r in rows],
        metrics=build_metrics(judge),
        async_config=AsyncConfig(run_async=True, max_concurrent=max_concurrent, throttle_value=throttle),
        cache_config=CacheConfig(use_cache=False, write_cache=False),
        error_config=ErrorConfig(ignore_errors=True),
        display_config=DisplayConfig(show_indicator=False, print_results=False, inspect_after_run=False),
    )
    return result.test_results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--version", required=True)
    parser.add_argument("--max-concurrent", type=int, default=2, help="test cases scored at once")
    parser.add_argument("--throttle", type=float, default=1.0, help="seconds between starting test cases")
    parser.add_argument("--log-langfuse", action=argparse.BooleanOptionalAction, default=None,
                        help="default: on when LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY and LANGFUSE_BASE_URL are set")
    parser.add_argument("--dataset", default=str(DATASET_PATH))
    parser.add_argument("--retry-errors", action="store_true",
                        help="re-score only the cases with an errored metric in the existing evaluated file")
    parser.add_argument("--recheck", action="store_true",
                        help="only recompute the deterministic checks from the current dataset (no judge calls)")
    args = parser.parse_args(argv)

    from spikes._common import load_env

    load_env()
    from evals.deepeval_rag import langfuse_log
    from evals.deepeval_rag.dataset import load_cases
    from evals.deepeval_rag.judge import make_judge

    results_path = ARTIFACTS_DIR / f"results_{args.version}.jsonl"
    rows = read_jsonl(results_path)
    if not rows:
        parser.error(f"results_{args.version}.jsonl is empty; run run_inference first")
    out_path = ARTIFACTS_DIR / f"evaluated_results_{args.version}.jsonl"
    if args.recheck:
        rows, scored = recheck(rows, read_jsonl(out_path), load_cases(args.dataset).cases)
        write_jsonl(results_path, rows)
        print(f"rechecked {len(scored)} cases -> {write_jsonl(out_path, scored)}")
        if args.log_langfuse:
            langfuse_log.publish(load_cases(args.dataset), rows, scored)
        return 0
    previous = read_jsonl(out_path) if args.retry_errors and out_path.exists() else None
    todo = rows
    if previous is not None:
        if [r["id"] for r in previous] != [r["id"] for r in rows]:
            parser.error("the results changed since the last scoring; re-score without --retry-errors")
        retry = {r["id"] for r in previous if has_errors(r)}
        todo = [r for r in rows if r["id"] in retry]
    data_class = rows[0]["config"]["data_class"]
    judge = make_judge(data_class)
    print(f"scoring {len(todo)} cases of {args.version} with {judge.get_model_name()}", flush=True)
    scored = evaluated_rows(todo, evaluate_rows(todo, judge, max_concurrent=args.max_concurrent,
                                                throttle=args.throttle), judge.get_model_name()) if todo else []
    if previous is not None:
        scored = merge_retry(previous, scored)
    out = write_jsonl(out_path, scored)
    errors = sum(m["error"] is not None for r in scored for m in r["metrics"].values())
    print(f"{len(scored)} cases, {judge.client.calls} judge calls, {errors} metric errors -> {out}")

    enabled = langfuse_log.configured() if args.log_langfuse is None else args.log_langfuse
    if enabled:
        langfuse_log.publish(load_cases(args.dataset), rows, scored)
    return 0


if __name__ == "__main__":
    sys.exit(main())
