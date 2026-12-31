#!/usr/bin/env bash
# One-time setup of keyless Workload Identity Federation (WIF) so GitHub Actions
# in khaledhikmat/video-surveillance can deploy to GCP without static JSON keys.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

POOL_ID="${WIF_POOL_ID:-github-actions-pool}"
PROVIDER_ID="${WIF_PROVIDER_ID:-github-provider}"

PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"

echo "==> Setting up GitHub Actions WIF for ${GITHUB_REPO} in ${PROJECT_ID} (${PROJECT_NUMBER})..."

if ! gcloud iam service-accounts describe "${SA_DEPLOYER}" \
  --project="${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${SA_DEPLOYER_NAME}" \
    --display-name="GitHub Actions Cloud Run Deployer" \
    --project="${PROJECT_ID}"
fi

echo "==> Granting deployer IAM roles to ${SA_DEPLOYER}..."
for role in \
  roles/run.admin \
  roles/cloudbuild.builds.editor \
  roles/artifactregistry.writer \
  roles/storage.admin \
  roles/serviceusage.serviceUsageConsumer \
  roles/logging.viewer; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${SA_DEPLOYER}" \
    --role="${role}" \
    --condition=None >/dev/null
done

# Allow deployer SA to attach runtime SAs to Cloud Run services and trigger Cloud Build
for runtime_sa in "${SA_CONFIG}" "${SA_INFERENCE}" "${SA_FRONTEND}" "${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"; do
  gcloud iam service-accounts add-iam-policy-binding "${runtime_sa}" \
    --member="serviceAccount:${SA_DEPLOYER}" \
    --role="roles/iam.serviceAccountUser" \
    --project="${PROJECT_ID}" >/dev/null 2>&1 || true
done

# Also allow default Cloud Build SA / Compute SA if builds submit uses it
if ! gcloud iam workload-identity-pools describe "${POOL_ID}" \
  --location="global" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools create "${POOL_ID}" \
    --location="global" \
    --display-name="GitHub Actions Pool" \
    --project="${PROJECT_ID}"
fi

if ! gcloud iam workload-identity-pools providers describe "${PROVIDER_ID}" \
  --location="global" \
  --workload-identity-pool="${POOL_ID}" \
  --project="${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools providers create-oidc "${PROVIDER_ID}" \
    --location="global" \
    --workload-identity-pool="${POOL_ID}" \
    --display-name="GitHub OIDC Provider" \
    --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="google.subject=assertion.sub,attribute.actor=assertion.actor,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
    --attribute-condition="assertion.repository == '${GITHUB_REPO}'" \
    --project="${PROJECT_ID}"
fi

WIF_MEMBER="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/attribute.repository/${GITHUB_REPO}"
gcloud iam service-accounts add-iam-policy-binding "${SA_DEPLOYER}" \
  --project="${PROJECT_ID}" \
  --role="roles/iam.workloadIdentityUser" \
  --member="${WIF_MEMBER}" >/dev/null

WIF_PROVIDER_FULL="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/providers/${PROVIDER_ID}"

echo ""
echo "=================================================================="
echo " GitHub Actions WIF Configured for ${GITHUB_REPO}"
echo "=================================================================="
echo "Add these two Repository Variables in GitHub:"
echo "  Settings -> Secrets and variables -> Actions -> Variables"
echo ""
echo "  GCP_WORKLOAD_IDENTITY_PROVIDER = ${WIF_PROVIDER_FULL}"
echo "  GCP_SERVICE_ACCOUNT            = ${SA_DEPLOYER}"
echo ""
echo "Or set them directly with GitHub CLI:"
echo "  gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --repo ${GITHUB_REPO} --body \"${WIF_PROVIDER_FULL}\""
echo "  gh variable set GCP_SERVICE_ACCOUNT --repo ${GITHUB_REPO} --body \"${SA_DEPLOYER}\""
echo "=================================================================="
