# Inference Backend (`inference-backend`)

Cloud-ready video threat-detection inference service built on **Google ADK 2.17+ Resumable `Workflow`** and **Gemini multimodal video understanding**, modeled after `my-first-agent`.

## Key Features

- **Parallel Multimodal Detection with Strict First-Hit Early Abort**: Evaluates all detectors attached to a camera concurrently against 5-second MP4 clips; the instant any detector confirms a threat (`detected=True` and `confidence >= threshold`), all remaining in-flight detector tasks are cancelled immediately.
- **Evidence Frame Extraction**: Uses `ffmpeg` to extract a JPEG frame at the detected `timestamp_sec` and serves evidence frames/clips at `GET /api/v1/evidence/{filename}`.
- **Durable Resumable Human-in-the-Loop (`RequestInput`)**: Pauses the ADK `Workflow` in SQLite (`SqliteSessionService`) awaiting human confirmation, surviving server restarts.
- **HMAC-Signed Webhook Dispatch**: Upon confirmation (`POST /api/v1/reviews/{detection_id}/decision`), resumes the paused ADK workflow, dispatches `X-VideoDetector-Signature: sha256=<hex>` signed JSON alerts with retries, and logs deliveries to `configuration-backend`.

## Quick Start

```bash
cp .env.example .env
# Set GEMINI_API_KEY (or MOCK_INFERENCE=true for offline dev)
uvicorn app.fast_api_app:app --host 0.0.0.0 --port 8000
```

## Running Tests

```bash
pytest -v
```
