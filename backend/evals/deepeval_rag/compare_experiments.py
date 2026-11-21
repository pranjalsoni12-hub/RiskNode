"""Side-by-side Markdown comparison of every experiment snapshot.

    .venv-eval/bin/python -m evals.deepeval_rag.compare_experiments [--write]

--write also saves evals/deepeval_rag/RESULTS.md with the table and the method notes.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from evals.deepeval_rag import ARTIFACTS_DIR, PACKAGE_DIR
from evals.deepeval_rag.run_deepeval import CHECKS, METRICS

CHECK_LABELS = {
    "rating_match": "Rating matches expected",
    "agreement_scope": "Passages from the SPA",
    "trap_clean": "No ancillary-contract bleed",
    "figures_present": "Key figures present",
}

NOTES = """\
## Method

- **Pipeline:** the real RiskNode pipeline: Qdrant hybrid retrieval, then `extract_dimension` (StrictExtract with \
quote verification), then `assess_dimension` with the client-side guards. Nothing is reimplemented. Each version \
changes retrieval only (`scope`, `top_k`); the pipeline model is pinned. Reference guidance is off.
- **Dataset:** 24 golden cases on the fictional NexaPay sample data room (`eval_dataset.jsonl`). The room is \
classified public for evals only. The gate and sealed splits are never read.
- **Shared outputs:** the pipeline is dimension-driven: it uses fixed retrieval queries and deal-point questions. \
Cases that share a document set, dimension and client side therefore share one output, and each case's question is \
the point that output must answer.
- **Judge:** RiskNode's own provider chain, behind a DeepEval custom model, with threshold 0.7. Legal Correctness is \
a GEval with fixed steps covering rating, client-side polarity, figures, cross-document bleed and absent clauses.
- **Self-judging:** when the judge and the pipeline use the same model, the model grades its own output. Two things \
offset that: Legal Correctness is scored against the expected answer, and the four checks need no judge. For a \
cross-family re-judge, set `DEEPEVAL_JUDGE_PROVIDER` / `DEEPEVAL_JUDGE_MODEL`.
- **Metric errors:** a metric that errors is not counted as a pass or a fail. Pass rate is passes over scored cases.
- **Case pass rule (dashboards):** a case passes when Answer Relevancy, Faithfulness and Legal Correctness reach the \
threshold and the rating matches. Contextual Relevancy is advisory, because it fails every case by construction \
(see Findings); `dashboard --strict` and the web toggle gate all four. `dashboard` renders the runs in the terminal; \
`export_dashboard_data` writes the sanitised snapshot for the `/evals` page.
"""


def version_key(version: str):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", version)]


def load_experiments(directory: Path = ARTIFACTS_DIR) -> list[dict]:
    exps = [json.loads(p.read_text(encoding="utf-8")) for p in Path(directory).glob("experiment_*.json")]
    return sorted(exps, key=lambda e: version_key(e["version"]))


def _num(x, pct: bool = False) -> str:
    if x is None:
        return "n/a"
    return f"{x * 100:.0f}%" if pct else f"{x:.3f}"


def render_table(exps: Sequence[dict]) -> str:
    if not exps:
        return "_No experiment snapshots yet._"
    head = "| | " + " | ".join(f"**{e['version']}**" for e in exps) + " |"
    lines = [head, "|---|" + "---|" * len(exps)]
    for label, value in (("Scope", lambda e: e["scope"]), ("Top-k", lambda e: str(e["top_k"])),
                         ("Model", lambda e: f"`{e['model']}`"), ("Judge", lambda e: f"`{e['judge']}`"),
                         ("Cases", lambda e: str(e["cases"]))):
        lines.append(f"| {label} | " + " | ".join(value(e) for e in exps) + " |")
    for m in METRICS:
        cells = []
        for e in exps:
            s = e["metrics"][m]
            scored = s["passed"] + s["failed"]
            err = f", {s['errors']} err" if s["errors"] else ""
            cells.append(f"{_num(s['mean'])} ({s['passed']}/{scored} pass, {_num(s['pass_rate'], True)}{err})")
        lines.append(f"| {m} | " + " | ".join(cells) + " |")
    for c in CHECKS:
        cells = [f"{_num(e['checks'][c]['mean'], True)} (n={e['checks'][c]['cases']})" for e in exps]
        lines.append(f"| {CHECK_LABELS[c]} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


FINDINGS = "\n## Findings"


def render_results(exps: Sequence[dict], previous: str = "") -> str:
    """The table and method notes; a hand-written Findings section in `previous` is kept."""
    stamps = ", ".join(f"{e['version']} {e['timestamp']}" for e in exps)
    findings = previous[previous.index(FINDINGS):] if FINDINGS in previous else ""
    return (f"# DeepEval RAG results\n\nMean score (passes/scored at 0.7, pass rate) per metric; checks as the share of "
            f"cases that pass.\nSnapshots: {stamps or 'none'}.\n\n{render_table(exps)}\n\n{NOTES}{findings}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--write", action="store_true", help="also write RESULTS.md")
    args = parser.parse_args(argv)
    exps = load_experiments()
    print(render_table(exps))
    if args.write:
        out = PACKAGE_DIR / "RESULTS.md"
        out.write_text(render_results(exps, out.read_text(encoding="utf-8") if out.exists() else ""), encoding="utf-8")
        print(f"\n-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
