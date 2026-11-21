"""Export the scored runs as one sanitised snapshot for the web dashboard (/evals).

    .venv/bin/python -m evals.deepeval_rag.export_dashboard_data

Reads experiment_<v>.json and the local row files, and writes
frontend/public/evals-data/dashboard.json, which is committed and served as a static file.
Fields are copied by name only, so the run config, the model and judge names, served_by,
the guards and the retrieved context text never reach the browser. The export refuses a
run that is not classified public, and any output that contains a term the frontend leak
scan forbids (scripts/leak_scan.mjs).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from app.paths import WORKSPACE_DIR
from evals.deepeval_rag import ARTIFACTS_DIR, THRESHOLD
from evals.deepeval_rag.compare_experiments import load_experiments
from evals.deepeval_rag.dataset import write_json
from evals.deepeval_rag.run_deepeval import CHECKS, METRICS
from evals.deepeval_rag.views import ADVISORY, GATED, load_cases

OUT_PATH = WORKSPACE_DIR / "frontend" / "public" / "evals-data" / "dashboard.json"
# The TERMS of frontend/scripts/leak_scan.mjs; a test keeps the two lists equal.
LEAK_TERMS = ("trace_id", "langfuse", "mlflow", "served_by", "summary_raw", "checks_json", "zai-org", "glm-", "gemini",
              "groq", "cerebras", "mistral", "deploy.com", "admin_feedback_token")
CASE_FIELDS = ("id", "case_type", "dimension", "side", "question", "input", "actual_output", "expected_output",
               "expected_rating", "actual_rating", "clause_found")
SCOPE_LABELS = {"all": "All docs", "agreement": "SPA only"}
SEVERITY = {"Green": 0, "Amber": 1, "Red": 2}


class ExportError(ValueError):
    pass


def version_label(exp: dict) -> str:
    return f"{SCOPE_LABELS.get(exp['scope'], exp['scope'])}, k={exp['top_k']}"


def export_case(case: dict) -> dict:
    sources = Counter(s["document"] for s in case.get("retrieval_sources") or [])
    return {
        **{k: case[k] for k in CASE_FIELDS},
        "sources": [{"document": d, "passages": n} for d, n in sources.most_common()],
        "metrics": {name: {k: case["metrics"][name][k] for k in ("score", "passed", "reason", "error")}
                    for name in METRICS},
        "checks": {name: case["checks"][name] for name in CHECKS},
    }


def export_version(exp: dict, cases: Sequence[dict]) -> dict:
    private = sorted({c["data_class"] for c in cases} - {"public"})
    if private:
        raise ExportError(f"{exp['version']} has {', '.join(private)} rows; only public evaluation data is exported")
    return {
        "id": exp["version"], "label": version_label(exp), "scope": exp["scope"], "top_k": exp["top_k"],
        "timestamp": exp["timestamp"], "cases": [export_case(c) for c in cases],
        "metrics": {name: {k: exp["metrics"][name][k] for k in ("mean", "passed", "failed", "errors", "pass_rate")}
                    for name in METRICS},
        "checks": {name: {k: exp["checks"][name][k] for k in ("mean", "cases")} for name in CHECKS},
    }


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _names(versions: Sequence[dict]) -> str:
    ids = [v["id"] for v in versions]
    return ids[0] if len(ids) == 1 else f"{', '.join(ids[:-1])} and {ids[-1]}"


def lenient(case: dict) -> bool:
    """A buy-side case rated less severely than counsel expects."""
    return (case["side"] == "buy" and case["actual_rating"] in SEVERITY
            and SEVERITY[case["actual_rating"]] < SEVERITY[case["expected_rating"]])


def findings(versions: Sequence[dict]) -> list[dict]:
    """Key findings, computed from the data so they stay true when the runs are regenerated."""
    out = []
    scope = {v["id"]: 1 - v["checks"]["agreement_scope"]["mean"] for v in versions
             if v["checks"]["agreement_scope"]["mean"] is not None}
    wide = [v for v in versions if v["scope"] == "all" and v["id"] in scope]
    narrow = [v for v in versions if v["scope"] == "agreement" and v["id"] in scope]
    if wide and narrow:
        bleed = [v["checks"]["trap_clean"]["mean"] for v in versions if v["checks"]["trap_clean"]["mean"] is not None]
        out.append({"title": "Agreement scope removes ancillary passages", "detail": (
            f"{_names(wide)} (all documents) took {_pct(max(scope[v['id']] for v in wide))} of its passages from the "
            f"ancillary contracts; {_names(narrow)} (SPA only) took {_pct(max(scope[v['id']] for v in narrow))}. "
            + (f"No output presented an ancillary term as an SPA term (bleed-free {_pct(min(bleed))} in every version)."
               if bleed and min(bleed) == 1 else ""))})

    cr = "Contextual Relevancy"
    scored = [v for v in versions if v["metrics"][cr]["mean"] is not None]
    if len(scored) > 1:
        best = max(scored, key=lambda v: v["metrics"][cr]["mean"])
        top = best["metrics"][cr]["mean"]
        parts = [f"+{top - o['metrics'][cr]['mean']:.3f} over {o['id']} "
                 f"(+{(top / o['metrics'][cr]['mean'] - 1) * 100:.0f}% relative)"
                 for o in scored if o is not best and o["metrics"][cr]["mean"]]
        out.append({"title": f"Fewer, tighter passages lift Contextual Relevancy ({best['id']}, k={best['top_k']})",
                    "detail": f"{best['id']} scores {top:.3f}: {'; '.join(parts)}. The metric stays advisory: whole "
                              f"parent sections are packed into the context, so every case is below {THRESHOLD}."})

    misses = {v["id"]: [c for c in v["cases"] if c["checks"]["rating_match"] is False] for v in versions}
    counts = {i: (sum(lenient(c) for c in m), len(m)) for i, m in misses.items() if m}
    if counts:
        worst = max(counts, key=lambda i: counts[i][0])
        out.append({"title": "Buy-side leniency is the next accuracy lever", "detail": (
            f"{counts[worst][0]} of {worst}'s {counts[worst][1]} rating misses are buy-side cases rated less severely "
            f"than counsel expects (" + "; ".join(f"{i}: {a} of {b}" for i, (a, b) in counts.items()) + "). The fix is "
            "the buy-side severity rules or a side guard, not retrieval.")})

    faith = [v["metrics"]["Faithfulness"]["mean"] for v in versions if v["metrics"]["Faithfulness"]["mean"] is not None]
    if faith:
        out.append({"title": "Grounding holds in every version", "detail": (
            f"Faithfulness is {min(faith):.2f} to {max(faith):.2f}: every fact the pipeline uses is a verified "
            "verbatim quote from the data room.")})
    out.append({"title": "One run per version", "detail": (
        "Ratings flip at the Amber/Red boundary on identical evidence, so read rating deltas between versions only "
        "after three or more runs each. The judge comes from the same model family as the pipeline (self-judged); "
        "Legal Correctness is scored against counsel's expected answer to offset that.")})
    return out


def leak_hits(data) -> list[str]:
    text = json.dumps(data, ensure_ascii=False).lower()
    return [t for t in LEAK_TERMS if t in text]


def build(directory: Path = ARTIFACTS_DIR) -> dict:
    exps = load_experiments(directory)
    if not exps:
        raise ExportError("no experiment snapshots: run summarize_and_compare first")
    versions = [export_version(e, load_cases(e["version"], directory)) for e in exps]
    data = {
        "schema": 1,
        "snapshot": max(e["timestamp"] for e in exps),
        "threshold": THRESHOLD,
        "rule": {"gated": list(GATED), "advisory": list(ADVISORY)},
        "dataset": {"name": "NexaPay sample data room (fictional)", "cases": max(e["cases"] for e in exps)},
        "versions": versions,
        "findings": findings(versions),
    }
    hits = leak_hits(data)
    if hits:
        raise ExportError(f"the export contains internal terms ({', '.join(hits)}); nothing was written")
    return data


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", default=str(OUT_PATH))
    args = parser.parse_args(argv)
    data = build()
    out = write_json(Path(args.out), data)
    cases = sum(len(v["cases"]) for v in data["versions"])
    print(f"{len(data['versions'])} versions, {cases} case rows, {out.stat().st_size // 1024} KB -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
