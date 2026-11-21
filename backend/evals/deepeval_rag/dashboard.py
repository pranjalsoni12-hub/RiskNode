"""Terminal dashboard of the scored runs: test-case cards, aggregate metrics and a version comparison.

    .venv/bin/python -m evals.deepeval_rag.dashboard --version v3 [--compare] [--strict]
    .venv/bin/python -m evals.deepeval_rag.dashboard --compare

Reads the artifacts only; no LLM or judge call. Passing cases collapse to one green line and
failing cases open as red cards. Contextual Relevancy is advisory unless --strict (views.py).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from evals.deepeval_rag import ARTIFACTS_DIR, THRESHOLD
from evals.deepeval_rag.compare_experiments import CHECK_LABELS, load_experiments
from evals.deepeval_rag.run_deepeval import CHECKS, METRICS
from evals.deepeval_rag.views import (ADVISORY, SIDE_LABELS, case_passed, check_rows, failures, gated, load_cases,
                                      metric_status, pass_count)

PURPLE = "medium_purple1"
STATUS = {
    "pass": "[green]✓ pass[/]", "fail": "[red]✗ fail[/]", "advisory": "[yellow]⚠ advisory[/]",
    "error": "[magenta]! error[/]", "partial": "[yellow]~ partial[/]", "n/a": "[dim]– n/a[/]",
}


def dimension_name(key: str) -> str:
    from rag.signatures import DIMENSION_NAMES

    return DIMENSION_NAMES.get(key, key)


def rule_text(strict: bool) -> str:
    if strict:
        return f"all {len(METRICS)} metrics ≥ {THRESHOLD} and the rating matches"
    return f"{', '.join(gated())} ≥ {THRESHOLD} and the rating matches; {', '.join(ADVISORY)} advisory"


def _score(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.3f}"


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def header(exp: dict | None, version: str, cases: Sequence[dict], strict: bool) -> Panel:
    lines = Text()
    if exp:
        lines.append(f"scope {exp['scope']} · top-k {exp['top_k']} · {exp['cases']} cases · threshold {exp['threshold']}"
                     f" · {exp['timestamp']}\n")
    lines.append(f"pass rule: {rule_text(strict)}")
    if cases:
        lines.append(f"\n{pass_count(cases, strict)}/{len(cases)} cases pass", style="bold")
    return Panel(lines, title=f"[bold]RiskNode eval · {version}[/]", border_style=PURPLE, expand=True)


def passed_row(case: dict, strict: bool) -> Panel:
    names = gated(strict)
    scored = sum(case["metrics"][n]["passed"] is not None for n in names)
    noun = "metrics" if strict else "gated metrics"
    return Panel(Text.assemble(("✓ ", "bold green"), (case["id"], "bold"),
                               f" (Passed {scored}/{len(names)} {noun} · rating {case['actual_rating']})"),
                 border_style="green", expand=True, padding=(0, 1))


def metric_table(case: dict, strict: bool) -> Table:
    table = Table(expand=True, show_lines=True, header_style="bold")
    table.add_column("Status", no_wrap=True)
    table.add_column("Metric", no_wrap=True)
    table.add_column("Score", justify="right", no_wrap=True)
    table.add_column("Threshold", justify="right", no_wrap=True)
    table.add_column("Reason", ratio=1)
    threshold = case.get("threshold", THRESHOLD)
    for name in METRICS:
        m = case["metrics"][name]
        reason = m["error"] if m["error"] is not None else (m["reason"] or "")
        # Text, not a markup string: judge reasons and outputs may contain square brackets.
        table.add_row(STATUS[metric_status(name, m, strict)], name, _score(m["score"]), f"{threshold}", Text(reason))
    for name, label, status, text in check_rows(case):
        table.add_row(STATUS[status], name, "", "—", Text(f"{label}: {text}"))
    return table


def failed_card(case: dict, strict: bool) -> Panel:
    def block(label: str, body: str | None) -> Text:
        return Text.assemble((f"{label}\n", "bold cyan"), (body or "", ""))

    title = (f"[bold red]✗ {case['id']}[/] · {dimension_name(case['dimension'])} · "
             f"{SIDE_LABELS.get(case['side'], case['side'])} · {case['case_type']}")
    body = Group(Text(f"Failed: {'; '.join(failures(case, strict)) or 'nothing'}", style="red"), Text(""),
                 block("Input", case["input"]), Text(""), block("Actual Output", case["actual_output"]), Text(""),
                 block("Expected Output", case["expected_output"]), Text(""), metric_table(case, strict))
    return Panel(body, title=title, title_align="left", border_style="red", expand=True)


def case_cards(cases: Sequence[dict], strict: bool) -> list[Panel]:
    return [passed_row(c, strict) if case_passed(c, strict) else failed_card(c, strict) for c in cases]


def aggregate_panel(exp: dict, cases: Sequence[dict] | None, strict: bool) -> Panel:
    table = Table(expand=True, header_style="bold")
    for name, justify in (("Metric", "left"), ("Average Score", "right"), ("Pass Rate", "right"),
                          ("Passed / Failed / Total", "right")):
        table.add_column(name, justify=justify)
    for name in METRICS:
        s = exp["metrics"][name]
        tag = " [yellow](advisory)[/]" if name in ADVISORY and not strict else ""
        total = s["passed"] + s["failed"] + s["errors"]
        err = f" ({s['errors']} err)" if s["errors"] else ""
        table.add_row(name + tag, _score(s["mean"]), _pct(s["pass_rate"]), f"{s['passed']} / {s['failed']} / {total}{err}")
    table.add_section()
    for name in CHECKS:
        c = exp["checks"][name]
        table.add_row(CHECK_LABELS[name], _pct(c["mean"]), "", f"n={c['cases']}")
    if cases:
        table.add_section()
        n = pass_count(cases, strict)
        table.add_row("[bold]Cases passing[/]", "", _pct(n / len(cases)), f"{n} / {len(cases) - n} / {len(cases)}")
    return Panel(table, title=f"[bold]Aggregate Metrics · {exp['version']}[/]", border_style=PURPLE, expand=True)


def _delta(new: float | None, old: float | None, pct: bool) -> str:
    if new is None or old is None:
        return ""
    d = new - old
    if abs(d) < 0.0005:
        return " [dim](±0)[/]"
    colour = "green" if d > 0 else "red"
    return f" [{colour}]({d * 100:+.0f}pp)[/]" if pct else f" [{colour}]({d:+.3f})[/]"


def compare_panel(exps: Sequence[dict], passes: dict[str, int | None], strict: bool) -> Panel:
    table = Table(expand=True, header_style="bold")
    table.add_column("Metric")
    for e in exps:
        table.add_column(e["version"], justify="right")
    table.add_row("Scope", *[e["scope"] for e in exps])
    table.add_row("Top-k", *[str(e["top_k"]) for e in exps])
    table.add_section()

    def row(label: str, values: list[float | None], pct: bool, fmt) -> None:
        cells = [fmt(v) + (_delta(v, values[i - 1], pct) if i else "") for i, v in enumerate(values)]
        table.add_row(label, *cells)

    for name in METRICS:
        tag = " [yellow](advisory)[/]" if name in ADVISORY and not strict else ""
        row(name + tag, [e["metrics"][name]["mean"] for e in exps], False, _score)
    table.add_section()
    for name in CHECKS:
        row(CHECK_LABELS[name], [e["checks"][name]["mean"] for e in exps], True, _pct)
    if any(v is not None for v in passes.values()):
        table.add_section()
        table.add_row("[bold]Cases passing[/]", *[("n/a" if passes.get(e["version"]) is None
                                                   else f"{passes[e['version']]}/{e['cases']}") for e in exps])
    return Panel(table, title="[bold]Version comparison[/] [dim](Δ vs the previous version)[/]",
                 border_style=PURPLE, expand=True)


def _try_cases(version: str, directory: Path) -> list[dict] | None:
    try:
        return load_cases(version, directory)
    except FileNotFoundError:
        return None


def render(console: Console, *, version: str | None, compare: bool, strict: bool,
           directory: Path = ARTIFACTS_DIR) -> int:
    exps = load_experiments(directory)
    by_version = {e["version"]: e for e in exps}
    if version:
        exp = by_version.get(version)
        try:
            cases = load_cases(version, directory)
        except FileNotFoundError as err:
            if exp is None:
                console.print(f"[red]{err}[/]")
                return 2
            cases = []
            console.print(f"[yellow]{err}; showing the aggregate only[/]")
        console.print(header(exp, version, cases, strict))
        for card in case_cards(cases, strict):
            console.print(card)
        if exp:
            console.print(aggregate_panel(exp, cases, strict))
        else:
            console.print(f"[yellow]experiment_{version}.json not found: run summarize_and_compare first[/]")
    if compare:
        if not exps:
            console.print("[yellow]no experiment snapshots yet[/]")
            return 2
        passes = {}
        for e in exps:
            cases = _try_cases(e["version"], directory)
            passes[e["version"]] = pass_count(cases, strict) if cases else None
        console.print(compare_panel(exps, passes, strict))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--version", help="the run to show case by case, e.g. v3")
    parser.add_argument("--compare", action="store_true", help="also compare every snapshot side by side")
    parser.add_argument("--strict", action="store_true", help="gate Contextual Relevancy too (all 4 metrics)")
    args = parser.parse_args(argv)
    if not args.version and not args.compare:
        parser.error("pass --version, --compare or both")
    return render(Console(), version=args.version, compare=args.compare, strict=args.strict)


if __name__ == "__main__":
    sys.exit(main())
