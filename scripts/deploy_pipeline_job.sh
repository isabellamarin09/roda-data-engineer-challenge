set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project)}"
REGION="${REGION:-us-central1}"
REPO="${REPO:-roda-challenge}"
IMAGE_NAME="${IMAGE_NAME:-roda-pipeline}"
JOB_NAME="${JOB_NAME:-roda-pipeline-job}"

IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${IMAGE_NAME}:latest"

echo "Project: ${PROJECT_ID}"
echo "Region:  ${REGION}"
echo "Repo:    ${REPO}"
echo "Image:   ${IMAGE_URI}"
echo "Job:     ${JOB_NAME}"

if ! gcloud artifacts repositories describe "${REPO}" --location="${REGION}" >/dev/null 2>&1; then
  echo "Creating Artifact Registry repo: ${REPO}"
  gcloud artifacts repositories create "${REPO}" \
    --repository-format=docker \
    --location="${REGION}" \
    --description="Roda data engineer challenge images"
fi

gcloud auth configure-docker "${REGION}-docker.pkg.dev" -q

docker build -f Dockerfile.pipeline -t "${IMAGE_URI}" .
docker push "${IMAGE_URI}"

if gcloud run jobs describe "${JOB_NAME}" --region "${REGION}" >/dev/null 2>&1; then
  echo "Updating Cloud Run Job..."
  gcloud run jobs update "${JOB_NAME}" \
    --image "${IMAGE_URI}" \
    --region "${REGION}" \
    --set-env-vars "PYTHONUNBUFFERED=1,PYTHONPATH=/app" \
    --max-retries 0
else
  echo "Creating Cloud Run Job..."
  gcloud run jobs create "${JOB_NAME}" \
    --image "${IMAGE_URI}" \
    --region "${REGION}" \
    --set-env-vars "PYTHONUNBUFFERED=1,PYTHONPATH=/app" \
    --max-retries 0
fi

echo " Deployed: ${JOB_NAME}"
echo "Run with: gcloud run jobs execute ${JOB_NAME} --region ${REGION} --wait"
