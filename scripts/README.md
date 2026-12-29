# Scripts

Utility scripts for end-to-end verification and generating realistic test footage for the Video Detectors platform.

## 1. Realistic Surveillance Sample Video Generator (`generate_sample_videos.py`)

Uses an autonomous **Google Antigravity SDK** agent (`google-antigravity`) equipped with custom tools to plan, generate, normalize, verify, and catalog 10–15 close-to-real **5-second MP4** CCTV clips across the platform's three built-in detectors:

- **`firearm`** — non-violent surveillance footage of handguns, rifles, or shotguns clearly visible in frame
- **`fire`** — active open flames, electrical sparks, and rising smoke plumes
- **`crowd`** — dense gatherings, surging crowds, and entrance/corridor bottlenecks

### How It Works

1. **Antigravity SDK Agent (`google.antigravity.Agent`)** plans diverse real-world camera angles, environments, and lighting conditions while staying aligned with the detector prompts in `configuration-backend/app/seed.py`.
2. **Video Synthesis Tool (`generate_surveillance_clip`)** invokes **Gemini Omni 1.2 Flash** (`gemini-omni-1.2-flash`) via the Google Gen AI Interactions API (`background=True`, `duration="5s"`, `aspect_ratio="16:9"`, `resolution="720p"`).
3. **Autonomous Recovery (`@hooks.on_tool_error` + `@hooks.stop`)** intercepts safety-filter blocks or transient failures so the agent rephrases the prompt and retries until the full requested batch and `manifest.json` are complete.
4. **FFmpeg Normalization & Motion Check** standardizes clips to H.264 (`yuv420p`, `+faststart`, exact 5s) and computes a frame-difference motion score so clips pass the Go appliance's stagnant-camera filter.
5. **Dual-Mode Filenames** (`firearm_01_<scene>.mp4`, `fire_01_<scene>.mp4`, `crowd_01_<scene>.mp4`) work seamlessly with both live Gemini inference (`MOCK_INFERENCE=false`) and offline mock inference (`MOCK_INFERENCE=true`).

### Prerequisites & Setup

1. **FFmpeg** (`ffmpeg` and `ffprobe` on `PATH`):
   ```bash
   brew install ffmpeg   # macOS
   ```
2. **Gemini API Key**:
   - Create an API key at [Google AI Studio](https://aistudio.google.com/app/api-keys).
   - Export it in your shell:
     ```bash
     export GEMINI_API_KEY="your-gemini-api-key"
     ```
   - *(Optional Vertex AI)*: Use `--vertex --project <gcp-project> --location us-central1` after running `gcloud auth application-default login`, or `--vertex --api-key <express-key>` for Express Mode.

### Usage

#### Run with `uv` (recommended — PEP 723 inline dependencies)

```bash
# Default: 12 clips (4 firearm, 4 fire, 4 crowd) saved to ./sample-videos/
uv run scripts/generate_sample_videos.py

# Generate 15 clips (5 per category) with subtle CCTV "REC CAM-XX" overlay
uv run scripts/generate_sample_videos.py --count 15 --cctv-overlay

# Custom category split (e.g., 4 firearm, 3 fire, 3 crowd = 10 clips)
uv run scripts/generate_sample_videos.py --firearm 4 --fire 3 --crowd 3 --output-dir sample-videos

# Dry-run the Antigravity agent loop using local FFmpeg placeholder clips (no video API cost)
uv run scripts/generate_sample_videos.py --dry-run --count 12
```

#### Run with `pip` + `python3`

```bash
python3 -m venv .venv-samples
.venv-samples/bin/pip install google-antigravity "google-genai>=3.8.0" pydantic
.venv-samples/bin/python scripts/generate_sample_videos.py --count 12
```

### Feeding Generated Clips into Video Detectors

- **SOC Admin UI**: Upload any clip from `sample-videos/` via the Test Clip Uploader (`http://localhost:5173`).
- **Direct Inference API**:
  ```bash
  curl -X POST http://localhost:8000/api/v1/infer \
    -H "X-API-Key: acme-dev-api-key" \
    -F "tenant_id=tenant-acme" \
    -F "camera_id=<camera-id>" \
    -F "appliance_id=manual-upload" \
    -F "file=@sample-videos/fire_01_warehouse_dock.mp4"
  ```
- **Go Appliance `file://` Camera**: Point a camera's `rtsp_url` to `file:///absolute/path/to/sample-videos/crowd_01_lobby_surge.mp4`.

## 2. End-to-End Smoke Test (`e2e_smoke.py`)

```bash
python3 scripts/e2e_smoke.py
```
