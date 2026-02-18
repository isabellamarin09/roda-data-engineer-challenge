#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project)}"
REGION="${REGION:-us-central1}"
REPO="${REPO:-roda-challenge}"
IMAGE_NAME="${IMAGE_NAME:-roda-enricher}"
JOB_NAME="${JOB_NAME:-roda-enricher-job}"

IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${IMAGE_NAME}:latest"

echo "Building enricher image: ${IMAGE_URI}"
docker build -f Dockerfile.enricher -t "${IMAGE_URI}" .
docker push "${IMAGE_URI}"

if gcloud run jobs describe "${JOB_NAME}" --region "${REGION}" > /dev/null 2>&1; then
  gcloud run jobs update "${JOB_NAME}" \
    --image "${IMAGE_URI}" \
    --region "${REGION}" \
    --set-env-vars "PYTHONUNBUFFERED=1,PYTHONPATH=/app" \
    --max-retries 1
else
  gcloud run jobs create "${JOB_NAME}" \
    --image "${IMAGE_URI}" \
    --region "${REGION}" \
    --set-env-vars "PYTHONUNBUFFERED=1,PYTHONPATH=/app" \
    --max-retries 1
fi

echo "Enricher deployed: ${JOB_NAME}"
