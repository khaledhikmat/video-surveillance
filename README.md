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

Two independent levers control how clips travel from edge appliances into Gemini: **execution mode** (`sync` vs. `async` + queue backend) and **upload transport** (`http` vs. `gcs_signed_url`).

#### A. How Queue Management Works (3 Execution Paths)

Every clip entering `POST /api/v1/infer` or `POST /api/v1/infer/uri` takes one of three paths depending on `mode` (`INFER_DEFAULT_MODE` or per-request `mode=sync|async`) and `INFER_QUEUE_BACKEND`:

1. **Path 1 — `mode=sync` (No queue used at all)**:
   ```text
   Caller ──► POST /api/v1/infer (mode=sync) ──► runs ADK workflow inline ──► 200 OK (final result)
   ```
   Bypasses `InferenceJobQueue` completely. Default for the React UI **Test Clip Inference** modal.

2. **Path 2 — `mode=async` + `INFER_QUEUE_BACKEND=cloud_tasks` (GCP Production Default)**:
   ```text
   Instance A (Producer):
     Appliance ──► POST /api/v1/infer/uri (mode=async)
                       ├──► calls Cloud Tasks API (create_task) — zero local asyncio.Queue used
                       └──► returns 202 Accepted ({status: "accepted", job_id, status_url})

   Google Cloud Tasks (Managed Push Queue: video-surveillance-infer-queue):
     - Persists {job_id, workflow_input (with gs:// URI)} durably
     - Enforces rate (20/sec), concurrency (16), and retries (5x, 5s–60s backoff)
     - Pushes HTTP POST to https://<inference-url>/api/v1/infer/worker (X-API-Key)

   Instance A / B / C / D (Auto-Scaled Cloud Run Consumers):
     Cloud Tasks ──► POST /api/v1/infer/worker ──► runs ADK workflow ──► 200 OK (or 5xx -> retry)
   ```
   - **No background listener/poller daemon is created** (`lifespan` skips starting in-memory workers under `cloud_tasks`). Cloud Tasks pushes directly to Cloud Run, allowing true horizontal fan-out across instances and scale-to-zero when idle.
   - If an HTTP multipart clip arrives in `cloud_tasks` mode, `inference-backend` stages it to `INGEST_BUCKET` (`gs://...`) before enqueuing so any Cloud Run instance receiving the task can read it.

3. **Path 3 — `mode=async` + `INFER_QUEUE_BACKEND=memory` (Local Docker Compose & Offline Tests)**:
   ```text
   Same Python Process:
     Caller ──► POST /api/v1/infer (mode=async) ──► puts item on bounded asyncio.Queue (max 128; 429 if full) ──► 202 Accepted
     4 background _worker_loop tasks ──► pull from asyncio.Queue ──► run ADK workflow ──► update GET /api/v1/infer/jobs/{job_id}
   ```

#### B. `POST /api/v1/infer` vs. `POST /api/v1/infer/uri` & Vertex AI `Part.from_uri("gs://...")`

Both endpoints run the exact same ADK workflow and support both `sync` (`200 OK`) and `async` (`202 Accepted`)—the only difference is how the video clip is delivered:

| | `POST /api/v1/infer` (`UPLOAD_MODE=http`) | `POST /api/v1/infer/uri` (`UPLOAD_MODE=gcs_signed_url`) |
|---|---|---|
| **Request format** | `multipart/form-data` with the raw `.mp4` binary + form fields (`tenant_id`, `camera_id`, `appliance_id`, `mode`) | Lightweight JSON body (`{tenant_id, camera_id, appliance_id, gcs_uri: "gs://...", mode}`) — no video bytes sent through Cloud Run ingress |
| **Upload flow** | Streamed directly to `inference-backend` HTTP ingress (subject to Cloud Run's 32 MB limit) | 1. `POST /api/v1/uploads/sign` mints a short-lived keyless V4 GCS signed `PUT` URL<br>2. Appliance streams `HTTP PUT` directly to GCS<br>3. Appliance calls `POST /api/v1/infer/uri` |
| **How Gemini reads the clip** | Inline `Part.from_bytes` *(or auto-staged to `INGEST_BUCKET` under Vertex AI / Cloud Tasks)* | **Vertex AI (`GOOGLE_GENAI_USE_VERTEXAI=true`)**: native **`Part.from_uri("gs://...", mime_type="video/mp4")`** — zero clip bytes downloaded on `clear` clips (lazy download only if a threat triggers for `ffmpeg` frame capture)<br>**AI Studio (`GEMINI_API_KEY`)**: downloads once from `gs://...` automatically and uses `Part.from_bytes` |
| **Primary caller** | React UI **Test Clip Modal** & local Docker Compose appliances | On-prem Go appliances (`docker-compose.onprem.yml`) targeting Cloud Run |

#### C. Optional Event-Driven GCS Trigger (`POST /api/v1/infer/gcs-event`)

Not wired by default in GCP (appliances currently call `/api/v1/infer/uri` explicitly), but ready if you want GCS Eventarc or Pub/Sub bucket notifications to trigger inference automatically without Step 3 from the appliance. *(Use **either** `/api/v1/infer/uri` **or** a GCS Eventarc trigger on `ingest/`—not both simultaneously, or each clip would be analyzed twice.)*

- **Accepted request bodies**:
  - Direct GCS Eventarc (`google.cloud.storage.object.v1.finalized`) JSON:
    ```json
    {
      "bucket": "adk-agents-518720-video-evidence",
      "name": "ingest/tenant-acme/cam-lobby-1/seg_00042_a1b2c3d4e5f6.mp4",
      "timeCreated": "2026-12-31T20:10:00.000Z"
    }
    ```
  - Or a GCS → Pub/Sub push envelope (`{"message": {"data": "<base64-encoded JSON above>"}}`).
- **How it identifies tenant, camera, and prevents infinite loops**:
  It parses the structured object path minted by `/api/v1/uploads/sign`:
  ```text
  gs://<bucket>/<INGEST_GCS_PREFIX>/<tenant_id>/<camera_id>/<clip_filename>
                └──── "ingest" ────┘ └────────┘ └─────────┘ └─────────────┘
  ```
  - Any object **not** under `INGEST_GCS_PREFIX` (`ingest/`), such as `evidence/det-123.jpg` or `evidence/clip.mp4`, is immediately ignored with `200 OK` (`status: "skipped"`) so Eventarc/PubSub acknowledges it without looping.
  - Objects under `ingest/{tenant_id}/{camera_id}/{filename}` are dispatched asynchronously (`202 Accepted`), and `load_config_node` still verifies `camera_id` belongs to `tenant_id` in `configuration-backend` before running detectors.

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
| `OTEL_TO_CLOUD` | `false` locally / `true` on GCP | `true` exports ADK traces + custom latency histograms via OTLP to Google Cloud Monitoring & Cloud Trace |
| `OTEL_METRICS_FLUSH_MIN_INTERVAL_SEC` | `10.0` | Minimum cooldown (seconds) between request-end `force_flush()` calls so Cloud Run `--cpu-throttling` doesn't drop sparse clip metrics |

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
| `REPORT_UPLOAD_METRICS` | `-report-upload-metrics` | `true` | Reports monotonic client-side upload durations to `inference-backend` (`/api/v1/metrics/upload` + inline on `/api/v1/infer/uri`) using `X-API-Key` — no GCP credentials needed on the edge |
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

### Viewing and Setting Env Vars

```bash
# 1. View Current Env Vars & Secrets on Cloud Run
gcloud run services describe video-surveillance-inference \
  --region=us-central1 \
  --project=adk-agents-518720 \
  --format='yaml(spec.template.spec.containers[0].env)'

# 2. Update Env Vars Live (~5 seconds, no rebuild needed)
gcloud run services update video-surveillance-inference \
  --region=us-central1 \
  --project=adk-agents-518720 \
  --update-env-vars="DETECTION_EXECUTION_MODE=no_abort,DESCRIPTION_MODE=frame_only"

# 3. Remove an Env Var (revert to default)
gcloud run services update video-surveillance-inference \
  --region=us-central1 \
  --project=adk-agents-518720 \
  --remove-env-vars="DESCRIPTION_MODEL"

## Just avoid --set-env-vars when making quick tweaks—--set-env-vars wipes all unspecified env vars, whereas --update-env-vars only updates the keys you list!
```

### Submitting CURL commands

```bash
export INF_URL="$(gcloud run services describe video-surveillance-inference --region=us-central1 --project=adk-agents-518720 --format='value(status.url)')"
export CFG_URL="$(gcloud run services describe video-surveillance-config --region=us-central1 --project=adk-agents-518720 --format='value(status.url)')"
export TENANT_ID="tenant-acme"
export API_KEY="acme-dev-api-key"
export CLIP="/path/to/your-5sec-clip.mp4"

# Grab an existing camera ID in tenant-acme (list them first)
curl -s "$CFG_URL/api/v1/tenants/$TENANT_ID/cameras" \
  -H "X-API-Key: $API_KEY" | python3 -m json.tool

# Pick one ID from above (or create a test camera below):
export CAMERA_ID="<paste-camera-id>"

#If you don't have a camera yet, create one with all 3 detectors attached:
export CAMERA_ID="$(curl -s -X POST "$CFG_URL/api/v1/tenants/$TENANT_ID/cameras" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"Curl Test Cam","location":"Lab","rtsp_url":"rtsp://test/curl","detector_keys":["firearm","fire","crowd"]}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["id"])')"
echo "CAMERA_ID=$CAMERA_ID"

# 1. Check Live Inference Configuration (GET /api/v1/health)
curl -s "$INF_URL/api/v1/health" | python3 -m json.tool

# 2. HTTP-to-API — Synchronous (200 OK, immediate result)
curl -i -X POST "$INF_URL/api/v1/infer?mode=sync" \
  -H "X-API-Key: $API_KEY" \
  -F "tenant_id=$TENANT_ID" \
  -F "camera_id=$CAMERA_ID" \
  -F "appliance_id=manual-upload" \
  -F "file=@$CLIP;type=video/mp4"

#3. HTTP-to-API — Fire-and-Forget Async (202 Accepted → Cloud Tasks)
curl -i -X POST "$INF_URL/api/v1/infer?mode=async" \
  -H "X-API-Key: $API_KEY" \
  -F "tenant_id=$TENANT_ID" \
  -F "camera_id=$CAMERA_ID" \
  -F "appliance_id=manual-upload" \
  -F "file=@$CLIP;type=video/mp4"

#(Should return HTTP/2 202 immediately with job_id, then Cloud Tasks dispatches to /api/v1/infer/worker in the background.)

#4. Cloud Bucket Signed Upload Flow (UPLOAD_MODE=gcs_signed_url)
# Step 4a: Mint a short-lived V4 GCS signed PUT URL
SIGN_JSON="$(curl -s -X POST "$INF_URL/api/v1/uploads/sign" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"tenant_id\":\"$TENANT_ID\",\"camera_id\":\"$CAMERA_ID\",\"appliance_id\":\"manual-upload\",\"filename\":\"$(basename "$CLIP")\",\"content_type\":\"video/mp4\"}")"

echo "$SIGN_JSON" | python3 -m json.tool

export UPLOAD_URL="$(echo "$SIGN_JSON" | python3 -c 'import sys,json; print(json.load(sys.stdin)["upload_url"])')"
export GCS_URI="$(echo "$SIGN_JSON" | python3 -c 'import sys,json; print(json.load(sys.stdin)["gcs_uri"])')"

# Step 4b: Stream the MP4 directly to GCS (note: NO X-API-Key header; Content-Type must match video/mp4)
curl -i -X PUT "$UPLOAD_URL" \
  -H "Content-Type: video/mp4" \
  --data-binary "@$CLIP"

# Step 4c: Trigger inference on the gs:// URI (change "async" to "sync" for immediate 200 OK)
curl -i -X POST "$INF_URL/api/v1/infer/uri" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"tenant_id\":\"$TENANT_ID\",\"camera_id\":\"$CAMERA_ID\",\"appliance_id\":\"manual-upload\",\"gcs_uri\":\"$GCS_URI\",\"mode\":\"async\"}"

# 5. Watch Results Land in Cloud SQL & Cloud Run Logs
# Check pending detections created by async Cloud Tasks jobs
curl -s "$CFG_URL/api/v1/tenants/$TENANT_ID/detections?status=pending_review" \
  -H "X-API-Key: $API_KEY" | python3 -m json.tool

# Tail inference logs live (shows /uploads/sign, Cloud Tasks dispatch, /infer/worker, Vertex Part.from_uri vs inline)
gcloud beta run services logs tail video-surveillance-inference \
  --region=us-central1 --project=adk-agents-518720

#(Note: Because video-surveillance-inference and video-surveillance-config authenticate via X-API-Key rather than IAP, these curl commands hit them directly without needing a browser Google Sign-In cookie.)
```

### Submitting Test Clips Directly via CLI ([scripts/test_gcp_infer.sh](scripts/test_gcp_infer.sh))

Test GCP Cloud Run (or local Docker Compose) directly from your terminal without running the Go appliance. Auto-resolves Cloud Run URLs via `gcloud` and auto-picks an existing camera (or creates `Curl Test Cam` if none exists):

```bash
# Check live inference settings (/api/v1/health)
bash scripts/test_gcp_infer.sh --health

# Default: direct GCS signed URL upload + async 202 (Cloud Tasks)
bash scripts/test_gcp_infer.sh /path/to/clip.mp4

# Direct GCS signed URL upload + sync 200 (waits for immediate result)
bash scripts/test_gcp_infer.sh /path/to/clip.mp4 --upload gcs --mode sync

# HTTP multipart upload + sync 200 or async 202
bash scripts/test_gcp_infer.sh /path/to/clip.mp4 --upload http --mode sync
bash scripts/test_gcp_infer.sh /path/to/clip.mp4 --upload http --mode async

# Target local Docker Compose instead of GCP
INF_URL=http://localhost:8000 CFG_URL=http://localhost:8011 \
  bash scripts/test_gcp_infer.sh /path/to/clip.mp4 --upload http --mode sync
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
- **Cloud Trace (ADK & Gemini OpenTelemetry Spans)**: [Trace Explorer](https://console.cloud.google.com/traces/explorer?project=adk-agents-518720). Enabled by default on GCP (`OTEL_TO_CLOUD=true` in [deploy/gcp/env.sh](deploy/gcp/env.sh)).
- **Cloud Monitoring (Custom OTEL Latency Histograms)**: [Metrics Explorer](https://console.cloud.google.com/monitoring/metrics-explorer?project=adk-agents-518720) & [Dashboards](https://console.cloud.google.com/monitoring/dashboards?project=adk-agents-518720).

#### OpenTelemetry Custom Latency Metrics & Dashboard

`inference-backend` emits low-cardinality OpenTelemetry histograms (`unit="s"` / `unit="By"`, **no `tenant_id` / `camera_id` / `job_id` labels**) over OTLP to `telemetry.googleapis.com/v1/metrics`. On-prem Go appliances (and `scripts/test_gcp_infer.sh`) measure upload durations with monotonic clocks and report them via `X-API-Key` (`upload_metrics` inline on `/api/v1/infer/uri` plus `POST /api/v1/metrics/upload`) — **zero GCP credentials on the edge**.

| OTel Instrument | Cloud Monitoring Metric (`Prometheus Target`) | Labels | What it measures |
|---|---|---|---|
| `video_surveillance.appliance.upload.duration` | `prometheus.googleapis.com/video_surveillance.appliance.upload.duration/histogram` | `upload_mode`, `phase` (`sign`/`transfer`/`trigger`/`total`), `infer_mode`, `status` | Client-measured edge appliance → inference / GCS upload latency |
| `video_surveillance.appliance.upload.bytes` | `prometheus.googleapis.com/video_surveillance.appliance.upload.bytes/histogram` | `upload_mode` | Uploaded 5s MP4 clip size in bytes |
| `video_surveillance.ingest.duration` | `prometheus.googleapis.com/video_surveillance.ingest.duration/histogram` | `endpoint`, `stage` (`receive`/`gcs_stage`/`enqueue`/`total`), `infer_mode`, `status` | Server-side clip ingest, GCS staging & queue enqueue latency |
| `video_surveillance.queue.wait.duration` | `prometheus.googleapis.com/video_surveillance.queue.wait.duration/histogram` | `queue_backend` (`cloud_tasks`/`memory`) | Async queue delay (`worker_started_at - enqueued_at`) |
| `video_surveillance.pipeline.node.duration` | `prometheus.googleapis.com/video_surveillance.pipeline.node.duration/histogram` | `node`, `route`, `status` | Latency of every ADK workflow node (`load_config_node`, `parallel_detect_node`, `extract_frame_node`, `describe_detection_node`, `register_review_node`, `human_review_node`, `dispatch_webhooks_node`, `record_dismissal_node`, `finish_clear_node`) |
| `video_surveillance.detector.duration` | `prometheus.googleapis.com/video_surveillance.detector.duration/histogram` | `detector_key`, `model`, `input_mode` (`inline`/`gcs_uri`/`mock`), `outcome` | Individual Gemini detector latency inside `parallel_detect_node` |
| `video_surveillance.pipeline.e2e.duration` | `prometheus.googleapis.com/video_surveillance.pipeline.e2e.duration/histogram` | `outcome`, `execution_mode` | Full end-to-end ADK workflow execution latency |

**One-time GCP setup & pre-built dashboard:**
```bash
# 1. Enable monitoring/telemetry/cloudtrace APIs and grant roles/monitoring.metricWriter to vs-inference-sa
bash deploy/gcp/01-bootstrap-gcp.sh

# 2. Create/update the 6-chart Cloud Monitoring latency dashboard
bash deploy/gcp/07-create-dashboard.sh
```

### Microservice URLs

```bash
gcloud run services list --region=us-central1 --project=adk-agents-518720
```

To determine the service URLs and other info about each service:

```bash
gcloud run services describe video-surveillance-ui --region=us-central1 --project=adk-agents-518720 --format='value(metadata.annotations."run.googleapis.com/urls")'
gcloud run services describe video-surveillance-config --region=us-central1 --project=adk-agents-518720 --format='value(metadata.annotations."run.googleapis.com/urls")'
gcloud run services describe video-surveillance-inference --region=us-central1 --project=adk-agents-518720 --format='value(metadata.annotations."run.googleapis.com/urls")'
gcloud run services describe video-surveillance-mock-webhook --region=us-central1 --project=adk-agents-518720 --format='value(metadata.annotations."run.googleapis.com/urls")'
```

The `describe` returns two URLs: one for the older format and one for the newer format. Cloud Run's newer deterministic URL (<service>-<project-number>.<region>.run.app), which Google introduced later so you can predict a service's URL before deploying it.

### Cloud Databases Access

You have two PostgreSQL databases on your Cloud SQL instance video-surveillance-pg (adk-agents-518720:us-central1:video-surveillance-pg):

video_config — tenants, cameras, appliances, detectors, detection_events, webhooks, and notifications
adk_sessions — ADK workflow session state & HITL review interrupts

First, grab the video_app password from Secret Manager (needed by all 3 options below):

```bash
gcloud secrets versions access latest \
  --secret=vs-db-password \
  --project=adk-agents-518720
```


Go to GCP Cloud Console => Cloud SQL => Instances => Cloud SQL Studio and sign in: 

Database: video_config (or adk_sessions)
User: video_app
Password: (from the command above)

You get a built-in SQL editor, table browser, and JSON viewer right in the GCP Console.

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

