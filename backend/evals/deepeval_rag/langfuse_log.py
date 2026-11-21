"""Publish the golden dataset and each scored version to Langfuse as a dataset experiment run.

The dataset items are upserted by stable ids, so re-syncing is idempotent. An experiment run replays
the stored results: its task returns each case's recorded output and retrieved context, and its
evaluator returns the DeepEval scores with the judge's reasons as comments. Nothing is re-run and
no LLM is called here. Only the fictional sample-room content and judge prose leave the machine.
"""

from __future__ import annotations

import atexit
import json
import os
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone

from evals.deepeval_rag.dataset import Dataset
from evals.deepeval_rag.run_deepeval import CHECKS, METRICS

DATASET_NAME = "risknode-rag-golden-v1"
EXPERIMENT_NAME = "risknode-rag"
ENV = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")


def configured(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return all((env.get(k) or "").strip() for k in ENV)


def client_from_env(env: Mapping[str, str] | None = None):
    from langfuse import Langfuse

    env = os.environ if env is None else env
    client = Langfuse(public_key=env["LANGFUSE_PUBLIC_KEY"].strip(), secret_key=env["LANGFUSE_SECRET_KEY"].strip(),
                      base_url=env["LANGFUSE_BASE_URL"].strip())
    atexit.register(client.flush)
    return client


def item_id(case_id: str, dataset_name: str = DATASET_NAME) -> str:
    return f"{dataset_name}-{case_id}"  # Langfuse item ids are global, so prefix the dataset


def sync_dataset(client, dataset: Dataset, name: str = DATASET_NAME) -> int:
    meta = {k: v for k, v in dataset.meta.items() if k in ("data_class", "source", "jurisdiction", "deal")}
    client.create_dataset(name=name, description="RiskNode RAG and legal-reasoning golden cases (NexaPay sample room)",
                          metadata=meta)
    for case in dataset.cases:
        client.create_dataset_item(
            dataset_name=name, id=item_id(case["id"], name),
            input={k: case[k] for k in ("question", "dimension", "side", "case_type")},
            expected_output={"rating": case["expected_rating"], "answer": case["expected_answer"]},
            metadata={"case_id": case["id"], "documents": case["documents"], "must_not_cite": case["must_not_cite"]},
        )
    return len(dataset.cases)


def evaluations(scored: dict) -> list:
    """The DeepEval scores (with the judge's reasons) and the deterministic checks of one case."""
    from langfuse.experiment import Evaluation

    out = []
    for name in METRICS:
        m = scored["metrics"][name]
        if m["score"] is not None:
            out.append(Evaluation(name=name, value=float(m["score"]), comment=m["reason"]))
    for name in CHECKS:
        value = scored["checks"][name]
        if value is not None:
            out.append(Evaluation(name=name, value=float(value)))
    return out


def run_name(config: Mapping, now: datetime | None = None) -> str:
    """Unique per publish (Langfuse run names are exact), so a re-score never merges into an old run."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M UTC")
    return f"{config['version']} scope={config['scope']} k={config['top_k']} {stamp}"


def log_experiment(client, rows: Sequence[dict], scored: Sequence[dict], name: str = DATASET_NAME):
    """One dataset run for the version, linked to the dataset items the version covered."""
    by_case = {r["id"]: r for r in rows}
    scores = {s["id"]: s for s in scored}
    config = rows[0]["config"]
    items = [i for i in client.get_dataset(name).items if (i.metadata or {}).get("case_id") in by_case]

    def task(*, item, **_):
        row = by_case[item.metadata["case_id"]]
        return {"case_id": row["id"], "actual_output": row["actual_output"], "actual_rating": row["actual_rating"],
                "retrieval_context": row["retrieval_context"], "retrieval_sources": row["retrieval_sources"],
                "guards": row["guards"]}

    def evaluator(*, output, **_):
        return evaluations(scores[output["case_id"]])

    metadata = {k: (v if isinstance(v, str) else json.dumps(v)) for k, v in {
        "version": config["version"], "scope": config["scope"], "top_k": config["top_k"], "model": config["model"],
        "judge": scored[0]["judge"], "data_class": config["data_class"]}.items()}
    name_of_run = run_name(config)
    result = client.run_experiment(name=EXPERIMENT_NAME, run_name=name_of_run, data=items, task=task,
                                   evaluators=[evaluator], max_concurrency=4, metadata=metadata,
                                   description="Real RiskNode pipeline scored with DeepEval (judge reasons as comments)")
    return result, name_of_run


def publish(dataset: Dataset, rows: Sequence[dict], scored: Sequence[dict], client=None) -> None:
    client = client or client_from_env()
    try:
        sync_dataset(client, dataset)
        result, name_of_run = log_experiment(client, rows, scored)
        url = getattr(result, "dataset_run_url", None)
        print(f"Langfuse: {len(rows)} items in {DATASET_NAME}, run '{name_of_run}'" + (f" -> {url}" if url else ""))
    finally:
        client.flush()
