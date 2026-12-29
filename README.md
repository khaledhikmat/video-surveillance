# Video Detectors

Multi-tenant IP camera (RTSP) video surveillance and threat-detection platform built with Golang, Python FastAPI + SQLite, Google ADK Workflows + Gemini (`gemini-helium`), and React.

## Architecture

| Subsystem | Directory | Tech Stack | Default Port | Responsibility |
|---|---|---|---|---|
| **Config Backend** | [configuration-backend](configuration-backend/) | Python FastAPI, SQLAlchemy 2, SQLite (WAL) | `8001` | Multi-tenant control plane: tenants, appliances, cameras, extensible detectors, timed camera pause, failover/auto-pairing, UI+email notifications, SSE feed, audit trail |
| **Inference Backend** | [inference-backend](inference-backend/) | Python Google ADK 2.17+ `Workflow`, Gemini (`gemini-helium`) | `8000` | Parallel clip detection with strict first-hit early abort, `ffmpeg` frame capture, durable SQLite Human-in-the-Loop (`RequestInput`), HMAC-SHA256 webhook dispatch, A2A + ADK Web UI |
| **Edge Appliance** | [appliance](appliance/) | Go (pure stdlib) + `ffmpeg` | N/A | On-prem pod (`worker` / `manager` / `hybrid`) handling 40+ RTSP cameras: 5s MP4 recording, stagnant-camera motion filter + keepalive sampling, failure watchdog, orphan auto-pairing, plus `sim-camera` simulator |
| **SOC Admin UI** | [frontend](frontend/) | React 19, TypeScript, Vite, Tailwind CSS | `5173` | Central admin console: tenant switcher, live review queue (evidence frame + bbox + 5s clip player), test-clip uploader, camera/detector/pause controls, fleet reconciliation, webhooks, live SSE notifications |
| **Mock Webhook** | [mock-webhook](mock-webhook/) | Python stdlib HTTP | `8090` | Local downstream webhook receiver verifying HMAC signatures and logging deliveries (`GET /deliveries`) |

## Quick Start (Docker Compose)

1. Export your Gemini API key (or set `MOCK_INFERENCE=true` for offline smoke testing):
   ```bash
   export GEMINI_API_KEY="your-gemini-api-key"
   ```
2. Launch the full stack (including MediaMTX RTSP broker, simulated moving camera, manager + worker appliances, and mock webhook receiver):
   ```bash
   docker compose up --build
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
