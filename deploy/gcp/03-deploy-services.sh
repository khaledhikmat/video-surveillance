#!/usr/bin/env bash
# Builds container images in Cloud Build -> Artifact Registry and deploys
# configuration-backend, inference-backend, frontend (and optional mock-webhook)
# to Google Cloud Run. Used both for manual Mac deploys and GitHub Actions CI/CD.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

IMAGE_TAG="${IMAGE_TAG:-$(git -C "${REPO_ROOT}" rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M%S)}"
TARGET_SERVICE="${1:-all}" # all | config | inference | frontend | webhook

echo "==> Deploying Video Detectors (target=${TARGET_SERVICE}, tag=${IMAGE_TAG}, project=${PROJECT_ID}, region=${REGION})"

build_image() {
  local name="$1"
  local context_dir="$2"
  local image_uri="${AR_REGISTRY}/${name}:${IMAGE_TAG}"
  echo "==> Building ${image_uri} from ${context_dir}..."
  gcloud builds submit "${context_dir}" \
    --tag="${image_uri}" \
    --project="${PROJECT_ID}" \
    --region="${REGION}" \
    --quiet
}

get_service_url() {
  local svc="$1"
  gcloud run services describe "${svc}" \
    --region="${REGION}" \
    --project="${PROJECT_ID}" \
    --format="value(status.url)" 2>/dev/null || true
}

should_deploy() {
  [ "${TARGET_SERVICE}" = "all" ] || [ "${TARGET_SERVICE}" = "$1" ]
}

# 1. Optional mock-webhook receiver
WEBHOOK_URL="$(get_service_url "${SVC_WEBHOOK}")"
if [ "${DEPLOY_MOCK_WEBHOOK}" = "true" ] && should_deploy "webhook"; then
  build_image "mock-webhook" "${REPO_ROOT}/mock-webhook"
  echo "==> Deploying ${SVC_WEBHOOK}..."
  gcloud run deploy "${SVC_WEBHOOK}" \
    --image="${AR_REGISTRY}/mock-webhook:${IMAGE_TAG}" \
    --region="${REGION}" \
    --project="${PROJECT_ID}" \
    --service-account="${SA_FRONTEND}" \
    --allow-unauthenticated \
    --port=8090 \
    --memory=256Mi \
    --min-instances=0 \
    --max-instances=2 \
    --set-env-vars="WEBHOOK_SECRET=acme-webhook-secret" \
    --quiet
  WEBHOOK_URL="$(get_service_url "${SVC_WEBHOOK}")"
fi

# 2. configuration-backend (Cloud SQL Postgres, SSE-ready)
CONFIG_URL="$(get_service_url "${SVC_CONFIG}")"
EXISTING_INF_URL="$(get_service_url "${SVC_INFERENCE}")"
if should_deploy "config"; then
  build_image "configuration-backend" "${REPO_ROOT}/configuration-backend"
  echo "==> Deploying ${SVC_CONFIG}..."
  DEMO_WH_TARGET="${WEBHOOK_URL:+${WEBHOOK_URL}/webhook}"
  CFG_ENV="CLOUDSQL_INSTANCE_CONNECTION_NAME=${CLOUDSQL_CONN},DB_NAME=${SQL_DB_CONFIG},DB_USER=${SQL_USER},SEED_DEMO_DATA=true,APPLIANCE_TIMEOUT_SEC=30"
  if [ -n "${DEMO_WH_TARGET}" ]; then
    CFG_ENV="${CFG_ENV},DEMO_WEBHOOK_URL=${DEMO_WH_TARGET}"
  fi
  if [ -n "${EXISTING_INF_URL}" ]; then
    CFG_ENV="${CFG_ENV},INFERENCE_BACKEND_URL=${EXISTING_INF_URL}"
  fi
  gcloud run deploy "${SVC_CONFIG}" \
    --image="${AR_REGISTRY}/configuration-backend:${IMAGE_TAG}" \
    --region="${REGION}" \
    --project="${PROJECT_ID}" \
    --service-account="${SA_CONFIG}" \
    --add-cloudsql-instances="${CLOUDSQL_CONN}" \
    --allow-unauthenticated \
    --port=8080 \
    --memory=512Mi \
    --cpu=1 \
    --timeout=3600 \
    --min-instances=0 \
    --max-instances=1 \
    --set-env-vars="${CFG_ENV}" \
    --set-secrets="DB_PASSWORD=${SECRET_DB_PASSWORD}:latest,INTERNAL_SERVICE_API_KEY=${SECRET_INTERNAL_API_KEY}:latest" \
    --quiet
  CONFIG_URL="$(get_service_url "${SVC_CONFIG}")"
fi

if [ -z "${CONFIG_URL}" ]; then
  echo "ERROR: ${SVC_CONFIG} URL not found. Deploy config first or run with target=all." >&2
  exit 1
fi

# 3. inference-backend (ADK Workflow + Gemini + Cloud SQL sessions + GCS evidence)
INFERENCE_URL="$(get_service_url "${SVC_INFERENCE}")"
if should_deploy "inference"; then
  build_image "inference-backend" "${REPO_ROOT}/inference-backend"
  echo "==> Deploying ${SVC_INFERENCE} (queue_backend=${INFER_QUEUE_BACKEND})..."
  CPU_THROTTLING_FLAG="--cpu-throttling"
  if [ "${INFER_QUEUE_BACKEND}" = "memory" ]; then
    CPU_THROTTLING_FLAG="--no-cpu-throttling"
  fi
  gcloud run deploy "${SVC_INFERENCE}" \
    --image="${AR_REGISTRY}/inference-backend:${IMAGE_TAG}" \
    --region="${REGION}" \
    --project="${PROJECT_ID}" \
    --service-account="${SA_INFERENCE}" \
    --add-cloudsql-instances="${CLOUDSQL_CONN}" \
    --allow-unauthenticated \
    "${CPU_THROTTLING_FLAG}" \
    --port=8080 \
    --memory=1Gi \
    --cpu=1 \
    --timeout=300 \
    --min-instances=0 \
    --max-instances=4 \
    --set-env-vars="DETECTOR_MODEL=${DETECTOR_MODEL},DESCRIPTION_MODE=${DESCRIPTION_MODE},DESCRIPTION_MODEL=${DESCRIPTION_MODEL},DETECTION_EXECUTION_MODE=${DETECTION_EXECUTION_MODE},INFER_DEFAULT_MODE=${INFER_DEFAULT_MODE},INFER_QUEUE_BACKEND=${INFER_QUEUE_BACKEND},CLOUD_TASKS_QUEUE=${CLOUD_TASKS_QUEUE},INFER_WORKERS=${INFER_WORKERS},INFER_QUEUE_MAX_SIZE=${INFER_QUEUE_MAX_SIZE},GOOGLE_GENAI_USE_VERTEXAI=${GOOGLE_GENAI_USE_VERTEXAI},GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${GOOGLE_CLOUD_LOCATION},MOCK_INFERENCE=${MOCK_INFERENCE},CONFIG_BACKEND_URL=${CONFIG_URL},EVIDENCE_BUCKET=${EVIDENCE_BUCKET},INGEST_BUCKET=${EVIDENCE_BUCKET},GCS_SIGNING_SERVICE_ACCOUNT=${SA_INFERENCE},CLOUDSQL_INSTANCE_CONNECTION_NAME=${CLOUDSQL_CONN},SESSION_DB_NAME=${SQL_DB_SESSIONS},DB_USER=${SQL_USER},OTEL_TO_CLOUD=${OTEL_TO_CLOUD},OTEL_SERVICE_NAME=${SVC_INFERENCE},OTEL_RESOURCE_ATTRIBUTES=service.version=${IMAGE_TAG},OTEL_METRICS_FLUSH_MIN_INTERVAL_SEC=${OTEL_METRICS_FLUSH_MIN_INTERVAL_SEC}" \
    --set-secrets="GEMINI_API_KEY=${SECRET_GEMINI_API_KEY}:latest,DB_PASSWORD=${SECRET_DB_PASSWORD}:latest,INTERNAL_SERVICE_API_KEY=${SECRET_INTERNAL_API_KEY}:latest" \
    --quiet
  INFERENCE_URL="$(get_service_url "${SVC_INFERENCE}")"

  echo "==> Wiring PUBLIC_BASE_URL and INFERENCE_BACKEND_URL..."
  gcloud run services update "${SVC_INFERENCE}" \
    --region="${REGION}" \
    --project="${PROJECT_ID}" \
    --update-env-vars="PUBLIC_BASE_URL=${INFERENCE_URL}" \
    --quiet
  gcloud run services update "${SVC_CONFIG}" \
    --region="${REGION}" \
    --project="${PROJECT_ID}" \
    --update-env-vars="INFERENCE_BACKEND_URL=${INFERENCE_URL}" \
    --quiet
fi

if [ -z "${INFERENCE_URL}" ]; then
  echo "ERROR: ${SVC_INFERENCE} URL not found. Deploy inference first or run with target=all." >&2
  exit 1
fi

# 4. frontend (Nginx + React, server-side X-API-Key injection from Secret Manager)
FRONTEND_URL="$(get_service_url "${SVC_FRONTEND}")"
if should_deploy "frontend"; then
  build_image "frontend" "${REPO_ROOT}/frontend"
  echo "==> Deploying ${SVC_FRONTEND} (IAP=${ENABLE_FRONTEND_IAP})..."
  if [ "${ENABLE_FRONTEND_IAP}" = "true" ]; then
    IAP_FLAG=()
    RUN_GROUP=(gcloud run)
    if gcloud run deploy --help 2>&1 | grep -q -- '--iap'; then
      IAP_FLAG=(--iap)
    elif gcloud beta run deploy --help 2>&1 | grep -q -- '--iap'; then
      RUN_GROUP=(gcloud beta run)
      IAP_FLAG=(--iap)
    fi
    "${RUN_GROUP[@]}" deploy "${SVC_FRONTEND}" \
      --image="${AR_REGISTRY}/frontend:${IMAGE_TAG}" \
      --region="${REGION}" \
      --project="${PROJECT_ID}" \
      --service-account="${SA_FRONTEND}" \
      --no-allow-unauthenticated \
      "${IAP_FLAG[@]}" \
      --port=8080 \
      --memory=256Mi \
      --cpu=1 \
      --timeout=3600 \
      --min-instances=0 \
      --max-instances=4 \
      --set-env-vars="CONFIG_BACKEND_URL=${CONFIG_URL},INFERENCE_BACKEND_URL=${INFERENCE_URL}" \
      --set-secrets="PROXY_API_KEY=${SECRET_INTERNAL_API_KEY}:latest" \
      --quiet
  else
    gcloud run deploy "${SVC_FRONTEND}" \
      --image="${AR_REGISTRY}/frontend:${IMAGE_TAG}" \
      --region="${REGION}" \
      --project="${PROJECT_ID}" \
      --service-account="${SA_FRONTEND}" \
      --allow-unauthenticated \
      --port=8080 \
      --memory=256Mi \
      --cpu=1 \
      --timeout=3600 \
      --min-instances=0 \
      --max-instances=4 \
      --set-env-vars="CONFIG_BACKEND_URL=${CONFIG_URL},INFERENCE_BACKEND_URL=${INFERENCE_URL}" \
      --set-secrets="PROXY_API_KEY=${SECRET_INTERNAL_API_KEY}:latest" \
      --quiet
  fi
  FRONTEND_URL="$(get_service_url "${SVC_FRONTEND}")"
fi

echo ""
echo "=================================================================="
echo " Video Detectors Deployed to GCP (${PROJECT_ID} / ${REGION})"
echo "=================================================================="
echo " Frontend UI          : ${FRONTEND_URL}"
echo " Configuration Backend: ${CONFIG_URL}"
echo " Inference Backend    : ${INFERENCE_URL}"
if [ -n "${WEBHOOK_URL}" ]; then
  echo " Mock Webhook Sink    : ${WEBHOOK_URL}/deliveries"
fi
echo ""
echo "To connect your local Mac appliance, put this in .env.onprem:"
echo "  CONFIG_BACKEND_URL=${CONFIG_URL}"
echo "  INFERENCE_BACKEND_URL=${INFERENCE_URL}"
echo "  TENANT_ID=tenant-acme"
echo "  API_KEY=acme-dev-api-key"
echo "Then run:"
echo "  docker compose -f docker-compose.onprem.yml --env-file .env.onprem up --build"
echo "=================================================================="
