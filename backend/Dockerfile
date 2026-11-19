# syntax=docker/dockerfile:1
# RiskNode API image for Google Cloud Run. Build context: backend/.
#
#   gcloud builds submit --tag "$REGION-docker.pkg.dev/$PROJECT/risknode/api:$(date +%Y%m%d-%H%M)"
#   docker buildx build --platform linux/amd64 -t risknode-api .      # local; Cloud Run runs amd64
#
# Python 3.10 is the interpreter every pin was verified on; move the base, requirements.txt and
# constraints.txt together, and only after the test suite passes on the new interpreter.

ARG PYTHON_IMAGE=python:3.10.22-slim-bookworm@sha256:5be5aaecb962a41567bc8041f1e9e3432cb085b037fe057f9a562630b2e4b370

# --- build: dependencies and embedding models ----------------------------------------------------
FROM ${PYTHON_IMAGE} AS build

ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 FASTEMBED_CACHE_PATH=/opt/fastembed
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

# Wheels only: no package runs a build script inside the image. constraints.txt pins every
# transitive version to the verified set.
COPY requirements.txt constraints.txt /build/
RUN pip install --only-binary=:all: -r /build/requirements.txt -c /build/constraints.txt

# Bake the dense and BM25 models in, so a cold start never downloads them and the running service
# never calls Hugging Face. The model names come from ingestion/embed.py.
COPY ingestion/embed.py /build/embed.py
RUN cd /build && python -c "from embed import DENSE_MODEL, SPARSE_MODEL; \
from fastembed import SparseTextEmbedding, TextEmbedding; \
TextEmbedding(DENSE_MODEL); SparseTextEmbedding(SPARSE_MODEL)"

# --- runtime -----------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE}

# Caches go to /tmp, the only writable path on Cloud Run besides var/ (there is no home directory).
# /tmp is in memory there, so the DSPy disk cache is capped at 128 MiB, and the fastembed cache
# holds only symlinks to the baked models (ingestion/embed.py link_baked_models, run at startup).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    FASTEMBED_MODELS=/opt/fastembed \
    FASTEMBED_CACHE_PATH=/tmp/fastembed_cache \
    DSPY_CACHEDIR=/tmp/dspy_cache \
    DSPY_CACHE_LIMIT=134217728 \
    HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    PORT=8000

RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin risknode

# Root-owned and read-only to the app user: the service cannot rewrite its own code or models.
COPY --from=build /opt/venv /opt/venv
COPY --from=build /opt/fastembed /opt/fastembed

# An allowlist of what the API imports. datasets/frozen/ (gate and sealed splits), tests/, var/,
# .venv/ and every .env stay out of the image; .dockerignore repeats this.
WORKDIR /srv/backend
COPY app/ app/
COPY db/ db/
COPY ingestion/ ingestion/
COPY outreach/ outreach/
COPY rag/ rag/
COPY reports/ reports/
COPY retrieval/ retrieval/
COPY checklists/ checklists/
COPY evals/__init__.py evals/prompt_length.py evals/
COPY datasets/*.py datasets/
COPY spikes/__init__.py spikes/_common.py spikes/

# Readable whatever the source modes were. Besides /tmp (caches), the only writable path is var/,
# for the per-instance LLM rate ledger (SQLite); matter data lives in Neon.
RUN chmod -R a+rX,go-w /srv/backend && mkdir var && chown risknode:risknode var
USER risknode

EXPOSE 8000
# One worker per instance: analyses run as in-process background tasks. Cloud Run sends SIGTERM
# 10 s before it stops an instance; uvicorn drains for 8 s of that.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"$PORT\" --workers 1 --no-server-header --timeout-graceful-shutdown 8"]
