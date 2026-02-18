#!/usr/bin/env bash
# setup_secrets.sh — Store sensitive credentials in Secret Manager.
# Run once during initial GCP setup.
# Usage: PROJECT_ID=my-project ./scripts/setup_secrets.sh
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project)}"

echo "Setting up Secret Manager secrets for project: ${PROJECT_ID}"

# Enable Secret Manager API
gcloud services enable secretmanager.googleapis.com --project="${PROJECT_ID}"

# Helper: create or update a secret
create_or_update_secret() {
  local name="$1"
  local value="$2"

  if gcloud secrets describe "${name}" --project="${PROJECT_ID}" > /dev/null 2>&1; then
    echo "  Updating secret: ${name}"
    echo -n "${value}" | gcloud secrets versions add "${name}" \
      --data-file=- --project="${PROJECT_ID}"
  else
    echo "  Creating secret: ${name}"
    echo -n "${value}" | gcloud secrets create "${name}" \
      --data-file=- --project="${PROJECT_ID}" \
      --replication-policy=automatic
  fi
}

# Prompt for values (or set via env vars for automation)
PG_PASSWORD="${PG_PASSWORD:-roda123}"
SLACK_WEBHOOK="${SLACK_WEBHOOK:-}"

create_or_update_secret "roda-pgpassword" "${PG_PASSWORD}"

if [ -n "${SLACK_WEBHOOK}" ]; then
  create_or_update_secret "roda-slack-webhook" "${SLACK_WEBHOOK}"
fi

# Grant access to Cloud Run service account
SA_EMAIL="${SA_EMAIL:-$(gcloud iam service-accounts list --filter='displayName:Compute Engine default service account' --format='value(email)' --project=${PROJECT_ID} | head -1)}"

echo "Granting secretAccessor to: ${SA_EMAIL}"
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/secretmanager.secretAccessor"

echo ""
echo "Done. Set these env vars on your Cloud Run jobs:"
echo "  PGPASSWORD_SECRET=projects/${PROJECT_ID}/secrets/roda-pgpassword/versions/latest"
echo "  SLACK_WEBHOOK_URL_SECRET=projects/${PROJECT_ID}/secrets/roda-slack-webhook/versions/latest"
