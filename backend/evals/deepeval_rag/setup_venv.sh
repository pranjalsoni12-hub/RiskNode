#!/usr/bin/env bash
# Builds backend/.venv-eval for the DeepEval harness: the exact production pins plus DeepEval and the
# packages it adds (constraints-eval.txt), all without letting DeepEval's click/rich bounds move a
# production pin. Run from anywhere: evals/deepeval_rag/setup_venv.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
PYTHON="${PYTHON:-python3.10}"

"$PYTHON" -m venv .venv-eval
.venv-eval/bin/python -m pip install --quiet --upgrade "pip==24.3.1"
.venv-eval/bin/python -m pip install --quiet -r requirements-dev.txt -c constraints.txt
.venv-eval/bin/python -m pip install --quiet --no-deps -r requirements-eval.txt
.venv-eval/bin/python -m pip install --quiet --no-deps -r constraints-eval.txt
.venv-eval/bin/python -c "import deepeval, dspy, langfuse; print('eval venv ready: deepeval', deepeval.__version__)"
