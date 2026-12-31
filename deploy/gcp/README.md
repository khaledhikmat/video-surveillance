# GCP Cloud Run Deployment Guide

Deploys the cloud plane (`configuration-backend`, `inference-backend`, `frontend`, and optional `mock-webhook`) to GCP project **`adk-agents-518720`** in **`us-central1`**, backed by **Cloud SQL PostgreSQL 15**, **Cloud Storage (GCS)**, and **Secret Manager**—with your on-prem Go appliances remaining on your Mac.

## Prerequisites (on your Mac)

1. `gcloud` CLI authenticated and billing enabled on `adk-agents-518720`:
   ```bash
   gcloud auth login
   gcloud config set project adk-agents-518720
   ```
2. Your Gemini API key ready in your shell (`export GEMINI_API_KEY="..."`).

---

## Step 1 — One-Time GCP Bootstrap (~6–8 min for Cloud SQL creation)

Enables APIs, creates Artifact Registry, GCS evidence bucket, Cloud SQL PostgreSQL 15 (`db-f1-micro`) with databases `video_config` + `adk_sessions`, and least-privilege runtime service accounts:

```bash
bash deploy/gcp/01-bootstrap-gcp.sh
```

## Step 2 — One-Time Secret Manager & DB User Setup

Creates/updates `vs-gemini-api-key`, `vs-internal-api-key`, and `vs-db-password` in Secret Manager (auto-generating strong internal API key & DB password if not exported) and grants per-secret access only to the services that need them:

```bash
export GEMINI_API_KEY="your-gemini-api-key"
bash deploy/gcp/02-create-secrets.sh
```

## Step 3 — Deploy Services to Cloud Run

Builds images via Cloud Build into Artifact Registry and deploys all services in dependency order, wiring their HTTPS URLs together:

```bash
bash deploy/gcp/03-deploy-services.sh
```

At the end, the script prints your live **Frontend UI**, **Configuration Backend**, **Inference Backend**, and **Mock Webhook** URLs plus a ready-to-paste `.env.onprem` block.

*(You can also deploy a single service anytime: `bash deploy/gcp/03-deploy-services.sh inference`.)*

## Step 3b — Lock Down the UI with Cloud Run IAP (Google Sign-In)

Restricts `video-surveillance-ui` behind Identity-Aware Proxy (defaults to allowing your active `gcloud` email, or pass a comma-separated list via `IAP_ALLOWED_MEMBERS`):

```bash
bash deploy/gcp/06-enable-ui-iap.sh
# Or allow multiple users/groups:
# IAP_ALLOWED_MEMBERS="user:you@gmail.com,user:teammate@gmail.com" bash deploy/gcp/06-enable-ui-iap.sh
```

`ENABLE_FRONTEND_IAP=true` is enabled by default in `deploy/gcp/env.sh`, so subsequent manual and GitHub Actions redeploys automatically preserve IAP protection.

---

## Step 4 — Connect Your Local Mac Appliance to GCP

Copy `.env.onprem.example` to `.env.onprem` and paste the two Cloud Run URLs printed by Step 3:

```bash
cp .env.onprem.example .env.onprem
# Edit .env.onprem with your Cloud Run CONFIG_BACKEND_URL and INFERENCE_BACKEND_URL
docker compose -f docker-compose.onprem.yml --env-file .env.onprem up --build
```

Your Mac runs only `mediamtx`, `sim-camera`, `appliance-manager`, and `appliance-worker-1`, talking outbound over HTTPS to Cloud Run with tenant-scoped `X-API-Key: acme-dev-api-key`. Within ~10s, **Simulated Lobby Cam** appears in your Cloud Run UI!

---

## Step 5 — Enable Automated GitHub Actions Deploy on Push to `main`/`master`

Run the one-time keyless Workload Identity Federation (WIF) setup for `khaledhikmat/video-surveillance`:

```bash
bash deploy/gcp/05-setup-github-wif.sh
```

Then set the two printed GitHub Repository Variables (`GCP_WORKLOAD_IDENTITY_PROVIDER` and `GCP_SERVICE_ACCOUNT`) either in GitHub Settings → **Secrets and variables → Actions → Variables** or via the printed `gh variable set` commands.

Every push to `main` or `master` will now automatically run all 4 test suites (`pytest`, `go test -race`, `tsc && vite build`) and deploy to Cloud Run via [.github/workflows/deploy-gcp.yml](../../.github/workflows/deploy-gcp.yml).

### Re-deploying a Feature Branch Without Merging

- **From your Mac:**
  ```bash
  DEPLOY_MOCK_WEBHOOK=false DESCRIPTION_MODE=frame_only bash deploy/gcp/03-deploy-services.sh
  # Or a single service: bash deploy/gcp/03-deploy-services.sh inference
  ```
- **From GitHub Actions (`workflow_dispatch`):** Push your branch and trigger **Actions → Test and Deploy to GCP Cloud Run → Run workflow** on that branch (or run `gh workflow run deploy-gcp.yml --ref <branch> -f target_service=all`).
- **Env-only update without rebuilding:**
  ```bash
  gcloud run services update video-surveillance-inference \
    --region=us-central1 --project=adk-agents-518720 \
    --update-env-vars="DESCRIPTION_MODE=frame_and_clip"
  ```

---

## Cost Control / Teardown

Cloud Run scales to zero when idle; Cloud SQL (`db-f1-micro`) bills while running (~$9–15/month). To pause Cloud SQL and remove Cloud Run services without losing data:

```bash
bash deploy/gcp/04-teardown-gcp.sh
```

To permanently delete all GCP resources (including Cloud SQL, GCS, Artifact Registry, and secrets):

```bash
bash deploy/gcp/04-teardown-gcp.sh --all
```
