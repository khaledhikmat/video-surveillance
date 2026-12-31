#!/usr/bin/env bash
# Teardown helper for dev environments.
# Default: deletes Cloud Run services and pauses Cloud SQL to stop compute billing
# while keeping your database & evidence intact. Pass --all to permanently delete
# Cloud SQL, GCS bucket, Artifact Registry, and secrets.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

DELETE_ALL="${1:-}"

echo "==> Deleting Cloud Run services in ${PROJECT_ID}/${REGION}..."
for svc in "${SVC_FRONTEND}" "${SVC_INFERENCE}" "${SVC_CONFIG}" "${SVC_WEBHOOK}"; do
  gcloud run services delete "${svc}" \
    --region="${REGION}" --project="${PROJECT_ID}" --quiet 2>/dev/null || true
done

if [ "${DELETE_ALL}" = "--all" ]; then
  echo "==> Permanently deleting Cloud SQL instance ${SQL_INSTANCE}..."
  gcloud sql instances delete "${SQL_INSTANCE}" --project="${PROJECT_ID}" --quiet || true

  echo "==> Permanently deleting GCS bucket gs://${EVIDENCE_BUCKET}..."
  gcloud storage rm --recursive "gs://${EVIDENCE_BUCKET}" --project="${PROJECT_ID}" || true

  echo "==> Permanently deleting Cloud Tasks queue ${CLOUD_TASKS_QUEUE_NAME}..."
  gcloud tasks queues delete "${CLOUD_TASKS_QUEUE_NAME}" \
    --location="${REGION}" --project="${PROJECT_ID}" --quiet || true

  echo "==> Permanently deleting Artifact Registry repo ${AR_REPO}..."
  gcloud artifacts repositories delete "${AR_REPO}" \
    --location="${REGION}" --project="${PROJECT_ID}" --quiet || true

  echo "==> Permanently deleting secrets..."
  for sec in "${SECRET_GEMINI_API_KEY}" "${SECRET_INTERNAL_API_KEY}" "${SECRET_DB_PASSWORD}"; do
    gcloud secrets delete "${sec}" --project="${PROJECT_ID}" --quiet || true
  done
  echo "Full teardown complete."
else
  echo "==> Pausing Cloud SQL instance ${SQL_INSTANCE} (activation-policy=NEVER)..."
  gcloud sql instances patch "${SQL_INSTANCE}" \
    --activation-policy=NEVER \
    --project="${PROJECT_ID}" --quiet || true
  echo ""
  echo "Cloud Run services deleted and Cloud SQL paused."
  echo "To resume Cloud SQL later: gcloud sql instances patch ${SQL_INSTANCE} --activation-policy=ALWAYS --project=${PROJECT_ID}"
  echo "To permanently delete everything: bash deploy/gcp/04-teardown-gcp.sh --all"
fi
