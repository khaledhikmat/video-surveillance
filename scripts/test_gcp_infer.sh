#!/usr/bin/env bash
# CLI helper using curl to submit a local 5-second MP4 clip directly to GCP Cloud Run
# (or local Docker Compose) without running the Go appliance.
#
# Supports both upload patterns and both execution modes:
#   --upload gcs   : POST /api/v1/uploads/sign -> PUT to GCS -> POST /api/v1/infer/uri (default)
#   --upload http  : multipart POST /api/v1/infer
#   --mode async   : fire-and-forget 202 Accepted (Cloud Tasks on GCP) (default)
#   --mode sync    : synchronous 200 OK waiting for full result
#
# Examples:
#   bash scripts/test_gcp_infer.sh --health
#   bash scripts/test_gcp_infer.sh /path/to/clip.mp4
#   bash scripts/test_gcp_infer.sh /path/to/clip.mp4 --upload http --mode sync
#   bash scripts/test_gcp_infer.sh /path/to/clip.mp4 --upload gcs --mode sync
#   INF_URL=http://localhost:8000 CFG_URL=http://localhost:8011 bash scripts/test_gcp_infer.sh /path/to/clip.mp4 --upload http --mode sync
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-adk-agents-518720}"
REGION="${REGION:-us-central1}"
SVC_CONFIG="${SVC_CONFIG:-video-surveillance-config}"
SVC_INFERENCE="${SVC_INFERENCE:-video-surveillance-inference}"

TENANT_ID="${TENANT_ID:-tenant-acme}"
API_KEY="${API_KEY:-acme-dev-api-key}"
CAMERA_ID="${CAMERA_ID:-}"
UPLOAD_PATTERN="gcs" # gcs | http
INFER_MODE="async"   # async | sync
HEALTH_ONLY="false"
CLIP_PATH=""

usage() {
  cat <<'EOF'
Usage:
  bash scripts/test_gcp_infer.sh <clip.mp4> [--upload gcs|http] [--mode async|sync] [--camera-id ID]
  bash scripts/test_gcp_infer.sh --health

Options:
  --upload gcs|http     Upload pattern (default: gcs)
  --mode async|sync     Execution mode (default: async)
  --camera-id ID        Target camera ID (auto-picks first camera or creates "Curl Test Cam")
  --tenant-id ID        Tenant ID (default: tenant-acme)
  --api-key KEY         X-API-Key (default: acme-dev-api-key)
  --health              Print /api/v1/health from inference-backend and exit
  -h, --help            Show this help

Environment overrides:
  INF_URL, CFG_URL, PROJECT_ID, REGION, TENANT_ID, API_KEY, CAMERA_ID
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --upload)
      UPLOAD_PATTERN="${2:?Missing value for --upload}"
      shift 2
      ;;
    --mode)
      INFER_MODE="${2:?Missing value for --mode}"
      shift 2
      ;;
    --camera-id)
      CAMERA_ID="${2:?Missing value for --camera-id}"
      shift 2
      ;;
    --tenant-id)
      TENANT_ID="${2:?Missing value for --tenant-id}"
      shift 2
      ;;
    --api-key)
      API_KEY="${2:?Missing value for --api-key}"
      shift 2
      ;;
    --health)
      HEALTH_ONLY="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
    *)
      CLIP_PATH="$1"
      shift
      ;;
  esac
done

pretty_json() {
  python3 -m json.tool 2>/dev/null || cat
}

# Resolve Cloud Run URLs automatically unless explicitly provided via env
if [ -z "${INF_URL:-}" ]; then
  echo "==> Looking up Cloud Run URL for ${SVC_INFERENCE} (${PROJECT_ID}/${REGION})..."
  INF_URL="$(gcloud run services describe "${SVC_INFERENCE}" \
    --region="${REGION}" --project="${PROJECT_ID}" --format='value(status.url)')"
fi
if [ -z "${CFG_URL:-}" ] && [ "${HEALTH_ONLY}" != "true" ]; then
  echo "==> Looking up Cloud Run URL for ${SVC_CONFIG} (${PROJECT_ID}/${REGION})..."
  CFG_URL="$(gcloud run services describe "${SVC_CONFIG}" \
    --region="${REGION}" --project="${PROJECT_ID}" --format='value(status.url)')"
fi

echo "==> GET ${INF_URL}/api/v1/health"
curl -sS "${INF_URL}/api/v1/health" | pretty_json
echo ""

if [ "${HEALTH_ONLY}" = "true" ]; then
  exit 0
fi

if [ -z "${CLIP_PATH}" ] || [ ! -f "${CLIP_PATH}" ]; then
  echo "ERROR: Please provide a valid path to a local .mp4 clip." >&2
  usage >&2
  exit 1
fi

if [ "${UPLOAD_PATTERN}" != "gcs" ] && [ "${UPLOAD_PATTERN}" != "http" ]; then
  echo "ERROR: --upload must be 'gcs' or 'http', got '${UPLOAD_PATTERN}'" >&2
  exit 1
fi

if [ "${INFER_MODE}" != "async" ] && [ "${INFER_MODE}" != "sync" ]; then
  echo "ERROR: --mode must be 'async' or 'sync', got '${INFER_MODE}'" >&2
  exit 1
fi

# Auto-select an existing camera or create "Curl Test Cam" if none exists
if [ -z "${CAMERA_ID}" ]; then
  echo "==> Looking up cameras for tenant '${TENANT_ID}'..."
  CAMS_JSON="$(curl -sS "${CFG_URL}/api/v1/tenants/${TENANT_ID}/cameras" -H "X-API-Key: ${API_KEY}")"
  CAMERA_ID="$(printf '%s' "${CAMS_JSON}" | python3 -c '
import sys, json
data = json.load(sys.stdin)
if isinstance(data, list) and data:
    print(data[0]["id"])
')"
  if [ -z "${CAMERA_ID}" ]; then
    echo "==> No cameras found; creating 'Curl Test Cam' with firearm, fire, crowd detectors..."
    CREATED="$(curl -sS -X POST "${CFG_URL}/api/v1/tenants/${TENANT_ID}/cameras" \
      -H "X-API-Key: ${API_KEY}" \
      -H "Content-Type: application/json" \
      -d '{"name":"Curl Test Cam","location":"Lab","rtsp_url":"rtsp://test/curl","detector_keys":["firearm","fire","crowd"]}')"
    CAMERA_ID="$(printf '%s' "${CREATED}" | python3 -c 'import sys,json; print(json.load(sys.stdin)["id"])')"
  fi
fi

CLIP_NAME="$(basename "${CLIP_PATH}")"
CLIP_BYTES="$(wc -c < "${CLIP_PATH}" | tr -d '[:space:]')"
echo "==> Target: tenant=${TENANT_ID} camera=${CAMERA_ID} clip=${CLIP_NAME} (${CLIP_BYTES} bytes) upload=${UPLOAD_PATTERN} mode=${INFER_MODE}"
echo ""

if [ "${UPLOAD_PATTERN}" = "http" ]; then
  echo "==> POST ${INF_URL}/api/v1/infer?mode=${INFER_MODE} (multipart/form-data)"
  RESP_WITH_META="$(curl -sS -w '\n%{http_code}\n%{time_total}' -X POST "${INF_URL}/api/v1/infer?mode=${INFER_MODE}" \
    -H "X-API-Key: ${API_KEY}" \
    -F "tenant_id=${TENANT_ID}" \
    -F "camera_id=${CAMERA_ID}" \
    -F "appliance_id=manual-upload" \
    -F "file=@${CLIP_PATH};type=video/mp4")"
  TIME_SEC="$(printf '%s' "${RESP_WITH_META}" | tail -n1)"
  HTTP_CODE="$(printf '%s' "${RESP_WITH_META}" | tail -n2 | head -n1)"
  RESP_BODY="$(printf '%s' "${RESP_WITH_META}" | sed '$d' | sed '$d')"
  TOTAL_MS="$(python3 -c 'import sys; print(round(float(sys.argv[1]) * 1000.0, 2))' "${TIME_SEC}")"
  STATUS_LABEL="ok"
  if [ "${HTTP_CODE}" -lt 200 ] || [ "${HTTP_CODE}" -ge 300 ]; then
    STATUS_LABEL="error"
  fi
  echo "==> Reporting HTTP upload latency (${TOTAL_MS} ms) to /api/v1/metrics/upload..."
  curl -sS -o /dev/null -X POST "${INF_URL}/api/v1/metrics/upload" \
    -H "X-API-Key: ${API_KEY}" \
    -H "Content-Type: application/json" \
    -d "{\"tenant_id\":\"${TENANT_ID}\",\"upload_mode\":\"http\",\"infer_mode\":\"${INFER_MODE}\",\"status\":\"${STATUS_LABEL}\",\"transfer_duration_ms\":${TOTAL_MS},\"total_duration_ms\":${TOTAL_MS},\"clip_bytes\":${CLIP_BYTES}}" || true
else
  echo "==> Step 1/3: POST ${INF_URL}/api/v1/uploads/sign"
  SIGN_RESP="$(curl -sS -w '\n%{http_code}\n%{time_total}' -X POST "${INF_URL}/api/v1/uploads/sign" \
    -H "X-API-Key: ${API_KEY}" \
    -H "Content-Type: application/json" \
    -d "{\"tenant_id\":\"${TENANT_ID}\",\"camera_id\":\"${CAMERA_ID}\",\"appliance_id\":\"manual-upload\",\"filename\":\"${CLIP_NAME}\",\"content_type\":\"video/mp4\"}")"
  SIGN_TIME_SEC="$(printf '%s' "${SIGN_RESP}" | tail -n1)"
  SIGN_CODE="$(printf '%s' "${SIGN_RESP}" | tail -n2 | head -n1)"
  SIGN_BODY="$(printf '%s' "${SIGN_RESP}" | sed '$d' | sed '$d')"
  SIGN_MS="$(python3 -c 'import sys; print(round(float(sys.argv[1]) * 1000.0, 2))' "${SIGN_TIME_SEC}")"
  echo "HTTP ${SIGN_CODE} (${SIGN_MS} ms)"
  printf '%s\n' "${SIGN_BODY}" | pretty_json
  if [ "${SIGN_CODE}" -lt 200 ] || [ "${SIGN_CODE}" -ge 300 ]; then
    exit 1
  fi

  UPLOAD_URL="$(printf '%s' "${SIGN_BODY}" | python3 -c 'import sys,json; print(json.load(sys.stdin)["upload_url"])')"
  GCS_URI="$(printf '%s' "${SIGN_BODY}" | python3 -c 'import sys,json; print(json.load(sys.stdin)["gcs_uri"])')"

  echo ""
  echo "==> Step 2/3: PUT ${GCS_URI} (direct to GCS signed URL)"
  PUT_META="$(curl -sS -o /dev/null -w '%{http_code}\n%{time_total}' -X PUT "${UPLOAD_URL}" \
    -H "Content-Type: video/mp4" \
    --data-binary "@${CLIP_PATH}")"
  PUT_TIME_SEC="$(printf '%s' "${PUT_META}" | tail -n1)"
  PUT_CODE="$(printf '%s' "${PUT_META}" | head -n1)"
  TRANSFER_MS="$(python3 -c 'import sys; print(round(float(sys.argv[1]) * 1000.0, 2))' "${PUT_TIME_SEC}")"
  echo "GCS PUT HTTP ${PUT_CODE} (${TRANSFER_MS} ms)"
  if [ "${PUT_CODE}" -lt 200 ] || [ "${PUT_CODE}" -ge 300 ]; then
    echo "ERROR: Direct GCS PUT failed with HTTP ${PUT_CODE}" >&2
    exit 1
  fi

  echo ""
  echo "==> Step 3/3: POST ${INF_URL}/api/v1/infer/uri (mode=${INFER_MODE}, reporting inline sign+transfer metrics)"
  RESP_WITH_META="$(curl -sS -w '\n%{http_code}\n%{time_total}' -X POST "${INF_URL}/api/v1/infer/uri" \
    -H "X-API-Key: ${API_KEY}" \
    -H "Content-Type: application/json" \
    -d "{\"tenant_id\":\"${TENANT_ID}\",\"camera_id\":\"${CAMERA_ID}\",\"appliance_id\":\"manual-upload\",\"gcs_uri\":\"${GCS_URI}\",\"mode\":\"${INFER_MODE}\",\"upload_metrics\":{\"upload_mode\":\"gcs_signed_url\",\"infer_mode\":\"${INFER_MODE}\",\"status\":\"ok\",\"sign_duration_ms\":${SIGN_MS},\"transfer_duration_ms\":${TRANSFER_MS},\"clip_bytes\":${CLIP_BYTES}}}")"
  TRIGGER_TIME_SEC="$(printf '%s' "${RESP_WITH_META}" | tail -n1)"
  HTTP_CODE="$(printf '%s' "${RESP_WITH_META}" | tail -n2 | head -n1)"
  RESP_BODY="$(printf '%s' "${RESP_WITH_META}" | sed '$d' | sed '$d')"
  TRIGGER_MS="$(python3 -c 'import sys; print(round(float(sys.argv[1]) * 1000.0, 2))' "${TRIGGER_TIME_SEC}")"
  TOTAL_MS="$(python3 -c 'import sys; print(round(float(sys.argv[1]) + float(sys.argv[2]) + float(sys.argv[3]), 2))' "${SIGN_MS}" "${TRANSFER_MS}" "${TRIGGER_MS}")"
  STATUS_LABEL="ok"
  if [ "${HTTP_CODE}" -lt 200 ] || [ "${HTTP_CODE}" -ge 300 ]; then
    STATUS_LABEL="error"
  fi
  curl -sS -o /dev/null -X POST "${INF_URL}/api/v1/metrics/upload" \
    -H "X-API-Key: ${API_KEY}" \
    -H "Content-Type: application/json" \
    -d "{\"tenant_id\":\"${TENANT_ID}\",\"upload_mode\":\"gcs_signed_url\",\"infer_mode\":\"${INFER_MODE}\",\"status\":\"${STATUS_LABEL}\",\"trigger_duration_ms\":${TRIGGER_MS},\"total_duration_ms\":${TOTAL_MS}}" || true
fi

echo "HTTP ${HTTP_CODE}"
printf '%s\n' "${RESP_BODY}" | pretty_json

if [ "${INFER_MODE}" = "async" ] && [ "${HTTP_CODE}" = "202" ]; then
  echo ""
  echo "==> Queued asynchronously! Check pending reviews in Cloud SQL or tail inference logs:"
  echo "  curl -s \"${CFG_URL}/api/v1/tenants/${TENANT_ID}/detections?status=pending_review\" -H \"X-API-Key: ${API_KEY}\" | python3 -m json.tool"
  echo "  gcloud beta run services logs tail ${SVC_INFERENCE} --region=${REGION} --project=${PROJECT_ID}"
fi
