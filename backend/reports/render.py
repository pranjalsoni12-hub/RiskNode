"""Server-rendered, print-ready HTML for a report and for the requisition list. PDF export is the
browser's print (architecture.md section 6): the stylesheet's @media print rules lay out the pages."""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from itertools import groupby
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.schemas import ReportOut, RequisitionOut
from ingestion.classify import DOC_TYPES
from reports.assemble import SECTIONS, report_date
from reports.protection import PROTECTIONS
from reports.requisitions import EXPORT_COLUMNS, export_rows

TEMPLATES = Path(__file__).resolve().parent / "templates"
GAP_STATUS = {"missing": "Missing", "expired": "Expired", "omitted_from_public_filing": "Omitted from public filing"}
FORMATS = {"full": "Full report", "red_flag": "Red-flag report", "hybrid": "Hybrid report"}


@lru_cache(maxsize=1)
def _environment() -> Environment:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]),
                      trim_blocks=True, lstrip_blocks=True)
    env.globals.update(sections=dict(SECTIONS), doc_types=DOC_TYPES, gap_status=GAP_STATUS, protections=PROTECTIONS,
                       formats=FORMATS)
    return env


def _css() -> str:
    return (TEMPLATES / "report.css").read_text(encoding="utf-8")


def render_html(report: ReportOut) -> str:
    env = _environment()
    documents = {d.id: d.filename for d in report.documents_reviewed}
    gap_groups = [(name, list(gaps)) for name, gaps in groupby(report.missing_documents, key=lambda g: g.category_name)]
    return env.get_template("report.html.j2").render(
        report=report, date=report_date(report), documents=documents, css=_css(), gap_groups=gap_groups,
        module_ids={m.id for m in report.modules}, matrix_ids={r.finding_id for r in report.matrix},
        numbers={r.finding_id: r.number for r in report.matrix},
        counts={r: sum(row.rating == r for row in report.matrix) for r in ("Red", "Amber", "Green")},
    )


def render_requisitions_html(matter_name: str, requisitions: list[RequisitionOut]) -> str:
    rows = export_rows(requisitions)
    groups = [(domain, [r for _, r in pairs]) for domain, pairs in groupby(zip([r.category_name for r in requisitions], rows),
                                                                            key=lambda p: p[0])]
    return _environment().get_template("requisitions.html.j2").render(
        matter_name=matter_name, groups=groups, columns=EXPORT_COLUMNS, css=_css(),
        date=datetime.now().strftime("%d %B %Y"), open_count=sum(r.status in ("open", "sent") for r in requisitions),
    )
