# Video Surveillance

Multi-tenant IP camera (RTSP) video surveillance and threat-detection platform built with Golang, Python FastAPI (SQLite locally / Cloud SQL PostgreSQL on GCP), Google ADK Workflows + Gemini (`gemini-helium`), and React.

## Architecture

| Subsystem | Directory | Tech Stack | Default Port | Responsibility |
|---|---|---|---|---|
| **Config Backend** | [configuration-backend](configuration-backend/) | Python FastAPI, SQLAlchemy 2, SQLite / Cloud SQL Postgres | `8011` (Compose) / `8001` (native) | Multi-tenant control plane: tenants, appliances, cameras, extensible detectors, timed camera pause, failover/auto-pairing, UI+email notifications, SSE feed, audit trail |
| **Inference Backend** | [inference-backend](inference-backend/) | Python Google ADK 2.17+ `Workflow`, Gemini (`gemini-helium`) | `8000` | Parallel clip detection with strict first-hit early abort, `ffmpeg` frame capture, durable SQLite / Cloud SQL Human-in-the-Loop (`RequestInput`), GCS evidence storage, HMAC-SHA256 webhook dispatch, A2A + ADK Web UI |
| **Edge Appliance** | [appliance](appliance/) | Go (pure stdlib) + `ffmpeg` | N/A | On-prem pod (`worker` / `manager` / `hybrid`) handling 40+ RTSP cameras: 5s MP4 recording, stagnant-camera motion filter + keepalive sampling, failure watchdog, orphan auto-pairing, plus `sim-camera` simulator |
| **SOC Admin UI** | [frontend](frontend/) | React 19, TypeScript, Vite, Tailwind CSS | `5173` | Central admin console: tenant switcher, live review queue (evidence frame + bbox + 5s clip player), test-clip uploader, camera/detector/pause controls, fleet reconciliation, webhooks, live SSE notifications |
| **Mock Webhook** | [mock-webhook](mock-webhook/) | Python stdlib HTTP | `8090` | Local/cloud downstream webhook receiver verifying HMAC signatures and logging deliveries (`GET /deliveries`) |

## Quick Start (Docker Compose)

1. Export your Gemini API key (or set `MOCK_INFERENCE=true` for offline smoke testing):
   ```bash
   export GEMINI_API_KEY="your-gemini-api-key"
   ```
2. Launch the full stack (including MediaMTX RTSP broker, simulated moving camera, manager + worker appliances, and mock webhook receiver):
   ```bash
   docker compose up --build
   # override env vars
   DESCRIPTION_MODE=frame_only docker compose up --build
   ```
3. Open the SOC Admin UI at [http://localhost:5173](http://localhost:5173).
   - Seeded demo tenant: **Acme Corp** (`tenant-acme`, API key: `acme-dev-api-key`)
   - Internal service key: `dev-internal-key`
   - Mock webhook receipts: [http://localhost:8090/deliveries](http://localhost:8090/deliveries)

## Local Native Development

Run each service in its own terminal:

### 1. Configuration Backend (`:8001`)
```bash
cd configuration-backend
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8001 --reload
```

### 2. Inference Backend (`:8000`)
```bash
cd inference-backend
cp .env.example .env  # set GEMINI_API_KEY (or MOCK_INFERENCE=true)
uv sync               # or pip install -e ".[dev]"
uvicorn app.fast_api_app:app --host 0.0.0.0 --port 8000
```

### 3. React Admin UI (`:5173`)
```bash
cd frontend
npm install
npm run dev
```

### 4. Go Appliance & Mock Webhook
```bash
# Terminal A: Mock webhook receiver (:8090)
python3 mock-webhook/server.py

# Terminal B: Hybrid worker+manager appliance
cd appliance
TENANT_ID=tenant-acme APPLIANCE_ROLE=hybrid API_KEY=acme-dev-api-key go run ./cmd/appliance
```

## Running Tests

```bash
# Configuration Backend
cd configuration-backend && .venv/bin/pytest -v

# Inference Backend
cd inference-backend && ../my-first-agent/.venv/bin/python -m pytest -v

# Go Appliance (with race detector & ffmpeg integration tests)
cd appliance && go test -v -race ./...

# Frontend Typecheck & Production Build
cd frontend && npx tsc --noEmit && npm run build

# Full Cross-Service Live E2E Smoke Test
python3 scripts/e2e_smoke.py
```

## GCP Deployment, Resources & Observability

The cloud control plane (`configuration-backend`, `inference-backend`, `frontend`, and `mock-webhook`) deploys to GCP project **`adk-agents-518720`** in **`us-central1`**, while the Go appliances and RTSP cameras run on-premises via [docker-compose.onprem.yml](docker-compose.onprem.yml). Full deployment & CI/CD instructions live in [deploy/gcp/README.md](deploy/gcp/README.md).

### Where Resources Live in Google Cloud Console

| Resource | Name(s) | Console Link |
|---|---|---|
| **Cloud Run Services** | `video-surveillance-ui`, `video-surveillance-config`, `video-surveillance-inference`, `video-surveillance-mock-webhook` | [Cloud Run](https://console.cloud.google.com/run?project=adk-agents-518720) |
| **Cloud SQL PostgreSQL 15** | `video-surveillance-pg` (DBs: `video_config`, `adk_sessions`) | [Cloud SQL](https://console.cloud.google.com/sql/instances/video-surveillance-pg/overview?project=adk-agents-518720) |
| **Cloud Storage (Evidence)** | `adk-agents-518720-video-evidence` (`evidence/*.jpg`, `*.mp4`) | [Cloud Storage](https://console.cloud.google.com/storage/browser/adk-agents-518720-video-evidence?project=adk-agents-518720) |
| **Secret Manager** | `vs-gemini-api-key`, `vs-internal-api-key`, `vs-db-password` | [Secret Manager](https://console.cloud.google.com/security/secret-manager?project=adk-agents-518720) |
| **Artifact Registry** | `us-central1-docker.pkg.dev/adk-agents-518720/video-surveillance` | [Artifact Registry](https://console.cloud.google.com/artifacts/docker/adk-agents-518720/us-central1/video-surveillance?project=adk-agents-518720) |
| **Cloud Build History** | Container image builds | [Cloud Build](https://console.cloud.google.com/cloud-build/builds;region=us-central1?project=adk-agents-518720) |
| **Service Accounts** | `vs-config-sa`, `vs-inference-sa`, `vs-frontend-sa`, `vs-github-deployer` | [IAM Service Accounts](https://console.cloud.google.com/iam-admin/serviceaccounts?project=adk-agents-518720) |
| **GitHub Actions WIF** | Pool `github-actions-pool` / provider `github-provider` | [Workload Identity Pools](https://console.cloud.google.com/iam-admin/workload-identity-pools?project=adk-agents-518720) |

### Logs & Observability

- **Cloud Logging**: Open [Logs Explorer](https://console.cloud.google.com/logs/query?project=adk-agents-518720) with:
  ```text
  resource.type="cloud_run_revision"
  resource.labels.service_name=("video-surveillance-config" OR "video-surveillance-inference" OR "video-surveillance-ui")
  ```
- **Live terminal log tail**:
  ```bash
  gcloud beta run services logs tail video-surveillance-inference --region=us-central1 --project=adk-agents-518720
  ```
- **Cloud Trace (ADK & Gemini OpenTelemetry Spans)**: [Trace Explorer](https://console.cloud.google.com/traces/explorer?project=adk-agents-518720). *(Currently `OTEL_TO_CLOUD=false` in [deploy/gcp/03-deploy-services.sh](deploy/gcp/03-deploy-services.sh); set it to `true` to stream full ADK workflow & Gemini spans to Cloud Trace.)*

### Connecting On-Premises Appliances to GCP

```bash
cp .env.onprem.example .env.onprem
# Set CONFIG_BACKEND_URL and INFERENCE_BACKEND_URL to your Cloud Run HTTPS URLs
docker compose -f docker-compose.onprem.yml --env-file .env.onprem up --build
```

### Re-deploying a Branch to GCP Without Merging

You can deploy changes from a feature branch directly to Cloud Run before merging to `main`/`master` in two ways:

1. **Directly from your Mac** (works even with local uncommitted changes; requires `gcloud auth login`):
   ```bash
   # Deploy config, inference, and frontend (skip mock-webhook if unchanged)
   DEPLOY_MOCK_WEBHOOK=false DESCRIPTION_MODE=frame_only bash deploy/gcp/03-deploy-services.sh

   # Or deploy a single service (config | inference | frontend | webhook)
   DESCRIPTION_MODE=frame_and_clip bash deploy/gcp/03-deploy-services.sh inference

   # Toggle an env var on Cloud Run without rebuilding (~5s)
   gcloud run services update video-surveillance-inference \
     --region=us-central1 --project=adk-agents-518720 \
     --update-env-vars="DESCRIPTION_MODE=frame_and_clip"
   ```
2. **Via GitHub Actions (`workflow_dispatch`)** on a pushed branch (runs all CI tests + deploys):
   ```bash
   git push -u origin <your-branch>
   gh workflow run deploy-gcp.yml --ref <your-branch> -f target_service=all
   ```
   Or in GitHub: **Actions → Test and Deploy to GCP Cloud Run → Run workflow** → pick your branch and `target_service` (`all`, `config`, `inference`, `frontend`, or `webhook`).

### UI Access Control (Cloud Run IAP)

`video-surveillance-ui` is protected by Google Cloud Run native Identity-Aware Proxy (IAP) using a custom OAuth Web Client (`video-surveillance-iap`). To grant another Google user access, add them in **both** places:

1. **OAuth Audience → Test users** ([Google Auth Platform → Audience](https://console.cloud.google.com/auth/audience?project=adk-agents-518720)): Add their Google email under **Test users** (required while the OAuth consent screen is in *Testing* mode; up to 100 test users).
2. **IAP Access Policy (`roles/iap.httpsResourceAccessor`)**: Authorize them to access `video-surveillance-ui`:
   ```bash
   IAP_ALLOWED_MEMBERS="user:someone@gmail.com" bash deploy/gcp/06-enable-ui-iap.sh
   ```
   Or via Console: [video-surveillance-ui → Security](https://console.cloud.google.com/run/detail/us-central1/video-surveillance-ui/security?project=adk-agents-518720) → IAP **Edit Policy** → add principal with role **IAP-secured Web App User** *(supports individual `user:...` emails or Google Groups `group:...`)*.

### Pausing / Resuming Cloud SQL Between Dev Sessions

Cloud Run services automatically scale to zero when idle (`--min-instances=0`). To pause Cloud SQL without deleting data:

```bash
# Pause Cloud SQL
gcloud sql instances patch video-surveillance-pg --activation-policy=NEVER --project=adk-agents-518720

# Resume Cloud SQL
gcloud sql instances patch video-surveillance-pg --activation-policy=ALWAYS --project=adk-agents-518720
```

## Development/Deployment Cycle

- Create a new branch from main with feature name
- Implement the feature
- Test the feature locally
- Deploy to GCP without merging
- Test the heature in GCP
- Merge to main whicb triggers re-deployment
- Re-test the heature in GCP
- Tag (from Git) using feature description

