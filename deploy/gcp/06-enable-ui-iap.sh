#!/usr/bin/env bash
# Enables Cloud Run native Identity-Aware Proxy (IAP) on video-surveillance-ui,
# removes public allUsers access, grants the IAP service agent run.invoker, and
# grants roles/iap.httpsResourceAccessor to the specified user/group members.
#
# Usage:
#   bash deploy/gcp/06-enable-ui-iap.sh
#   IAP_ALLOWED_MEMBERS="user:alice@example.com,user:bob@example.com" bash deploy/gcp/06-enable-ui-iap.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

if [ -z "${IAP_ALLOWED_MEMBERS:-}" ]; then
  ACTIVE_ACCOUNT="$(gcloud config get-value account 2>/dev/null || true)"
  if [ -z "${ACTIVE_ACCOUNT}" ]; then
    echo "ERROR: Set IAP_ALLOWED_MEMBERS (e.g. IAP_ALLOWED_MEMBERS='user:you@example.com')" >&2
    exit 1
  fi
  IAP_ALLOWED_MEMBERS="user:${ACTIVE_ACCOUNT}"
fi

PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
IAP_SA="service-${PROJECT_NUMBER}@gcp-sa-iap.iam.gserviceaccount.com"

echo "==> Enabling iap.googleapis.com and ensuring IAP service agent..."
gcloud services enable iap.googleapis.com --project="${PROJECT_ID}" --quiet
gcloud beta services identity create --service=iap.googleapis.com --project="${PROJECT_ID}" >/dev/null 2>&1 || true

echo "==> Removing public allUsers invoker access from ${SVC_FRONTEND} (if present)..."
gcloud run services remove-iam-policy-binding "${SVC_FRONTEND}" \
  --region="${REGION}" \
  --project="${PROJECT_ID}" \
  --member="allUsers" \
  --role="roles/run.invoker" \
  --quiet >/dev/null 2>&1 || true

echo "==> Enabling native IAP on Cloud Run service ${SVC_FRONTEND}..."
if gcloud run services update --help 2>&1 | grep -q -- '--iap'; then
  gcloud run services update "${SVC_FRONTEND}" \
    --region="${REGION}" \
    --project="${PROJECT_ID}" \
    --iap \
    --quiet
elif gcloud beta run services update --help 2>&1 | grep -q -- '--iap'; then
  gcloud beta run services update "${SVC_FRONTEND}" \
    --region="${REGION}" \
    --project="${PROJECT_ID}" \
    --iap \
    --quiet
else
  echo "ERROR: Your local gcloud CLI does not support Cloud Run --iap yet." >&2
  echo "Run: gcloud components update" >&2
  echo "Then re-run: bash deploy/gcp/06-enable-ui-iap.sh" >&2
  exit 1
fi

echo "==> Granting roles/run.invoker to IAP Service Agent (${IAP_SA})..."
gcloud run services add-iam-policy-binding "${SVC_FRONTEND}" \
  --region="${REGION}" \
  --project="${PROJECT_ID}" \
  --member="serviceAccount:${IAP_SA}" \
  --role="roles/run.invoker" \
  --quiet >/dev/null

echo "==> Granting roles/iap.httpsResourceAccessor to: ${IAP_ALLOWED_MEMBERS}"
IFS=',' read -ra MEMBERS <<< "${IAP_ALLOWED_MEMBERS}"
for raw_member in "${MEMBERS[@]}"; do
  member="$(echo "${raw_member}" | xargs)"
  [ -z "${member}" ] && continue
  # Automatically prefix plain emails with user:
  if [[ "${member}" != *:* ]]; then
    member="user:${member}"
  fi
  echo "    Allowing ${member}"
  gcloud beta iap web add-iam-policy-binding \
    --resource-type=cloud-run \
    --service="${SVC_FRONTEND}" \
    --region="${REGION}" \
    --project="${PROJECT_ID}" \
    --member="${member}" \
    --role="roles/iap.httpsResourceAccessor" \
    --quiet >/dev/null
done

FRONTEND_URL="$(gcloud run services describe "${SVC_FRONTEND}" --region="${REGION}" --project="${PROJECT_ID}" --format='value(status.url)')"
echo ""
echo "=================================================================="
echo " Cloud Run IAP Enabled on ${SVC_FRONTEND}"
echo "=================================================================="
echo " Protected UI URL : ${FRONTEND_URL}"
echo " Allowed Members  : ${IAP_ALLOWED_MEMBERS}"
echo ""
echo "Note: IAM/IAP propagation can take ~1-2 minutes on the first enable."
echo "Open ${FRONTEND_URL} in an incognito window to verify Google Sign-In."
echo "=================================================================="
