# Inference Backend — Architecture Notes & Future Scaling Design

> **Status:** Reference & Future-Stage Design Notes (captured from architecture discussion on 2026-12-30).
> The current MVP implementation remains unchanged for now; this document captures key design trade-offs, capacity math, and deferred enhancements to revisit in later phases.

---

## 1. Parallel Detection: `@node(parallel_worker=True)` vs. Custom Node & No-Abort Mode

### Why `ParallelEarlyAbortDetectorNode` is used instead of `@node(parallel_worker=True)`
- ADK's `@node(parallel_worker=True)` is a **fan-out / wait-for-all gather** primitive: it launches one worker per item in an incoming list and waits until **all** workers finish before returning an ordered list. It cannot cancel sibling workers mid-flight when a threat is detected.
- `ParallelEarlyAbortDetectorNode` (`inference-backend/app/detectors.py`) subclasses ADK's `Node` directly and uses `asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)` to cancel remaining in-flight detector tasks the instant any detector confirms a threat (`detected=True` and `confidence >= spec.threshold`).
- Secondary advantages of the custom node:
  - **Single disk read:** Reads `mp4_bytes` once and shares the buffer in memory across all concurrent tasks (ADK `Event.output` must be JSON-serializable, so raw `bytes` cannot be passed directly in a fan-out list).
  - **Per-detector fault isolation:** Exceptions in one detector are caught and converted into a `detected=False` `DetectorResult` without failing the whole clip (`DET-2`).

### Supporting a No-Abort Mode (or Per-Detector `abort_on_detect`)
- **Current state:** `abort_on_detect: bool = True` already exists in the `configuration-backend` DB model (`DetectorDefinition`), API schemas, and `inference-backend`'s `DetectorSpec` — **but `ParallelEarlyAbortDetectorNode` currently ignores it** and always aborts on the first hit.
- **Why support it later:**
  - **Compound / multi-threat incidents:** If `crowd` responds faster than `firearm` on the same 5s clip, strict first-hit aborts `firearm` and the SOC misses the higher-severity threat.
  - **Tiered priority:** Honoring `spec.abort_on_detect` allows critical detectors (`firearm`, `fire`) to abort immediately while lower-severity detectors (`crowd`) let higher-severity detectors finish.
  - **Cost note:** Early abort only saves Gemini calls on the rare (<1%) clips that trigger a threat; on threat-free clips, all detectors already run to completion.

### Code Impact Options
| Option | Cardinality | Code Impact | Notes |
|---|---|---|---|
| **Option A (Recommended): Primary winner + secondary hits** | 1 clip → 0..1 review item | **Low.** Check `spec.abort_on_detect` in `ParallelEarlyAbortDetectorNode` before cancelling `pending`; pick `winning_detection` by severity rank (`firearm > fire > crowd`) then confidence; retain all hits in `all_results` (already present) and optionally display secondary badges on the review card. | Keeps one node for both modes; zero change to HITL pause/resume cardinality. |
| **Option B: Independent review item per hit** | 1 clip → 0..N review items | **High.** Changes `winning_detection` to a list; requires multi-frame extraction, N DB registrations, N `RequestInput` resumes (or N ADK sessions), updated `InferResponse`, and multi-item webhook dispatch. | Harder UX for SOC analysts reviewing the same 5s clip. |

---

## 2. Post-Extraction Detection Description Step (`describe_detection_node`)

### Motivation
- `DetectorResult.summary` currently provides a terse 1–2 sentence justification from the fast detector prompt (displayed as "AI Reasoning Summary" in `ReviewsPage.tsx`).
- Adding a dedicated **`describe_detection_node`** after `extract_frame_node` and before `human_review_node` runs **only on positive hits (<1% of clips)** — zero cost/latency impact on clear clips — allowing a richer prompt (and optionally a stronger model via `DESCRIPTION_MODEL`) to produce an operator-ready triage brief:
  - Subject appearance, count, posture/actions, and object/hazard details.
  - Spatial reference to the extracted frame plus trajectory/intent across the 5-second clip.
  - Potential false-positive caveats (e.g., cordless drill near a ladder vs. aimed handgun).

### Required Workflow Ordering Adjustment
Currently `extract_frame_node` (`inference-backend/app/agent.py`) both extracts the JPEG frame via `ffmpeg` **and** calls `register_pending_detection()` (`POST /api/v1/detections`, which immediately fires the UI SSE notification).

When adding `describe_detection_node`, split registration so the reviewer only sees the item once both frame and description are ready:

```text
parallel_detect_node
  --("detected")--> extract_frame_node        (ffmpeg JPEG capture only)
                 --> describe_detection_node  (Gemini multimodal triage description)
                 --> register_review_node     (POST /api/v1/detections -> pending_review + SSE)
                 --> human_review_node        (ADK RequestInput pause)
```

### Design Checklist for Implementation
- **Media inputs:** Pass **both the extracted JPEG frame and the 5-second MP4 clip** (frame anchors what the reviewer sees; clip provides motion/intent context).
- **Camera context:** Include `camera_location` in `CameraInferenceConfigResponse` so descriptions can reference physical location (e.g. "Main Entrance Lobby").
- **Schema:** Either add a dedicated `description` (and optional structured fields like `false_positive_notes`) to `EvidenceCaptureOutput`, `DetectionEvent`, `InferResponse`, webhook payload, and `ReviewsPage.tsx`, or enrich `summary` in place.
- **Fail-open resilience (critical):** If the description model call fails or times out, catch the error and fall back to the detector's original `summary` so a description error never blocks a real alert from reaching human review.
- **ADK node style:** Implement as an async `@node(name="describe_detection_node")` function node (matching `detectors.py`) for straightforward binary `types.Part.from_bytes` handling, `MOCK_INFERENCE` support, and fail-open fallback.

---

## 3. Capacity Planning (40-Camera Target)

### Clip Arrival Rate
- **Peak / worst case (40 cameras constantly active, 0% stagnant drops):**
  - `40 cameras / 5s = 8 clips/sec` (`480 clips/min`, `28,800 clips/hr`).
- **Typical case (with appliance motion filter in `appliance/internal/motion/detector.go`):**
  - Idle cameras send 1 keepalive clip every `keepalive_interval_sec = 60s` (~0.017 clips/sec).
  - At 25–50% active cameras, real steady load is ~**2.5–4.3 clips/sec**. Design ceiling: **8 clips/sec**.

### MP4 File Size, RTSP Sub-Streams & Upload Latency
The appliance uses `ffmpeg -c:v copy -an` (`appliance/internal/camera/worker.go`) — zero re-encoding, audio stripped. Clip size is strictly `camera_bitrate × 5s / 8`:

| Camera Stream Profile | Bitrate | 5s MP4 Size | Single-Clip Upload @ 100 Mbps | Single-Clip Upload @ 500 Mbps | Aggregate Uplink @ 8 clips/s |
|---|---:|---:|---:|---:|---:|
| **720p sub-stream** (recommended) | 1.2–2.0 Mbps | 0.75–1.25 MB | ~100–160 ms | ~50–80 ms | 48–80 Mbps |
| **1080p standard CCTV** | 2.5–4.0 Mbps | 1.5–2.5 MB | ~180–280 ms | ~70–110 ms | 96–160 Mbps |
| **4K / high-bitrate main-stream** | 6.0–8.0 Mbps | 3.75–5.0 MB | ~350–500 ms | ~100–150 ms | 240–320 Mbps |

- **Why RTSP sub-stream (`720p / ~1.5 Mbps`) is preferred:**
  - Most IP cameras expose both a high-bitrate **main-stream** (for local NVR/forensic storage) and a lower-bitrate **sub-stream** (for live walls/analytics) simultaneously via different RTSP URLs.
  - Gemini samples video (~1 FPS default) and internally downscales frames before vision encoding, so 4K pixels are largely discarded while costing ~4× more uplink bandwidth, upload latency, RAM, and egress.
  - **Exception:** Very wide-angle outdoor cameras (e.g., large parking lots) where a distant handgun may only span ~15–20 px at 720p — use 1080p (~2–3 Mbps) for those specific cameras.
  - Requires no code changes: simply configure each camera with its sub-stream RTSP URL.

### Model Inference Latency & Quota Math
- **Per single Gemini detector call** (5s clip ≈ 1,300–1,500 video tokens + ~200 prompt tokens + ~100 output tokens):
  - Flash / Flash-Lite class: **~1.5–3.5 s** (p50 ~2 s, p95 ~4–5 s).
  - Pro / thinking-enabled class: **~4–8+ s**.
- **Per clip (3 detectors in parallel):** `max(3 calls)` ≈ **2.5–4.5 s** on clear clips.
- **In-flight concurrency at 8 clips/sec (assuming ~3 s end-to-end latency):**
  - ~**24 concurrent HTTP requests** (up to ~40 at 5 s p95).
  - With 3 separate detectors/clip: **72 concurrent Gemini calls** → **1,440 RPM**, **~2.2M input tokens/min**, and **~200–300 Mbps egress** from `inference-backend` to Gemini (same MP4 bytes sent 3×).
  - *Optimization lever:* Consolidating multiple detectors into **1 multi-detector prompt per clip** cuts Gemini RPM, video token cost, and egress by **3×** (480 RPM instead of 1,440 RPM).

### Current Implementation Bottlenecks (Before Horizontal Scaling)
1. **Appliance upload worker starvation (hits first):** `POST /api/v1/infer` is synchronous and default `UPLOAD_WORKERS = 8` (`appliance/internal/config/config.go`). At 3 s/clip, 8 workers cap out at **~2.7 clips/sec** before the 64-item queue starts dropping clips.
2. **Local SQLite & local `EVIDENCE_DIR`:**
   - Blocks running >1 `inference-backend` replica (review resume or evidence fetch may hit a different pod).
   - SQLite serializes writes across sessions; clear clips are never deleted (~35–45 GB/hr disk growth at 8 clips/sec).
3. **Blocking I/O & unpooled config lookups:** Synchronous `write_bytes`/`read_bytes` on the asyncio loop; fresh `httpx.AsyncClient` per request to `configuration-backend` with no camera-config TTL cache.
4. **Gemini API RPM/TPM quota:** Adding pods will not overcome API rate limits without sufficient quota or prompt consolidation.

### Target Instance Sizing (40 Constantly Active Cameras)
- Once migrated to shared state (**Postgres / Vertex AI Session Service** + **GCS/S3** + async/pooled I/O + clear-clip cleanup):
  - **Raw compute:** **1 instance** (2 vCPU, 2 GB RAM, 2–4 uvicorn workers) can handle 8 clips/sec of async I/O.
  - **Production HA:** **2–3 replicas** (1–2 vCPU, 2 GB RAM each) behind a load balancer, with `configuration-backend` also backed by Postgres and short-TTL (5–15 s) camera-config caching.

---

## 4. Async `/api/v1/infer` & Cloud Bucket Upload Architecture

### Making `/api/v1/infer` Fire-and-Forget
- **Ingest path (~100–250 ms):** Validate auth, persist clip, publish tiny job message (`{job_id, tenant_id, camera_id, appliance_id, clip_uri, captured_at}`) to a queue, return **`202 Accepted`**.
- **Appliance impact:** Virtually zero — `manager.go` already only logs `InferResponse`. Returning `202` in ~150 ms raises the same 8 `UPLOAD_WORKERS` from ~2.7 clips/sec to **~40–50+ clips/sec**.
- **UI `TestClipModal`:** Preserve sync behavior via `?wait=true` (or a dedicated sync test route / job polling).
- **Worker requirements:**
  - **Queue:** Cloud Pub/Sub (or Cloud Tasks / Redis Streams / SQS) in production; in-process `asyncio.Queue` behind a `JobQueue` interface for local Docker Compose.
  - **Concurrency / rate limiting:** Bound worker concurrency to match Gemini RPM quotas; rely on queue retries + DLQ for `429`/`503`.
  - **Staleness TTL:** Drop/log queued clips older than e.g. 60–120 s during outages so real-time alerts aren't starved by stale backlog.
  - **Clear-clip expiry:** Delete clear clips (or rely on GCS bucket lifecycle rules on an `incoming/` prefix; copy only detected clips to `evidence/`).

### Upload Pattern Comparison: HTTP-to-API vs. Direct-to-GCS

| Pattern | Flow | Pros | Cons |
|---|---|---|---|
| **Option A: HTTP upload → API writes to GCS → Queue → `202`** | `Appliance -> Inference API -> GCS + Pub/Sub -> Worker` | Simplest appliance (only `X-API-Key` + 1 domain); easy corporate firewalling; strict server-side validation before storage; minimal code diff from today. | Double network hop (all video bytes transit load balancer & FastAPI RAM); slow uplinks hold API connections; expensive bandwidth proxy at hundreds of cameras. |
| **Option B: Signed URL direct-to-GCS → Pub/Sub → Worker** | `Appliance -> Signed PUT URL -> GCS -> OBJECT_FINALIZE -> Pub/Sub -> Worker` | Zero video bytes hit API servers; native GCS-to-Pub/Sub trigger; bucket lifecycle auto-cleans `incoming/`; scales to thousands of cameras cleanly. *(Never give appliances raw bucket credentials — always use path-scoped short-lived signed URLs.)* | More cloud wiring (signed URL endpoint, bucket notifications, local MinIO/FS dev adapter); requires outbound HTTPS to `storage.googleapis.com`. |

### Vertex AI + GCS Multiplier
- Today `analyze_clip_with_gemini` uploads the MP4 bytes via `types.Part.from_bytes` **once per detector** (3× egress).
- With **Vertex AI (`GOOGLE_GENAI_USE_VERTEXAI=true`)**, Gemini accepts **`types.Part.from_uri(file_uri="gs://bucket/...", mime_type="video/mp4")`** directly.
- Pairing **Option B + Vertex AI** means **0 MB of video transits the inference worker pods on the 99% clear path**; the worker only downloads the MP4 from GCS on the <1% detected clips to run `ffmpeg` frame extraction.
- **Migration path:** Design the async worker around a `clip_uri` (`gs://...` or local path) from day one. You can start with **Option A** and later switch the appliance to **Option B** without changing the worker or ADK workflow.

---

## 5. Local / Self-Hosted Models (Gemma 3 / Gemma 4) & GPU Trade-offs

### Suitability
- Multimodal open-weight models (**Gemma 3** `12B`/`27B` and **Gemma 4** `E4B`/`12B`/`26B-A4B` MoE/`31B`) support image/video understanding.
- **Fire / smoke & crowds:** Strong fit for mid-to-large variants (`12B`, `26B-A4B`, `27B`/`31B`).
- **Firearms:** Hardest category — small/ambiguous objects (handgun vs. phone/drill) and normalized `bounding_box` localization are noticeably weaker on smaller models than frontier Gemini unless using larger variants (`26B-A4B`/`27B`/`31B`) or domain fine-tuning/LoRA.
- **Prompt consolidation is essential:** Combine all detectors into **1 prompt per clip** (not 3 parallel calls) to avoid wasting 3× GPU compute.

### Architecture: Keep `inference-backend` on CPU
- Do **not** run model weights inside the `inference-backend` FastAPI pods.
- Keep `inference-backend` (FastAPI + ADK + `ffmpeg` + webhooks) on cheap CPU pods, and call a dedicated GPU model server (**vLLM** or **SGLang** exposing an OpenAI-compatible API) to get **continuous batching** and **KV-cache efficiency** across all cameras.
- CPU-only multimodal inference is too slow (tens of seconds/clip) for real-time surveillance; GPUs are required.

### Rough GPU Sizing & Decision Criteria (40 busy cameras = 8 clips/sec)
- At ~1,500–2,000 visual tokens/clip (1 combined prompt/clip) → ~12,000–16,000 input tokens/sec sustained.
- Quantized **Gemma 4 `12B` or `26B-A4B` (MoE)** fits on a 24 GB GPU (**NVIDIA L4** / RTX 4090) at roughly ~2–5 clips/sec per GPU → **~2–4 × L4** or **1–2 × L40S / A100 / H100** for 8 clips/sec + HA.
- **Use Hosted Gemini when:** traffic is bursty/quiet off-hours (pay-per-token = \$0 when idle), firearm accuracy & zero GPU ops are top priorities, or scale fluctuates widely.
- **Use Self-Hosted Gemma when:** strict on-prem / air-gapped data privacy prevents sending video to cloud APIs, or very high steady 24/7 camera volume makes fixed GPU hardware cheaper.
- **Best-of-both-worlds future option (2-Stage Cascade):**
  1. **Stage 1 (cheap local filter):** Ultra-fast edge/GPU detector (YOLO/RT-DETR or small Gemma `E4B`) filters ~95–98% of benign clips at high recall in milliseconds.
  2. **Stage 2 (Gemini or Gemma `31B`):** Only the remaining 2–5% candidate clips go to the heavy multimodal model for verification, false-positive suppression, and the `describe_detection_node` SOC briefing — keeping the same ADK HITL workflow while cutting model costs 10–20×.

---

## 6. Suggested Phased Evolution

### Near-Term (Targeted Enhancements on Current Architecture)
- Add `describe_detection_node` (splitting `register_pending_detection` after description, with fail-open fallback to `winning.summary`).
- Honor existing `spec.abort_on_detect` in `ParallelEarlyAbortDetectorNode` (Option A: primary winner + secondary hits).
- Delete `clear`/`skipped` MP4 clips from `EVIDENCE_DIR` after inference to prevent disk exhaustion.
- Configure cameras with 720p sub-stream RTSP URLs where appropriate.

### Later-Stage (Multi-Tenant Production Scale)
- Migrate `inference-backend` sessions to Postgres / Vertex AI Session Service and evidence storage to GCS/S3; move `configuration-backend` to Postgres + add short-TTL camera-config caching & pooled `httpx.AsyncClient`.
- Decouple `/api/v1/infer` via async `202 Accepted` + Pub/Sub queue + `clip_uri`-based workers (starting with Option A HTTP→GCS, upgrading to Option B Signed URL→GCS + Vertex AI `Part.from_uri("gs://...")` as camera count scales).
- Consolidate multi-detector prompts (or introduce a Stage-1 local filter cascade / self-hosted Gemma GPU tier for privacy-sensitive deployments).
