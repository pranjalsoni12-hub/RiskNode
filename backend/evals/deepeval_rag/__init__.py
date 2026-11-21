"""DeepEval RAG and legal-reasoning harness over the real RiskNode pipeline (architecture.md section 9).

    .venv-eval/bin/python -m evals.deepeval_rag.run_inference --version v2 --scope agreement --top-k 8
    .venv-eval/bin/python -m evals.deepeval_rag.run_deepeval --version v2
    .venv-eval/bin/python -m evals.deepeval_rag.summarize_and_compare --version v2
    .venv-eval/bin/python -m evals.deepeval_rag.compare_experiments --write

DeepEval lives in its own virtualenv (requirements-eval.txt): its click and rich bounds conflict
with the production pins, so it never enters requirements.txt or the Cloud Run image.
"""

import os
from pathlib import Path

# Before any deepeval import: no telemetry, and no .env read behind load_env()'s back. The only
# egress is the judge provider and, when configured, Langfuse.
os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "1"
os.environ["DEEPEVAL_DISABLE_DOTENV"] = "1"
# DeepEval's own per-task timeout cancels a test case while the judge is politely backing off from a
# 429, and the cancelled case is dropped from the results. The judge already bounds every call (the
# provider read timeout, five attempts), so DeepEval's timeouts are off.
os.environ["DEEPEVAL_DISABLE_TIMEOUTS"] = "1"

PACKAGE_DIR = Path(__file__).resolve().parent
ARTIFACTS_DIR = PACKAGE_DIR / "artifacts"
DATASET_PATH = PACKAGE_DIR / "eval_dataset.jsonl"
THRESHOLD = 0.7
