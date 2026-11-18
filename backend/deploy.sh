#!/bin/sh
# Build the API image with Cloud Build and deploy it to Cloud Run with the settings in
# architecture.md §17. Run from backend/:
#
#   PROJECT=my-project REGION=asia-south1 ./deploy.sh
#
# Secrets (--set-secrets) and FRONTEND_URL are set once on the service; a redeploy keeps them.
set -eu

: "${PROJECT:?set PROJECT}" "${REGION:?set REGION}"
SERVICE=${SERVICE:-risknode-api}
IMAGE="$REGION-docker.pkg.dev/$PROJECT/risknode/api:$(date +%Y%m%d-%H%M)"

gcloud builds submit --project "$PROJECT" --tag "$IMAGE" .

# 2 GiB: an analysis peaked at ~627 MiB (DSPy, LiteLLM and the ONNX embedders) and killed a
# 512 MiB instance; /tmp caches also count as memory on Cloud Run.
gcloud run deploy "$SERVICE" \
  --project "$PROJECT" \
  --region "$REGION" \
  --image "$IMAGE" \
  --port 8000 \
  --cpu 1 \
  --memory 2Gi \
  --min-instances 0 \
  --max-instances 1 \
  --no-cpu-throttling \
  --timeout 900
