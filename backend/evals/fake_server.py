"""Offline API for browser walkthroughs: the real app with a fake LM, an in-memory Qdrant and a
hash encoder, as in tests/test_api.py. Nothing leaves the machine.

    .venv/bin/python -m evals.fake_server --port 8001

The fake rates Deal Protection Red and Interim Covenants Green (the rest Amber), so the summary
check, the red-flag format and the requisition guard all have something to work on.
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

import uvicorn
from qdrant_client import QdrantClient

from app.analysis import Services
from app.llm.ledger import ProviderLedger
from app.main import create_app
from tests.fakes import RoutingClient, fake_lm
from tests.test_pipeline import handlers
from tests.test_retrieval import HashEncoder


def walkthrough_handlers() -> dict:
    h = handlers()

    def finding(prompt: str) -> dict:
        rating = "Red" if "Deal Protection" in prompt else "Green" if "Interim Covenants" in prompt else "Amber"
        return {"finding": {
            "rating": rating,
            "rationale": f"The extracted termination fee terms drive the buyer's exposure on this dimension ({rating}).",
            "fact_ids": ["E1"], "recommended_action": "Confirm the fee amount and its triggers with the seller's counsel.",
            "clause_found": True}}

    h["finding"] = finding
    return h


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    data = Path(tempfile.mkdtemp(prefix="risknode-fake-"))
    services = Services(
        db_path=data / "fake.db", qdrant=QdrantClient(":memory:"), encoder=HashEncoder(),
        lm_factory=lambda data_class, region: fake_lm(RoutingClient(walkthrough_handlers()), ProviderLedger(data / "ledger.db"),
                                                      name="gemini", trains=True),
        certified_model="gemini",
    )
    uvicorn.run(create_app(services), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
