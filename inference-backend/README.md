# Inference Backend (`inference-backend`)

Cloud-ready video threat-detection inference service built on **Google ADK 2.17+ Resumable `Workflow`** and **Gemini multimodal video understanding**, modeled after `my-first-agent`.

## Key Features

- **Configurable Parallel Detection & No-Abort Mode (`DETECTION_EXECUTION_MODE`)**: Evaluates all detectors attached to a camera concurrently against 5-second MP4 clips:
  - `respect_detector` (default): honors each detector's `abort_on_detect` toggle configured in the Detectors UI.
  - `no_abort`: runs all attached detectors to completion, picks the highest-confidence threat as primary, and records all co-detected threats (`matched_detections`) for unified human review and multi-detector webhook matching.
  - `abort_on_first`: strictly cancels all remaining in-flight detector tasks on the first confirmed positive hit.
- **Evidence Frame Extraction**: Uses `ffmpeg` to extract a JPEG frame at the detected `timestamp_sec` and serves evidence frames/clips at `GET /api/v1/evidence/{filename}`.
- **Configurable Post-Extraction Scene Description (`describe_detection_node`)**: Runs after frame extraction and before human review to generate a detailed SOC triage description. Controlled via `DESCRIPTION_MODE` (`frame_only` | `frame_and_clip` | `disabled`) and optional `DESCRIPTION_MODEL` (defaults to `DETECTOR_MODEL`), failing open to the detector's original summary on error.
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
