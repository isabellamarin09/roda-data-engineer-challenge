#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project)}"
REGION="${REGION:-us-central1}"
REPO="${REPO:-roda-challenge}"
IMAGE_NAME="${IMAGE_NAME:-roda-extractor}"
JOB_NAME="${JOB_NAME:-roda-extractor-job}"

IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${IMAGE_NAME}:latest"

echo "Building extractor image: ${IMAGE_URI}"
docker build -f Dockerfile.extractor -t "${IMAGE_URI}" .
docker push "${IMAGE_URI}"

if gcloud run jobs describe "${JOB_NAME}" --region "${REGION}" > /dev/null 2>&1; then
  gcloud run jobs update "${JOB_NAME}" \
    --image "${IMAGE_URI}" \
    --region "${REGION}" \
    --set-env-vars "PYTHONUNBUFFERED=1,PYTHONPATH=/app" \
    --memory 2Gi \
    --cpu 2 \
    --max-retries 1 \
    --task-timeout 3600
else
  gcloud run jobs create "${JOB_NAME}" \
    --image "${IMAGE_URI}" \
    --region "${REGION}" \
    --set-env-vars "PYTHONUNBUFFERED=1,PYTHONPATH=/app" \
    --memory 2Gi \
    --cpu 2 \
    --max-retries 1 \
    --task-timeout 3600
fi

echo "Extractor deployed: ${JOB_NAME}"
