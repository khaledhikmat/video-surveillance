#!/usr/bin/env bash
# One-time secret provisioning in Google Secret Manager + Cloud SQL app user setup.
# Reads GEMINI_API_KEY from your shell env (never committed to git or written to disk).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

if [ -z "${GEMINI_API_KEY:-}" ]; then
  echo "ERROR: GEMINI_API_KEY is not set in your environment." >&2
  echo "Run: export GEMINI_API_KEY=\"your-key\" && bash deploy/gcp/02-create-secrets.sh" >&2
  exit 1
fi

INTERNAL_SERVICE_API_KEY="${INTERNAL_SERVICE_API_KEY:-$(openssl rand -hex 24)}"
DB_PASSWORD="${DB_PASSWORD:-$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 28)}"

upsert_secret() {
  local secret_name="$1"
  local secret_value="$2"
  if ! gcloud secrets describe "${secret_name}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
    gcloud secrets create "${secret_name}" \
      --replication-policy="automatic" \
      --project="${PROJECT_ID}" >/dev/null
    echo "    Created secret: ${secret_name}"
  else
    echo "    Adding new version to secret: ${secret_name}"
  fi
  printf '%s' "${secret_value}" | gcloud secrets versions add "${secret_name}" \
    --data-file=- \
    --project="${PROJECT_ID}" >/dev/null
}

grant_secret_access() {
  local secret_name="$1"
  local sa_email="$2"
  gcloud secrets add-iam-policy-binding "${secret_name}" \
    --member="serviceAccount:${sa_email}" \
    --role="roles/secretmanager.secretAccessor" \
    --project="${PROJECT_ID}" >/dev/null
}

echo "==> Writing secrets to Secret Manager in ${PROJECT_ID}..."
upsert_secret "${SECRET_GEMINI_API_KEY}" "${GEMINI_API_KEY}"
upsert_secret "${SECRET_INTERNAL_API_KEY}" "${INTERNAL_SERVICE_API_KEY}"
upsert_secret "${SECRET_DB_PASSWORD}" "${DB_PASSWORD}"

echo "==> Granting per-secret secretAccessor permissions..."
grant_secret_access "${SECRET_GEMINI_API_KEY}" "${SA_INFERENCE}"

grant_secret_access "${SECRET_DB_PASSWORD}" "${SA_CONFIG}"
grant_secret_access "${SECRET_DB_PASSWORD}" "${SA_INFERENCE}"

grant_secret_access "${SECRET_INTERNAL_API_KEY}" "${SA_CONFIG}"
grant_secret_access "${SECRET_INTERNAL_API_KEY}" "${SA_INFERENCE}"
grant_secret_access "${SECRET_INTERNAL_API_KEY}" "${SA_FRONTEND}"

echo "==> Creating/updating Cloud SQL user (${SQL_USER}) on ${SQL_INSTANCE}..."
if gcloud sql users list --instance="${SQL_INSTANCE}" --project="${PROJECT_ID}" \
  --format="value(name)" | grep -qx "${SQL_USER}"; then
  gcloud sql users set-password "${SQL_USER}" \
    --instance="${SQL_INSTANCE}" \
    --password="${DB_PASSWORD}" \
    --project="${PROJECT_ID}" >/dev/null
  echo "    Updated password for Cloud SQL user: ${SQL_USER}"
else
  gcloud sql users create "${SQL_USER}" \
    --instance="${SQL_INSTANCE}" \
    --password="${DB_PASSWORD}" \
    --project="${PROJECT_ID}" >/dev/null
  echo "    Created Cloud SQL user: ${SQL_USER}"
fi

echo ""
echo "Secrets and Cloud SQL user configured cleanly!"
echo "Next step: deploy all services to Cloud Run:"
echo "  bash deploy/gcp/03-deploy-services.sh"
