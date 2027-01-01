#!/usr/bin/env bash
# One-time idempotent GCP bootstrap: APIs, Artifact Registry, Cloud SQL Postgres,
# GCS evidence bucket, and dedicated least-privilege service accounts.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

echo "==> Bootstrapping GCP project ${PROJECT_ID} in ${REGION}"
gcloud config set project "${PROJECT_ID}" >/dev/null

echo "==> Enabling required GCP APIs..."
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  sqladmin.googleapis.com \
  secretmanager.googleapis.com \
  storage.googleapis.com \
  cloudtasks.googleapis.com \
  aiplatform.googleapis.com \
  monitoring.googleapis.com \
  telemetry.googleapis.com \
  cloudtrace.googleapis.com \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  sts.googleapis.com \
  --project="${PROJECT_ID}" \
  --quiet

# Brief pause so newly enabled APIs propagate before describe/create calls
sleep 5

echo "==> Ensuring Artifact Registry repository (${AR_REPO})..."
if ! gcloud artifacts repositories describe "${AR_REPO}" \
  --location="${REGION}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" \
    --repository-format=docker \
    --location="${REGION}" \
    --description="Video Detectors container images" \
    --project="${PROJECT_ID}"
else
  echo "    Already exists: ${AR_REGISTRY}"
fi

echo "==> Ensuring GCS evidence bucket (gs://${EVIDENCE_BUCKET})..."
if ! gcloud storage buckets describe "gs://${EVIDENCE_BUCKET}" \
  --project="${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${EVIDENCE_BUCKET}" \
    --location="${REGION}" \
    --uniform-bucket-level-access \
    --project="${PROJECT_ID}"
else
  echo "    Already exists: gs://${EVIDENCE_BUCKET}"
fi

echo "==> Ensuring Cloud Tasks queue (${CLOUD_TASKS_QUEUE_NAME})..."
if ! gcloud tasks queues describe "${CLOUD_TASKS_QUEUE_NAME}" \
  --location="${REGION}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud tasks queues create "${CLOUD_TASKS_QUEUE_NAME}" \
    --location="${REGION}" \
    --max-dispatches-per-second=20 \
    --max-concurrent-dispatches=16 \
    --max-attempts=5 \
    --min-backoff=5s \
    --max-backoff=60s \
    --project="${PROJECT_ID}"
else
  echo "    Already exists: ${CLOUD_TASKS_QUEUE}"
fi

echo "==> Ensuring Cloud SQL PostgreSQL 15 instance (${SQL_INSTANCE}, tier=${SQL_TIER})..."
if ! gcloud sql instances describe "${SQL_INSTANCE}" \
  --project="${PROJECT_ID}" >/dev/null 2>&1; then
  echo "    Creating Cloud SQL instance (this typically takes 5-8 minutes)..."
  gcloud sql instances create "${SQL_INSTANCE}" \
    --database-version=POSTGRES_15 \
    --edition=ENTERPRISE \
    --tier="${SQL_TIER}" \
    --region="${REGION}" \
    --storage-type=SSD \
    --storage-size=10GB \
    --storage-auto-increase \
    --project="${PROJECT_ID}"
else
  echo "    Already exists: ${CLOUDSQL_CONN}"
fi

echo "==> Ensuring PostgreSQL databases (${SQL_DB_CONFIG}, ${SQL_DB_SESSIONS})..."
for db in "${SQL_DB_CONFIG}" "${SQL_DB_SESSIONS}"; do
  if ! gcloud sql databases describe "${db}" \
    --instance="${SQL_INSTANCE}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
    gcloud sql databases create "${db}" \
      --instance="${SQL_INSTANCE}" \
      --project="${PROJECT_ID}"
  else
    echo "    Already exists: ${db}"
  fi
done

ensure_sa() {
  local sa_name="$1"
  local display_name="$2"
  local sa_email="${sa_name}@${PROJECT_ID}.iam.gserviceaccount.com"
  if ! gcloud iam service-accounts describe "${sa_email}" \
    --project="${PROJECT_ID}" >/dev/null 2>&1; then
    gcloud iam service-accounts create "${sa_name}" \
      --display-name="${display_name}" \
      --project="${PROJECT_ID}"
  else
    echo "    Service account exists: ${sa_email}"
  fi
}

echo "==> Ensuring dedicated runtime service accounts..."
ensure_sa "${SA_CONFIG_NAME}" "Video Detectors Configuration Backend SA"
ensure_sa "${SA_INFERENCE_NAME}" "Video Detectors Inference Backend SA"
ensure_sa "${SA_FRONTEND_NAME}" "Video Detectors Frontend UI SA"

echo "==> Granting least-privilege IAM roles..."
for sa in "${SA_CONFIG}" "${SA_INFERENCE}"; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${sa}" \
    --role="roles/cloudsql.client" \
    --condition=None >/dev/null
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${sa}" \
    --role="roles/logging.logWriter" \
    --condition=None >/dev/null
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${sa}" \
    --role="roles/cloudtrace.agent" \
    --condition=None >/dev/null
done

gcloud storage buckets add-iam-policy-binding "gs://${EVIDENCE_BUCKET}" \
  --member="serviceAccount:${SA_INFERENCE}" \
  --role="roles/storage.objectAdmin" >/dev/null

# Allow vs-inference-sa to sign GCS V4 upload URLs keylessly via IAM signBlob
gcloud iam service-accounts add-iam-policy-binding "${SA_INFERENCE}" \
  --member="serviceAccount:${SA_INFERENCE}" \
  --role="roles/iam.serviceAccountTokenCreator" \
  --project="${PROJECT_ID}" >/dev/null

# Allow vs-inference-sa to call Vertex AI directly when GOOGLE_GENAI_USE_VERTEXAI=true
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_INFERENCE}" \
  --role="roles/aiplatform.user" \
  --condition=None >/dev/null

# Allow vs-inference-sa to enqueue async jobs into Cloud Tasks
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_INFERENCE}" \
  --role="roles/cloudtasks.enqueuer" \
  --condition=None >/dev/null

# Allow vs-inference-sa to export OpenTelemetry custom metrics to Cloud Monitoring
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_INFERENCE}" \
  --role="roles/monitoring.metricWriter" \
  --condition=None >/dev/null

echo ""
echo "Bootstrap complete! Next step:"
echo "  export GEMINI_API_KEY=\"your-gemini-api-key\""
echo "  bash deploy/gcp/02-create-secrets.sh"
