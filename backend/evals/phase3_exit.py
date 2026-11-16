"""Phase 3 exit check: a real MAUD contract through the API, then the Groq budget check, live.

    caffeinate -i .venv/bin/python -m evals.phase3_exit --contract contract_55

1. Creates a matter, uploads the contract (public), runs the analysis on the public chain
   (Gemini first) over Qdrant Cloud, and re-verifies every stored quote against the stored
   document text at its offsets.
2. Runs deal-protection extraction twice back to back on Groq alone, recording every request:
   each prompt must be <= 5,000 estimated tokens, max_tokens clamped to 2,500, and no 429s.
3. Closes the matter and confirms its vectors are gone.

Uses val contracts only; the gate and sealed splits are never sent to an LLM here.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

import dspy
from dspy import lm15
from fastapi.testclient import TestClient

from app.analysis import matter_context
from app.llm import build_pinned_lm
from app.llm.engine import prompt_tokens
from app.main import create_app, default_services
from app.paths import VAR_DIR, db_path
from datasets.build_maud import maud_dir
from datasets.build_question_catalog import gold_answers, load_catalog
from db import connect
from evals.retrieval_recall import load_rows
from retrieval import collections as mc

MAUD_DIMENSIONS = {"material_adverse_change", "representations_and_warranties", "conditions_precedent",
                   "interim_covenants", "deal_protection"}
GROQ_INPUT_LIMIT = 5000
GROQ_OUTPUT_LIMIT = 2500


class Recorder:
    """Wraps a provider client to log every request it sends and every error it gets back."""

    def __init__(self, client):
        self.client, self.calls, self.errors = client, [], []

    def complete(self, request):
        started = time.time()
        try:
            return self.client.complete(request)
        except lm15.LM15Error as exc:
            self.errors.append(type(exc).__name__)
            raise
        finally:
            self.calls.append({"at": started, "prompt_tokens": prompt_tokens(request), "max_tokens": request.config.max_tokens})


def analyse(client: TestClient, services, contract: str) -> dict:
    text = (maud_dir() / "contracts" / f"{contract}.txt").read_text(encoding="utf-8")
    matter = client.post("/matters", json={"name": f"Phase 3 exit {contract}", "jurisdiction": "US", "org_region": "US"}).json()
    t0 = time.time()
    doc = client.post(f"/matters/{matter['id']}/documents", files={"file": (f"{contract}.txt", text.encode(), "text/plain")},
                      data={"data_class": "public"}).json()
    indexed_s = time.time() - t0
    job = client.post(f"/matters/{matter['id']}/analyses").json()
    analysis = client.get(f"/analyses/{job['id']}").json()
    return {"matter": matter, "document": doc, "analysis": analysis, "indexed_s": indexed_s, "analysis_s": time.time() - t0 - indexed_s}


def verify_stored(services, matter_id: str) -> dict:
    conn = connect(services.db_path)
    try:
        texts = {r["id"]: r["text"] for r in conn.execute("SELECT id, text FROM documents WHERE matter_id = ?", (matter_id,))}
        rows = conn.execute("SELECT * FROM findings WHERE matter_id = ? ORDER BY position", (matter_id,)).fetchall()
        out = []
        for r in rows:
            facts = json.loads(r["facts_json"])
            bad = [f for f in facts if texts[f["document_id"]][f["start"] : f["end"]] != f["quote"]]
            out.append({
                "dimension": r["dimension"], "rating": r["rating"], "clause_found": bool(r["clause_found"]),
                "facts": len(facts), "unverified_stored": len(bad), "answers": len(json.loads(r["answers_json"])),
                "dropped_facts": r["dropped_facts"], "dropped_answers": r["dropped_answers"],
                "served_by": json.loads(r["served_by_json"]), "certified": bool(r["certified"]),
                "answers_list": json.loads(r["answers_json"]),
            })
        return {"findings": out}
    finally:
        conn.close()


def answer_accuracy(contract: str, findings: list[dict]) -> dict:
    """Informative only: this contract's MAUD answers against val gold."""
    gold = {q: opts for (c, q), opts in gold_answers(load_rows("val")).items() if c == contract}
    dim_of = {q["id"]: q["dimension"] for q in load_catalog()}
    predicted = {a["question_id"]: set(a["options"]) for f in findings for a in f["answers_list"]}
    tp = fp = fn = 0
    for q, opts in gold.items():
        pred = predicted.get(q, set())
        tp, fp, fn = tp + len(pred & opts), fp + len(pred - opts), fn + len(opts - pred)
    f1 = 2 * tp / (2 * tp + fp + fn) if tp else 0.0
    return {"gold_questions": len(gold), "dimensions": sorted({dim_of[q] for q in gold}), "tp": tp, "fp": fp, "fn": fn, "micro_f1": round(f1, 4)}


def groq_check(services, matter_id: str, jurisdiction: str) -> dict:
    lm = build_pinned_lm("groq", "public", max_tokens=8000, max_queue_wait_s=150, cache=False)
    member = lm.engine.members[0]
    recorder = Recorder(member.client)
    lm.engine.members = (type(member)(member.spec, recorder),)
    conn = connect(services.db_path)
    try:
        ctx = matter_context(services, conn, matter_id, jurisdiction)
        runs = []
        with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
            for _ in range(2):
                result = services.program.extract_dimension(ctx, "deal_protection")
                runs.append({"calls": result.calls, "facts": len(result.facts), "answers": len(result.answers),
                             "dropped_facts": result.dropped_facts, "input_budget": result.input_budget})
    finally:
        conn.close()
    gaps = [round(b["at"] - a["at"], 1) for a, b in zip(recorder.calls, recorder.calls[1:])]
    return {
        "runs": runs, "requests": len(recorder.calls),
        "max_prompt_tokens": max(c["prompt_tokens"] for c in recorder.calls),
        "max_tokens_sent": sorted({c["max_tokens"] for c in recorder.calls}),
        "seconds_between_requests": gaps, "provider_errors": recorder.errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--contract", default="contract_55")
    parser.add_argument("--skip-groq", action="store_true")
    args = parser.parse_args()
    if load_rows("val") and args.contract not in {r["contract"] for r in load_rows("val")}:
        print(f"{args.contract} is not a val contract; refusing to send gate or sealed data")
        return 2

    services = default_services()
    services.db_path = db_path()  # eval matters stay in the local SQLite file, never in Neon
    report: dict ={"contract": args.contract}
    with TestClient(create_app(services)) as client:
        run = analyse(client, services, args.contract)
        matter_id = run["matter"]["id"]
        try:
            report.update(analysis=run["analysis"]["status"], error=run["analysis"]["error"],
                          indexed_s=round(run["indexed_s"]), analysis_s=round(run["analysis_s"]),
                          chunks=run["document"]["chunks"], doc_type=run["document"]["doc_type"])
            if run["analysis"]["status"] == "done":
                stored = verify_stored(services, matter_id)
                report["findings"] = [{k: v for k, v in f.items() if k != "answers_list"} for f in stored["findings"]]
                report["executive_summary"] = run["analysis"]["executive_summary"]
                report["maud_answers"] = answer_accuracy(args.contract, stored["findings"])
            if not args.skip_groq:
                report["groq"] = groq_check(services, matter_id, "US")
        finally:
            for attempt in range(6):  # this machine's network drops; the startup sweep is the backstop
                try:
                    client.delete(f"/matters/{matter_id}")
                    report["points_left"] = mc.count_points(services.qdrant, matter_id)
                    break
                except Exception as exc:
                    print(f"cleanup attempt {attempt + 1} failed: {type(exc).__name__}", flush=True)
                    time.sleep(2 ** (attempt + 2))
            else:
                report["points_left"] = None

    findings = report.get("findings", [])
    checks = {
        "analysis_done": report["analysis"] == "done",
        "six_findings": len(findings) == 6,
        "all_stored_quotes_verify": bool(findings) and all(f["unverified_stored"] == 0 for f in findings),
        "maud_dims_with_clause_have_quotes": all(f["facts"] > 0 for f in findings if f["dimension"] in MAUD_DIMENSIONS and f["clause_found"]),
        "served_by_recorded": bool(findings) and all(f["served_by"] for f in findings),
        "matter_cleaned_up": report["points_left"] == 0,
    }
    if "groq" in report:
        g = report["groq"]
        checks.update({
            "groq_prompts_within_5000": g["max_prompt_tokens"] <= GROQ_INPUT_LIMIT,
            "groq_max_tokens_clamped": g["max_tokens_sent"] == [GROQ_OUTPUT_LIMIT],
            "groq_zero_429s": "RateLimitError" not in g["provider_errors"],
        })
    report["checks"] = checks
    out = VAR_DIR / "phase3" / f"exit_{args.contract}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
