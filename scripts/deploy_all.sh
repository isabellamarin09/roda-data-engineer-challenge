#!/usr/bin/env bash
# Deploy all Cloud Run Jobs to GCP
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project)}"
REGION="${REGION:-us-central1}"
REPO="${REPO:-roda-challenge}"

echo "=== Deploying all Roda services ==="
echo "Project: ${PROJECT_ID} | Region: ${REGION} | Repo: ${REPO}"

bash scripts/deploy_pipeline_job.sh
bash scripts/deploy_enricher.sh
bash scripts/deploy_syncer.sh

# Deploy Cloud Workflows
gcloud workflows deploy roda-pipeline \
  --location="${REGION}" \
  --source=workflows/pipeline.yaml \
  --set-env-vars="SLACK_WEBHOOK_URL=${SLACK_WEBHOOK_URL:-}"

echo "=== All services deployed ==="
echo "Run pipeline with:"
echo "  gcloud workflows run roda-pipeline --location=${REGION}"
