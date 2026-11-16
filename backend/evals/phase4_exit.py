"""Phase 4 exit check: a real MAUD contract to a rendered, printed Tier 1 report, live.

    caffeinate -i .venv/bin/python -m evals.phase4_exit --contract contract_55

1. Creates a matter, uploads a post-closing integration fixture (out of scope, so the exclusion
   shows) and the contract (public), and runs the analysis on the public chain.
2. Fetches the report JSON and HTML, and prints the HTML to PDF with headless Chrome.
3. Checks: all six sections render; every summary sentence links to a finding anchor, every
   Red finding is cited, and every figure is in the cited findings; the matrix is the code sort
   of the stored findings; each module starts its own printed page; nothing internal leaks.
4. Closes the matter and confirms its vectors are gone.

Uses val contracts only; the gate and sealed splits are never sent to an LLM here.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app, default_services
from app.paths import VAR_DIR, db_path
from datasets.build_maud import maud_dir
from db import connect
from evals.retrieval_recall import load_rows
from rag.pipeline import DimensionResult, summary_findings
from reports.assemble import SECTIONS
from reports.matrix import build_matrix
from reports.summary_checks import check_summary
from retrieval import collections as mc

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
POST_CLOSING = (
    "POST-CLOSING INTEGRATION UNDERTAKINGS\n\nAfter completion the buyer will integrate payroll, IT systems and the "
    "finance function of the acquired business.\n\n"
) * 4
LEAKS = ("trace_id", "langfuse", "mlflow", "served_by", "summary_raw", "zai-org", "glm-", "gemini", "groq", "cerebras", "mistral")


def section_text(html: str, section_id: str) -> str:
    m = re.search(rf'<section id="{section_id}"[^>]*>(.*?)</section>', html, re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(1))).strip() if m else ""


def print_pdf(html_path: Path, pdf_path: Path) -> dict:
    if not CHROME.exists():
        return {"printed": False, "reason": "Chrome not found"}
    subprocess.run([str(CHROME), "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                    f"--print-to-pdf={pdf_path}", html_path.as_uri()], check=True, capture_output=True, timeout=120)
    import fitz

    with fitz.open(pdf_path) as pdf:
        pages = [page.get_text("blocks") for page in pdf]
    # The first two text blocks of each page (a section heading may precede the first module),
    # to see which module headings open a page.
    tops = [" ".join(" ".join(b[4].split()) for b in sorted(p, key=lambda b: (b[1], b[0]))[:2]) for p in pages if p]
    return {"printed": True, "pages": len(pages), "page_tops": tops}


def stored_check(services, job_id: str, summary: str) -> dict:
    """Re-run the summary check from the stored findings, as the pipeline built them."""
    conn = connect(services.db_path)
    try:
        rows = conn.execute("SELECT * FROM findings WHERE job_id = ? ORDER BY position", (job_id,)).fetchall()
        raw = json.loads(conn.execute("SELECT checks_json FROM reports WHERE job_id = ?", (job_id,)).fetchone()[0])
    finally:
        conn.close()
    results = [DimensionResult(r["dimension"], facts=json.loads(r["facts_json"]), finding={
        "rating": r["rating"], "rationale": r["rationale"], "fact_ids": json.loads(r["fact_ids_json"]),
        "recommended_action": r["recommended_action"]}) for r in rows]
    findings = summary_findings(results)
    before, after = check_summary(raw["summary_raw"], findings), check_summary(summary, findings)
    return {
        "rows": [dict(r) for r in rows],
        "raw": raw["summary_raw"], "raw_passed": before.passed, "raw_problems": before.problems(),
        "checked_problems": after.problems(), "checked_passed": after.passed,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--contract", default="contract_55")
    args = parser.parse_args()
    if load_rows("val") and args.contract not in {r["contract"] for r in load_rows("val")}:
        print(f"{args.contract} is not a val contract; refusing to send gate or sealed data")
        return 2

    out_dir = VAR_DIR / "phase4"
    out_dir.mkdir(parents=True, exist_ok=True)
    services = default_services()
    services.db_path = db_path()  # eval matters stay in the local SQLite file, never in Neon
    text =(maud_dir() / "contracts" / f"{args.contract}.txt").read_text(encoding="utf-8")
    result: dict = {"contract": args.contract}
    with TestClient(create_app(services)) as client:
        matter = client.post("/matters", json={"name": f"Phase 4 exit {args.contract}", "jurisdiction": "US",
                                               "org_region": "US"}).json()
        try:
            excluded = client.post(f"/matters/{matter['id']}/documents", data={"data_class": "public"},
                                   files={"file": ("post_closing_integration.txt", POST_CLOSING.encode(), "text/plain")}).json()
            client.post(f"/matters/{matter['id']}/documents", data={"data_class": "public"},
                        files={"file": (f"{args.contract}.txt", text.encode(), "text/plain")})
            t0 = time.time()
            job = client.post(f"/matters/{matter['id']}/analyses").json()
            analysis = client.get(f"/analyses/{job['id']}").json()
            result.update(analysis=analysis["status"], error=analysis["error"], analysis_s=round(time.time() - t0),
                          excluded_scope=excluded["scope"])
            if analysis["status"] == "done":
                report = client.get(f"/matters/{matter['id']}/report").json()
                html = client.get(f"/reports/{report['id']}/html").text
                html_path = out_dir / f"report_{args.contract}.html"
                html_path.write_text(html, encoding="utf-8")
                (out_dir / f"report_{args.contract}.json").write_text(json.dumps(report, indent=2))
                result.update(report=report, html=html, stored=stored_check(services, job["id"], analysis["executive_summary"]),
                              pdf=print_pdf(html_path, out_dir / f"report_{args.contract}.pdf"))
        finally:
            for attempt in range(6):  # this machine's network drops; the startup sweep is the backstop
                try:
                    client.delete(f"/matters/{matter['id']}")
                    result["points_left"] = mc.count_points(services.qdrant, matter["id"])
                    break
                except Exception as exc:
                    print(f"cleanup attempt {attempt + 1} failed: {type(exc).__name__}", flush=True)
                    time.sleep(2 ** (attempt + 2))
            else:
                result["points_left"] = None

    report, html, stored, pdf = (result.pop(k, None) for k in ("report", "html", "stored", "pdf"))
    checks = {"analysis_done": result["analysis"] == "done", "matter_cleaned_up": result["points_left"] == 0}
    if report:
        modules = {m["id"]: m for m in report["modules"]}
        anchors = set(re.findall(r'id="([^"]+)"', html))
        summary_links = re.findall(r'href="#(finding-[^"]+)"', html.split('id="summary"', 1)[1].split("</section>", 1)[0])
        cited = {fid for s in report["executive_summary"] for fid in s["finding_ids"]}
        reds = {fid for fid, m in modules.items() if m["rating"] == "Red"}
        expected_matrix = [r.finding_id for r in build_matrix(stored["rows"])]
        module_tops = [any(f"F{m['number']}" in top and m["dimension_name"] in top for top in pdf.get("page_tops", []))
                       for m in report["modules"]]
        body = (json.dumps(report) + html).lower()
        checks.update({
            "six_sections_render": all(len(section_text(html, sid).split()) > 3 for sid, _ in SECTIONS),
            "excluded_document_listed": [d["filename"] for d in report["documents_excluded"]] == ["post_closing_integration.txt"]
                                        and "due diligence" in section_text(html, "scope"),
            "every_summary_sentence_links": bool(report["executive_summary"])
                                            and all(s["finding_ids"] and set(s["finding_ids"]) <= set(modules)
                                                    for s in report["executive_summary"])
                                            and bool(summary_links) and all(link in anchors for link in summary_links),
            "every_red_cited": reds <= cited,
            "summary_figures_supported": stored["checked_passed"],
            "matrix_is_code_sort": [r["finding_id"] for r in report["matrix"]] == expected_matrix,
            "pdf_each_module_opens_a_page": pdf["printed"] and pdf["pages"] >= 3 and all(module_tops),
            "no_internal_leaks": not [w for w in LEAKS if w in body],
        })
        indemnity = next(m for m in report["modules"] if m["dimension"] == "indemnification_and_baskets")
        result.update(
            ratings={m["dimension_name"]: m["rating"] for m in report["modules"]},
            summary_sentences=len(report["executive_summary"]),
            summary_sentences_removed=report["summary_sentences_removed"],
            summary_generated=sum(s["generated"] for s in report["executive_summary"]),
            raw_summary_passed=stored["raw_passed"], raw_summary_problems=stored["raw_problems"],
            checked_summary=[{"text": s["text"], "cites": s["finding_numbers"]} for s in report["executive_summary"]],
            missing_documents=[(g["item"], g["status"]) for g in report["missing_documents"]],
            pdf_pages=pdf.get("pages"), modules_opening_pages=sum(module_tops),
            leaks=[w for w in LEAKS if w in body],
            indemnification=indemnity["rationale"][:400],
        )
        (out_dir / f"summary_{args.contract}.json").write_text(json.dumps(
            {"raw": stored["raw"], "raw_problems": stored["raw_problems"], "checked": result["checked_summary"]}, indent=2))
    result["checks"] = checks
    (out_dir / f"exit_{args.contract}.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
