"""Aggregate one scored version into an experiment snapshot, then optionally print the comparison.

    .venv-eval/bin/python -m evals.deepeval_rag.summarize_and_compare --version v2 [--compare]

Per metric: mean score, passes (score >= threshold), fails, errors and pass rate (passes over
scored cases; errors count as neither). The same by dimension and by client side, plus the
deterministic checks. Written to artifacts/experiment_<version>.json with the exact run config.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime, timezone

from evals.deepeval_rag import ARTIFACTS_DIR, THRESHOLD
from evals.deepeval_rag.dataset import read_jsonl, write_json
from evals.deepeval_rag.run_deepeval import CHECKS, METRICS


def metric_stats(scores: Sequence[float | None], threshold: float = THRESHOLD) -> dict:
    scored = [s for s in scores if s is not None]
    passed = sum(s >= threshold for s in scored)
    return {
        "mean": round(sum(scored) / len(scored), 4) if scored else None,
        "passed": passed,
        "failed": len(scored) - passed,
        "errors": len(scores) - len(scored),
        "pass_rate": round(passed / len(scored), 4) if scored else None,
    }


def check_stats(values: Sequence) -> dict:
    """Booleans and fractions alike: the mean over cases where the check applies."""
    applied = [float(v) for v in values if v is not None]
    return {"mean": round(sum(applied) / len(applied), 4) if applied else None, "cases": len(applied)}


def aggregate(rows: Sequence[dict], threshold: float = THRESHOLD) -> dict:
    return {
        "metrics": {m: metric_stats([r["metrics"][m]["score"] for r in rows], threshold) for m in METRICS},
        "checks": {c: check_stats([r["checks"][c] for r in rows]) for c in CHECKS},
    }


def grouped(rows: Sequence[dict], key: str, threshold: float = THRESHOLD) -> dict:
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r[key], []).append(r)
    return {g: {"cases": len(rs), **aggregate(rs, threshold)} for g, rs in sorted(groups.items())}


def snapshot(rows: Sequence[dict], now: datetime | None = None) -> dict:
    if not rows:
        raise ValueError("no evaluated rows")
    config, threshold = rows[0]["config"], rows[0]["threshold"]
    totals = aggregate(rows, threshold)
    return {
        "version": config["version"], "scope": config["scope"], "top_k": config["top_k"], "model": config["model"],
        "judge": rows[0]["judge"],
        "timestamp": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "threshold": threshold, "cases": len(rows), "data_class": config["data_class"],
        "metrics": totals["metrics"], "checks": totals["checks"],
        "by_dimension": grouped(rows, "dimension", threshold), "by_side": grouped(rows, "side", threshold),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--version", required=True)
    parser.add_argument("--compare", action="store_true", help="then print the table across all snapshots")
    args = parser.parse_args(argv)

    rows = read_jsonl(ARTIFACTS_DIR / f"evaluated_results_{args.version}.jsonl")
    out = write_json(ARTIFACTS_DIR / f"experiment_{args.version}.json", snapshot(rows))
    print(f"{args.version}: {len(rows)} cases -> {out}")
    for name, s in snapshot(rows)["metrics"].items():
        mean = "n/a" if s["mean"] is None else f"{s['mean']:.3f}"
        print(f"  {name:22} mean {mean:>5}  pass {s['passed']}/{s['passed'] + s['failed']}  errors {s['errors']}")
    if args.compare:
        from evals.deepeval_rag.compare_experiments import load_experiments, render_table

        print("\n" + render_table(load_experiments()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
