"""The analysis job: run RiskPipeline over a matter and store its findings and report."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import dspy
from qdrant_client import QdrantClient

from db import connect
from ingestion.classify import analysed
from ingestion.tag import DIMENSIONS
from rag.pipeline import MatterContext, RiskPipeline, reference_guidance
from rag.signatures import DIMENSION_NAMES
from reports.assemble import agreement_document_ids, matter_profile, store_report
from retrieval.encoder import Encoder
from retrieval.matter_index import search_matter

logger = logging.getLogger(__name__)


@dataclass
class Services:
    """Everything the API touches outside the database, injectable for tests."""

    db_path: Path | None                                  # None: DATABASE_URL, else RISKNODE_DB_PATH (db.connect)
    qdrant: QdrantClient
    encoder: Encoder
    lm_factory: Callable[[str, str | None], dspy.LM]      # (data_class, org_region) -> LM
    certified_model: str = "deploy"
    reference: QdrantClient | None = None                 # reference_kb client, for hop-2 guidance
    count_tokens: Callable[[str], int] | None = None
    program_factory: Callable[[], RiskPipeline] = RiskPipeline
    _program: RiskPipeline | None = field(default=None, repr=False)

    @property
    def program(self) -> RiskPipeline:
        if self._program is None:
            self._program = self.program_factory()
        return self._program


def matter_context(services: Services, conn, matter_id: str, jurisdiction: str,
                   progress: Callable[[str, str | None, int, int], None] | None = None,
                   side: str = "buy") -> MatterContext:
    encode = lru_cache(maxsize=256)(services.encoder.query)
    scope = agreement_document_ids(conn, matter_id)
    return MatterContext(
        retrieve=lambda queries, k: search_matter(conn, services.qdrant, matter_id, queries, limit=k,
                                                  document_ids=scope),
        encode=encode,
        jurisdiction=jurisdiction,
        guidance=reference_guidance(services.reference) if services.reference is not None else None,
        progress=progress,
        side=side,
    )


def progress_json(stage: str, done: int, total: int = len(DIMENSIONS), dimension: str | None = None) -> str:
    return json.dumps({"stage": stage, "dimensions_done": done, "dimensions_total": total,
                       "dimension": DIMENSION_NAMES.get(dimension) if dimension else None})


def analysed_data_classes(conn, matter_id: str) -> set[str]:
    """Data classes of the documents the transaction-agreement analysis reads."""
    scope = agreement_document_ids(conn, matter_id)
    return {r["data_class"] for r in conn.execute(
        "SELECT id, data_class, doc_type, scope FROM documents WHERE matter_id = ?", (matter_id,))
        if analysed(r["doc_type"], r["scope"]) and (scope is None or r["id"] in scope)}


def run_analysis(services: Services, job_id: str) -> None:
    conn = connect(services.db_path)
    last = {"done": 0, "total": len(DIMENSIONS)}

    def record(stage: str, dimension: str | None, done: int, total: int) -> None:
        last.update(done=done, total=total)
        with conn:
            conn.execute("UPDATE job_queue SET progress_json = ? WHERE id = ?",
                         (progress_json(stage, done, total, dimension), job_id))

    try:
        job = conn.execute("SELECT * FROM job_queue WHERE id = ?", (job_id,)).fetchone()
        matter = conn.execute("SELECT * FROM matters WHERE id = ?", (job["matter_id"],)).fetchone()
        with conn:
            conn.execute("UPDATE job_queue SET status = 'running', started_at = ? WHERE id = ?", (time.time(), job_id))
        classes = analysed_data_classes(conn, matter["id"])
        if not classes:
            raise ValueError("the matter has no documents for the transaction-agreement analysis")
        data_class = "private" if "private" in classes else "public"
        lm = services.lm_factory(data_class, matter["org_region"])

        with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
            prediction = services.program(matter_context(services, conn, matter["id"], matter["jurisdiction"], record,
                                                         side=matter_profile(matter).side))

        finding_ids, now = [], time.time()
        with conn:
            for position, result in enumerate(prediction.dimensions, 1):
                finding_id = uuid.uuid4().hex
                finding_ids.append(finding_id)
                certified = bool(result.served_by) and all(s.startswith(f"{services.certified_model}/") for s in result.served_by)
                f = result.finding
                conn.execute(
                    "INSERT INTO findings (id, matter_id, job_id, position, dimension, rating, rationale, recommended_action,"
                    " clause_found, facts_json, answers_json, fact_ids_json, served_by_json, certified, dropped_facts,"
                    " dropped_answers, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (finding_id, matter["id"], job_id, position, result.dimension, f["rating"], f["rationale"],
                     f["recommended_action"], int(f["clause_found"]), json.dumps(result.facts), json.dumps(result.answers),
                     json.dumps(f["fact_ids"]), json.dumps(result.served_by), int(certified), result.dropped_facts,
                     result.dropped_answers, now),
                )
            report_id = store_report(conn, matter_id=matter["id"], job_id=job_id, prediction=prediction,
                                     finding_ids=finding_ids, now=now)
            conn.execute(
                "UPDATE job_queue SET status = 'done', finished_at = ?, progress_json = ?, result_json = ? WHERE id = ?",
                (time.time(), progress_json("done", len(prediction.dimensions), len(prediction.dimensions)), json.dumps({
                    "executive_summary": prediction.executive_summary,
                    "finding_ids": finding_ids,
                    "report_id": report_id,
                    "instruction_tokens": prediction.instruction_tokens,
                }), job_id),
            )
    except Exception as exc:  # the job records its failure; the API stays up
        logger.exception("analysis %s failed", job_id)
        with conn:
            conn.execute(
                "UPDATE job_queue SET status = 'failed', finished_at = ?, error = ?, progress_json = ? WHERE id = ?",
                (time.time(), f"{type(exc).__name__}: {str(exc)[:500]}", progress_json("failed", last["done"], last["total"]),
                 job_id),
            )
    finally:
        conn.close()
