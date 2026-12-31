# Video Surveillance

Multi-tenant IP camera (RTSP) video surveillance and threat-detection platform built with Golang, Python FastAPI (SQLite locally / Cloud SQL PostgreSQL on GCP), Google ADK Workflows + Gemini (`gemini-helium`), and React.

## Architecture

| Subsystem | Directory | Tech Stack | Default Port | Responsibility |
|---|---|---|---|---|
| **Config Backend** | [configuration-backend](configuration-backend/) | Python FastAPI, SQLAlchemy 2, SQLite / Cloud SQL Postgres | `8011` (Compose) / `8001` (native) | Multi-tenant control plane: tenants, appliances, cameras, extensible detectors, timed camera pause, failover/auto-pairing, UI+email notifications, SSE feed, audit trail |
| **Inference Backend** | [inference-backend](inference-backend/) | Python Google ADK 2.17+ `Workflow`, Gemini (`gemini-helium`) | `8000` | Configurable parallel clip detection (early-abort or collect-all), `ffmpeg` frame capture, multimodal scene description, durable SQLite / Cloud SQL Human-in-the-Loop (`RequestInput`), GCS evidence storage, HMAC-SHA256 webhook dispatch, A2A + ADK Web UI |
| **Edge Appliance** | [appliance](appliance/) | Go (pure stdlib) + `ffmpeg` | N/A | On-prem pod (`worker` / `manager` / `hybrid`) handling 40+ RTSP cameras: 5s MP4 recording, stagnant-camera motion filter + keepalive sampling, failure watchdog, orphan auto-pairing, plus `sim-camera` simulator |
| **SOC Admin UI** | [frontend](frontend/) | React 19, TypeScript, Vite, Tailwind CSS | `5173` | Central admin console: tenant switcher, live review queue (evidence frame + bbox + 5s clip player), test-clip uploader, camera/detector/pause controls, fleet reconciliation, webhooks, live SSE notifications |
| **Mock Webhook** | [mock-webhook](mock-webhook/) | Python stdlib HTTP | `8090` | Local/cloud downstream webhook receiver verifying HMAC signatures and logging deliveries (`GET /deliveries`) |

## Inference Configuration Guide

Every 5-second MP4 clip entering `inference-backend` runs through this ADK `Workflow`:

```text
load_config ──► parallel_detect ──► extract_frame ──► describe_detection ──► register_review ──► human_review (HITL pause) ──► dispatch_webhooks / record_dismissal
   (skip?)        (clear?)
```

You can inspect the live active settings of any running instance at **`GET /api/v1/health`** (`model`, `description_model`, `description_mode`, `detection_execution_mode`, `infer_default_mode`, `infer_queue_backend`, `queue_depth`, `ingest_bucket`, `media_input_strategy`, `mock_mode`).

### 1. Parallel Detection & Abort Behavior (`DETECTION_EXECUTION_MODE`)

Controls what `parallel_detect_node` does when a camera has multiple detectors attached (e.g., `firearm`, `fire`, `crowd`) and one of them triggers:

| `DETECTION_EXECUTION_MODE` | Aliases | Behavior | Best For |
|---|---|---|---|
| **`respect_detector`** *(default)* | `per_detector`, `detector`, `auto` | Honors each detector's **Early-Abort ON / OFF** toggle in the **Detectors** UI (`abort_on_detect`). Turning Early-Abort OFF on e.g. `crowd` lets `firearm`/`fire` finish; keeping it ON for `firearm` cancels remaining detectors immediately. | Mixed priority fleets where you want UI-level control per detector without redeploying |
| **`no_abort`** | `collect_all`, `parallel_all`, `all`, `off`, `false` | **Never cancels** sibling detectors. All attached detectors finish; every positive hit is collected into `matched_detections` (sorted by highest confidence). | Full situational awareness when multiple threats can co-occur in the same 5s clip |
| **`abort_on_first`** | `strict`, `first_hit`, `abort`, `true` | **Always cancels** remaining in-flight detectors the instant any detector hits above threshold (ignores per-detector flags). | Lowest latency and lowest Gemini token cost |

**How multi-detector hits work (Option A — Unified Review)**:
When multiple detectors fire on the same clip (`no_abort` or `respect_detector` with `abort_on_detect=false`), the system still creates **one** unified `DetectionEvent` and **one** human review:
- The **highest-confidence** hit becomes the primary `detector_key` (used to extract the evidence JPEG frame and headline badge).
- All co-detected hits are preserved in `matched_detections_json`, fed into `describe_detection_node`, shown as `+detector` badges + an **All Matched Detectors** breakdown in the Review UI, and escalate notification severity to `critical` if *any* hit is `firearm` or `fire`.
- On human confirmation, **every** tenant webhook subscribed to *any* matched detector key fires once (deduplicated), with `matched_detectors` and `matched_detections` included in the HMAC-signed payload.

### 2. Post-Extraction Scene Description (`DESCRIPTION_MODE` & `DESCRIPTION_MODEL`)

After `extract_frame_node` captures the evidence JPEG, `describe_detection_node` generates an operator-facing SOC triage brief (always failing open to the detector's initial summary if the call errors):

| `DESCRIPTION_MODE` | Aliases | What Gemini Sees | Trade-off |
|---|---|---|---|
| **`frame_only`** *(default)* | `frame`, `jpeg`, `image` | Extracted JPEG frame + detector context | Fast, low token cost; describes the exact frame the reviewer sees |
| **`frame_and_clip`** | `both`, `frame+clip`, `clip` | Extracted JPEG frame **and** full 5s MP4 clip | Richer motion/intent narrative across the 5 seconds; higher token cost & latency |
| **`disabled`** | `off`, `none`, `false` | Skips extra Gemini call entirely | Zero added latency/cost; uses the initial detector summary |

Set `DESCRIPTION_MODEL` to use a different model for triage briefs (e.g., `gemini-4-neon` for richer narratives while keeping `DETECTOR_MODEL=gemini-helium` for fast clip screening). Leave unset to reuse `DETECTOR_MODEL`.

### 3. Async `202 Accepted` Queue & Cloud Bucket (`gs://`) Upload Patterns

Two independent levers control how clips travel from edge appliances into Gemini:

#### A. Sync (`200 OK`) vs. Fire-and-Forget Async (`202 Accepted`)
- **`INFER_DEFAULT_MODE=sync`** *(default)*: `POST /api/v1/infer` and `POST /api/v1/infer/uri` wait for Gemini + frame capture and return `200 OK` with the final result. Best for the UI **Test Clip Inference** modal.
- **`INFER_DEFAULT_MODE=async`** (or per-request `?mode=async` / form `mode=async`, used by Go appliances via `INFER_ASYNC=true`): immediately enqueues the clip and returns **`202 Accepted`** (`{status: "accepted", job_id, status_url}`). Poll **`GET /api/v1/infer/jobs/{job_id}`** for completion, or wait for the live SSE alert if a threat triggers.
- **Queue backends (`INFER_QUEUE_BACKEND`)**:
  - **`cloud_tasks`** *(default on GCP via `deploy/gcp/env.sh`)*: Managed **push** queue (`CLOUD_TASKS_QUEUE`). Cloud Tasks durably buffers clips, enforces rate/concurrency limits (`20/sec`, `16` concurrent), retries failures (`5s`–`60s` backoff), and HTTP POSTs each task to `POST /api/v1/infer/worker` across auto-scaled Cloud Run instances (no pull/listener daemon required; scales to zero when idle).
  - **`memory`** *(default locally in Docker Compose)*: Bounded in-process `asyncio.Queue` (`INFER_WORKERS=4`, `INFER_QUEUE_MAX_SIZE=128`; returns `429 Too Many Requests` + `Retry-After: 5` on overflow). Intended for local dev and offline tests.

#### B. Upload Pattern (`UPLOAD_MODE` on Go Appliance) & Vertex AI `Part.from_uri("gs://...")`

| Appliance `UPLOAD_MODE` | Flow | Media Input to Gemini | Best For |
|---|---|---|---|
| **`http`** *(default locally)* | Appliance `POST /api/v1/infer` (multipart MP4) → `inference-backend` | Inline `Part.from_bytes` (or stages to GCS when Vertex AI + `INGEST_BUCKET` is enabled) | Local Docker Compose / quick dev |
| **`gcs_signed_url`** *(default in `docker-compose.onprem.yml`)* | 1. Appliance calls `POST /api/v1/uploads/sign` (keyless V4 GCS signed URL)<br>2. Appliance streams `HTTP PUT` directly to GCS (bypassing Cloud Run ingress)<br>3. Appliance calls `POST /api/v1/infer/uri` with `gs://...` *(or attach GCS Eventarc → `POST /api/v1/infer/gcs-event`)* | **Vertex AI (`GOOGLE_GENAI_USE_VERTEXAI=true`)**: native **`Part.from_uri("gs://...", mime_type="video/mp4")`** — zero clip bytes downloaded on `clear` clips!<br>**AI Studio (`GEMINI_API_KEY`)**: downloads once from GCS automatically and falls back to `Part.from_bytes` | Production Cloud Run + 40-camera appliances |

### 4. Complete Inference Environment Reference

| Variable | Default | Purpose |
|---|---|---|
| `DETECTOR_MODEL` | `gemini-helium` | Gemini model used for parallel video threat detection |
| `DETECTION_EXECUTION_MODE` | `respect_detector` | `respect_detector` \| `no_abort` \| `abort_on_first` |
| `DESCRIPTION_MODE` | `frame_only` | `frame_only` \| `frame_and_clip` \| `disabled` |
| `DESCRIPTION_MODEL` | *(same as `DETECTOR_MODEL`)* | Optional separate Gemini model for `describe_detection_node` |
| `INFER_DEFAULT_MODE` | `sync` | Default `/api/v1/infer` behavior when caller omits `mode`: `sync` (`200 OK`) \| `async` (`202 Accepted`) |
| `INFER_QUEUE_BACKEND` | `memory` (local) / `cloud_tasks` (GCP) | Async queue driver: `cloud_tasks` (durable multi-instance push queue) \| `memory` (local worker pool) |
| `CLOUD_TASKS_QUEUE` | *(set by GCP deploy)* | Full Cloud Tasks queue resource path (`projects/<p>/locations/<r>/queues/<q>`) |
| `INFER_WORKERS` / `INFER_QUEUE_MAX_SIZE` | `4` / `128` | Local `memory` backend worker count and queue cap (`429` when full) |
| `GOOGLE_GENAI_USE_VERTEXAI` | `false` | `true` switches Gemini to Vertex AI and enables zero-download `Part.from_uri("gs://...")` |
| `GOOGLE_CLOUD_PROJECT` / `GOOGLE_CLOUD_LOCATION` | *(GCP project)* / `global` | Required when `GOOGLE_GENAI_USE_VERTEXAI=true` |
| `GEMINI_API_KEY` | *(required for AI Studio)* | API key when `GOOGLE_GENAI_USE_VERTEXAI=false` |
| `EVIDENCE_BUCKET` / `EVIDENCE_GCS_PREFIX` | *(unset locally)* / `evidence` | GCS bucket & prefix for durable confirmed frames/clips on Cloud Run |
| `INGEST_BUCKET` / `INGEST_GCS_PREFIX` | *(defaults to `EVIDENCE_BUCKET`)* / `ingest` | GCS bucket & prefix for direct appliance signed uploads |
| `SIGNED_URL_TTL_SEC` | `300` | Expiration (seconds) of minted V4 GCS signed `PUT` URLs |
| `GCS_SIGNING_SERVICE_ACCOUNT` | *(auto-detected on Cloud Run)* | Service account email used for keyless IAM `signBlob` V4 URL signing |
| `MOCK_INFERENCE` | `false` | `true` enables deterministic offline mock detection (no Gemini API calls; triggers on filename tokens like `firearm`, `fire`, `crowd`) |
| `MOCK_TRIGGER_DETECTOR` | *(unset)* | In `MOCK_INFERENCE=true` mode, force a specific detector key (or `any`) to trigger on every clip |
| `EVIDENCE_DIR` | `./data/evidence` | Local disk directory for uploaded clips and extracted JPEG frames |
| `SESSION_SERVICE_URI` | `sqlite+aiosqlite:///./data/adk_sessions.db` | ADK session store locally; overridden automatically by `CLOUDSQL_INSTANCE_CONNECTION_NAME` on Cloud Run |
| `WEBHOOK_MAX_RETRIES` | `3` | Retry attempts (exponential backoff) for confirmed webhook deliveries |
| `OTEL_TO_CLOUD` | `false` | `true` exports ADK workflow & Gemini OpenTelemetry spans to Google Cloud Trace |

### 5. Common Inference Recipes

```bash
# Local Docker Compose: collect all threats + rich frame+clip triage descriptions
DETECTION_EXECUTION_MODE=no_abort DESCRIPTION_MODE=frame_and_clip docker compose up --build

# Local Docker Compose: lowest latency / lowest cost (strict abort + no extra description call)
DETECTION_EXECUTION_MODE=abort_on_first DESCRIPTION_MODE=disabled docker compose up --build

# Cloud Run: enable Vertex AI Part.from_uri("gs://...") + no_abort live in ~5s (no rebuild!)
gcloud run services update video-surveillance-inference \
  --region=us-central1 --project=adk-agents-518720 \
  --update-env-vars="GOOGLE_GENAI_USE_VERTEXAI=true,DETECTION_EXECUTION_MODE=no_abort,DESCRIPTION_MODE=frame_only"

# Cloud Run: roll back to synchronous mode or AI Studio anytime in ~5s
gcloud run services update video-surveillance-inference \
  --region=us-central1 --project=adk-agents-518720 \
  --update-env-vars="GOOGLE_GENAI_USE_VERTEXAI=false,INFER_DEFAULT_MODE=sync"

# Verify live active inference settings on Cloud Run or locally
curl -s http://localhost:8000/api/v1/health | python3 -m json.tool
```

## Appliance Configuration Guide

The Go edge binary ([appliance/cmd/appliance](appliance/cmd/appliance/main.go)) accepts every setting via **environment variable** or matching **CLI flag** (flags override env vars).

### 1. Appliance Roles (`APPLIANCE_ROLE`)

| `APPLIANCE_ROLE` | Behavior |
|---|---|
| **`worker`** | Polls `/config`, pulls up to `MAX_CAMERAS` (40) RTSP streams via `ffmpeg -c:v copy`, drops stagnant clips, uploads active 5s MP4s, and sends camera health heartbeats. |
| **`manager`** | Sends manager heartbeats, watches `DISCOVERY_FILE` for newly added cameras, detects stale/offline workers (`>30s` without heartbeat), and auto-pairs unassigned/orphaned cameras onto least-loaded healthy workers. |
| **`hybrid`** *(default for standalone runs)* | Runs both `worker` and `manager` loops in a single pod. |

### 2. Complete Appliance Environment & CLI Flags Reference

| Env Variable | CLI Flag | Default | Purpose |
|---|---|---|---|
| `TENANT_ID` | `-tenant-id` | `tenant-acme` | Tenant that owns this appliance pod |
| `APPLIANCE_ID` | `-appliance-id` | `app-<role>-<host>` | Unique appliance ID registered with `configuration-backend` |
| `APPLIANCE_NAME` | `-appliance-name` | `Appliance <id>` | Human-readable name shown in the SOC UI |
| `APPLIANCE_ROLE` | `-role` | `hybrid` | `worker` \| `manager` \| `hybrid` |
| `MAX_CAMERAS` | `-max-cameras` | `40` | Maximum concurrent RTSP camera workers per pod |
| `CONFIG_BACKEND_URL` | `-config-backend-url` | `http://localhost:8001` | Control-plane base URL (`https://...run.app` for GCP) |
| `INFERENCE_BACKEND_URL` | `-inference-backend-url` | `http://localhost:8000` | Inference base URL (`https://...run.app` for GCP) |
| `API_KEY` | `-api-key` | `acme-dev-api-key` | Tenant-scoped (or internal) key sent in `X-API-Key` header |
| `UPLOAD_MODE` | `-upload-mode` | `http` (`gcs_signed_url` in `docker-compose.onprem.yml`) | `http` (multipart to `/api/v1/infer`) \| `gcs_signed_url` (signed PUT to GCS → `/api/v1/infer/uri`) |
| `INFER_ASYNC` | `-infer-async` | `true` | `true` requests fire-and-forget `202 Accepted` (with `429`/`5xx` retry); `false` waits synchronously (`200 OK`) |
| `POLL_INTERVAL` | `-poll-interval` | `5s` | How often workers poll `/config` (uses `ETag` / `304 Not Modified`) |
| `HEARTBEAT_INTERVAL` | `-heartbeat-interval` | `10s` | Periodic appliance + camera health heartbeat interval |
| `RECONCILE_INTERVAL` | `-reconcile-interval` | `10s` | Manager interval for failover detection, orphan pairing, and discovery scans |
| `SEGMENT_DURATION` | `-segment-duration` | `5s` | Length of each recorded MP4 clip sent for motion check & inference |
| `STALL_TIMEOUT` | `-stall-timeout` | `15s` | Time without a new MP4 segment before marking a camera `failing` & reconnecting |
| `UPLOAD_WORKERS` | `-upload-workers` | `8` | Concurrent clip uploader goroutines |
| `UPLOAD_QUEUE_SIZE` | `-upload-queue-size` | `64` | Bounded local clip queue (drop-oldest backpressure + temp file cleanup) |
| `STORAGE_DIR` | `-storage-dir` | `/tmp/video-detectors-appliance` | Local scratch directory for active 5s MP4 segments |
| `DISCOVERY_FILE` | `-discovery-file` | *(unset)* | Optional JSON manifest path watched by `manager`/`hybrid` for camera auto-discovery |
| `FFMPEG_PATH` | `-ffmpeg-path` | `ffmpeg` | Path to the `ffmpeg` binary |

### 3. Simulated Camera (`sim-camera`) Options

Used by both `docker-compose.yml` and `docker-compose.onprem.yml` to publish synthetic or real `.mp4` RTSP feeds into MediaMTX:

| Env / Flag | Default | Values / Purpose |
|---|---|---|
| `SIM_CAMERA_MODE` / `-mode` | `static` | `static` (flat gray — triggers stagnant drop), `moving` (`testsrc2` continuous motion), `alternating` (10s static / 10s moving), `file` (loops a real local `.mp4` via `-input`) |
| `-input` | *(empty)* | Path to local `.mp4` file (required when `-mode=file`) |
| `-rtsp-url` | `rtsp://localhost:8554/sim-cam` | MediaMTX publish URL |
| `-resolution` / `-fps` | `640x360` / `10` | Synthetic stream geometry and frame rate |
| `-write-discovery-file` | *(empty)* | Writes camera entry to JSON manifest so `appliance-manager` auto-discovers it |

### 4. Common Appliance Recipes

```bash
# On-prem Mac connected to GCP using direct GCS bucket upload + async 202 (recommended)
UPLOAD_MODE=gcs_signed_url INFER_ASYNC=true \
  docker compose -f docker-compose.onprem.yml --env-file .env.onprem up --build

# Roll back on-prem Mac to direct HTTP multipart + synchronous 200 OK
UPLOAD_MODE=http INFER_ASYNC=false \
  docker compose -f docker-compose.onprem.yml --env-file .env.onprem up --build

# Watch stagnant filtering vs active motion live with alternating camera
SIM_CAMERA_MODE=alternating \
  docker compose -f docker-compose.onprem.yml --env-file .env.onprem up --build
```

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
| **Cloud Storage (Evidence)** | `adk-agents-518720-video-evidence` (`ingest/...`, `evidence/*.jpg`, `*.mp4`) | [Cloud Storage](https://console.cloud.google.com/storage/browser/adk-agents-518720-video-evidence?project=adk-agents-518720) |
| **Cloud Tasks Queue** | `video-surveillance-infer-queue` (`us-central1`) | [Cloud Tasks](https://console.cloud.google.com/cloudtasks?project=adk-agents-518720) |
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

