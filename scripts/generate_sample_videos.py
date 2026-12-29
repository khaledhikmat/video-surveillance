#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "google-antigravity",
#   "google-genai>=3.8.0",
#   "pydantic>=2.0.0",
# ]
# ///
"""Google Antigravity SDK agent script to generate realistic 5-second MP4 surveillance samples.

Uses an autonomous Google Antigravity SDK Agent (`google.antigravity.Agent`) equipped with
custom video-generation, FFmpeg normalization/verification, and manifest-cataloging tools to
plan and produce 10-15 close-to-real 5-second CCTV/surveillance MP4 clips covering the three
Video Detectors threat categories:
  - firearm (handguns, rifles, shotguns openly held or carried)
  - fire    (active open flames, electrical sparks, dense rising smoke)
  - crowd   (dense gatherings, surging groups, entrance/corridor bottlenecks)

Video synthesis uses Gemini Omni 1.2 Flash (`gemini-omni-1.2-flash`) via the Google Gen AI
Interactions API (`client.interactions.create` with `response_format={"type": "video", ...}`),
while the Antigravity Agent plans diverse camera perspectives/lighting, generates each clip,
autonomously refines prompts if a generation fails or is filtered, normalizes/verifies every
clip to H.264 `yuv420p` 5-second MP4 via `ffmpeg`/`ffprobe`, and writes `manifest.json`.

Quick Start:
    # 1. Obtain a Gemini API key from https://aistudio.google.com/app/api-keys
    export GEMINI_API_KEY="your-gemini-api-key"

    # 2. Run directly with uv (auto-installs dependencies via PEP 723 metadata):
    uv run scripts/generate_sample_videos.py

    # Or install dependencies into a virtualenv and run with python3:
    pip install google-antigravity "google-genai>=3.8.0" pydantic
    python3 scripts/generate_sample_videos.py --count 12 --output-dir sample-videos

    # Dry-run without calling Gemini video generation (creates labeled FFmpeg preview clips):
    python3 scripts/generate_sample_videos.py --dry-run --count 12
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

try:
    from google.antigravity import ToolContext, types as ag_types
except ImportError:
    ToolContext = Any  # type: ignore[misc, assignment]
    ag_types = Any  # type: ignore[misc, assignment]

VALID_CATEGORIES: tuple[str, ...] = ("firearm", "fire", "crowd")
DEFAULT_VIDEO_MODEL = "gemini-omni-1.2-flash"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent.parent / "sample-videos"
AI_STUDIO_KEYS_URL = "https://aistudio.google.com/app/api-keys"

logger = logging.getLogger("generate_sample_videos")


@dataclass(frozen=True)
class GeneratorSettings:
    """Runtime settings shared by the Antigravity agent and its custom tools."""

    output_dir: Path
    category_targets: dict[str, int]
    duration_sec: int = 5
    resolution: str = "720p"
    aspect_ratio: str = "16:9"
    delivery: str = "uri"
    video_model: str = DEFAULT_VIDEO_MODEL
    agent_model: str | None = None
    api_key: str | None = None
    vertex: bool = False
    project: str | None = None
    location: str = "us-central1"
    overwrite: bool = False
    normalize_mp4: bool = True
    cctv_overlay: bool = False
    dry_run: bool = False
    poll_interval_sec: float = 5.0
    video_timeout_sec: float = 360.0
    stream_thoughts: bool = False

    @property
    def total_target(self) -> int:
        return sum(self.category_targets.values())


@dataclass
class RunTracker:
    """In-memory tracker shared between tools and lifecycle hooks."""

    clips: dict[str, dict[str, Any]] = field(default_factory=dict)
    manifest_written: bool = False
    failures: list[dict[str, Any]] = field(default_factory=list)

    def counts_by_category(self) -> dict[str, int]:
        counts = {cat: 0 for cat in VALID_CATEGORIES}
        for entry in self.clips.values():
            cat = entry.get("category")
            if cat in counts:
                counts[cat] += 1
        return counts


def compute_category_targets(
    total_count: int,
    *,
    firearm: int | None = None,
    fire: int | None = None,
    crowd: int | None = None,
) -> dict[str, int]:
    """Computes per-category clip targets balanced across firearm, fire, and crowd."""
    explicit = {"firearm": firearm, "fire": fire, "crowd": crowd}
    if any(v is not None for v in explicit.values()):
        targets = {
            cat: (val if val is not None else 0) for cat, val in explicit.items()
        }
        if any(v < 0 for v in targets.values()):
            raise ValueError("Per-category counts must be non-negative.")
        if sum(targets.values()) == 0:
            raise ValueError("At least one clip must be requested.")
        return targets

    if total_count < 1:
        raise ValueError("--count must be at least 1.")

    base, rem = divmod(total_count, len(VALID_CATEGORIES))
    targets: dict[str, int] = {}
    for idx, cat in enumerate(VALID_CATEGORIES):
        targets[cat] = base + (1 if idx < rem else 0)
    return targets


def sanitize_slug(raw: str, max_len: int = 40) -> str:
    """Converts a scene label into a clean filesystem-safe slug."""
    cleaned = re.sub(r"[^a-z0-9]+", "_", raw.strip().lower()).strip("_")
    cleaned = re.sub(r"_+", "_", cleaned)
    if not cleaned:
        return "scene"
    return cleaned[:max_len].rstrip("_") or "scene"


def sha256_file(path: Path) -> str:
    """Computes the SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_ffmpeg_available() -> None:
    """Verifies that both ffmpeg and ffprobe are installed on PATH."""
    missing = [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]
    if missing:
        raise RuntimeError(
            f"Required media tool(s) not found on PATH: {', '.join(missing)}. "
            "Install FFmpeg (e.g., `brew install ffmpeg` on macOS or `apt install ffmpeg` on Linux)."
        )


def probe_mp4(path: Path) -> dict[str, Any]:
    """Inspects an MP4 file using ffprobe and returns stream metadata."""
    if not path.exists():
        raise FileNotFoundError(f"MP4 file does not exist: {path}")

    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(proc.stdout)
    streams = info.get("streams") or []
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        raise RuntimeError(f"No video stream found in {path.name}")

    fmt = info.get("format") or {}
    duration_raw = video_stream.get("duration") or fmt.get("duration") or "0"
    duration_sec = round(float(duration_raw), 3)

    fps = 0.0
    rate_str = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "0/1"
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        if float(den) > 0:
            fps = round(float(num) / float(den), 2)
    elif rate_str:
        fps = round(float(rate_str), 2)

    return {
        "filename": path.name,
        "path": str(path),
        "codec": video_stream.get("codec_name", "unknown"),
        "pix_fmt": video_stream.get("pix_fmt", "unknown"),
        "width": int(video_stream.get("width", 0)),
        "height": int(video_stream.get("height", 0)),
        "fps": fps,
        "duration_sec": duration_sec,
        "size_bytes": path.stat().st_size,
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
    }


def normalize_mp4_clip(
    src_path: Path,
    dst_path: Path,
    *,
    duration_sec: int = 5,
    cctv_overlay: bool = False,
    camera_label: str = "CAM-01",
) -> None:
    """Re-encodes a generated video into a clean H.264 yuv420p MP4 matching pipeline specs."""
    vf_filters: list[str] = []
    if cctv_overlay:
        safe_label = re.sub(r"[:'\\\n\r%]", " ", camera_label).strip()[:32] or "CAM-01"
        vf_filters.append(
            "drawbox=x=12:y=12:w=260:h=34:color=black@0.55:t=fill"
        )
        vf_filters.append(
            f"drawtext=text='REC  {safe_label}':x=22:y=20:fontsize=18:fontcolor=white"
        )

    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-i",
        str(src_path),
        "-t",
        f"{duration_sec:.2f}",
    ]
    if vf_filters:
        cmd.extend(["-vf", ",".join(vf_filters)])

    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "22",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(dst_path),
        ]
    )
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def synthesize_dry_run_mp4(
    dst_path: Path,
    *,
    category: str,
    camera_label: str,
    duration_sec: int = 5,
    resolution: str = "720p",
) -> None:
    """Creates a realistic-length synthetic moving MP4 placeholder during --dry-run tests."""
    dims = {
        "360p": "640x360",
        "720p": "1280x720",
        "1080p": "1920x1080",
        "4k": "3840x2160",
    }.get(resolution.lower(), "1280x720")
    tint_map = {
        "firearm": "eq=contrast=1.08:saturation=0.85",
        "fire": "colorbalance=rs=0.25:gs=0.05:bs=-0.15",
        "crowd": "colorbalance=rs=-0.05:gs=0.05:bs=0.18",
    }
    vf = tint_map.get(category, "null")
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={dims}:rate=24:duration={duration_sec}",
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-g",
        "24",
        "-movflags",
        "+faststart",
        str(dst_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def compute_motion_score(path: Path) -> float:
    """Estimates normalized frame-to-frame motion between early and late frames via FFmpeg.

    Matches the Go appliance's stagnant-camera concern: verifies the generated clip is not
    a frozen/static image. Returns a score in [0.0, 1.0].
    """
    with tempfile.TemporaryDirectory(prefix="vd-motion-") as tmp:
        f1 = Path(tmp) / "f1.raw"
        f2 = Path(tmp) / "f2.raw"
        for ts, out in (("0.5", f1), ("3.5", f2)):
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    ts,
                    "-i",
                    str(path),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=64:36,format=gray",
                    "-f",
                    "rawvideo",
                    str(out),
                ],
                check=True,
                capture_output=True,
            )
        b1 = f1.read_bytes()
        b2 = f2.read_bytes()
        if not b1 or len(b1) != len(b2):
            return 0.0
        mean_abs_diff = sum(abs(a - b) for a, b in zip(b1, b2)) / (len(b1) * 255.0)
        return round(mean_abs_diff, 4)


def _create_genai_client(settings: GeneratorSettings) -> Any:
    """Initializes a google.genai.Client for Gemini Omni video generation."""
    from google import genai

    client_kwargs: dict[str, Any] = {
        "http_options": {"api_version": "v1beta", "timeout": 300_000},
    }
    if settings.vertex:
        client_kwargs["vertexai"] = True
        if settings.api_key:
            client_kwargs["api_key"] = settings.api_key
        else:
            client_kwargs["project"] = settings.project
            client_kwargs["location"] = settings.location
    elif settings.api_key:
        client_kwargs["api_key"] = settings.api_key

    return genai.Client(**client_kwargs)


def _extract_video_output(interaction: Any) -> tuple[str | None, str | None]:
    """Extracts (base64_data, file_uri) from an Interaction response."""
    output_video = getattr(interaction, "output_video", None)
    if output_video is not None:
        data = getattr(output_video, "data", None)
        uri = getattr(output_video, "uri", None)
        if data or uri:
            return data, uri

    # Fallback: scan trailing model_output steps for video content blocks
    for step in reversed(getattr(interaction, "steps", None) or []):
        for item in getattr(step, "content", None) or []:
            if getattr(item, "type", None) == "video":
                data = getattr(item, "data", None)
                uri = getattr(item, "uri", None)
                if data or uri:
                    return data, uri
    return None, None


def _download_video_uri(client: Any, uri: str, dst_path: Path, poll_interval_sec: float) -> None:
    """Waits for a generated File API video URI to become ACTIVE and downloads it."""
    # Extract the files/<id> resource name from full URI if present
    match = re.search(r"(files/[A-Za-z0-9._-]+)", uri)
    file_resource = match.group(1) if match else uri

    deadline = time.monotonic() + 180.0
    while time.monotonic() < deadline:
        try:
            f_info = client.files.get(name=file_resource)
            state_name = getattr(getattr(f_info, "state", None), "name", None) or str(
                getattr(f_info, "state", "")
            )
            if state_name.upper() in ("ACTIVE", ""):
                break
            if state_name.upper() == "FAILED":
                raise RuntimeError(f"Generated video file {file_resource} entered FAILED state.")
        except Exception as exc:
            # Some URIs are directly downloadable without files.get; stop polling if not a File API name
            if "files/" not in file_resource:
                break
            logger.debug("Polling file state for %s: %s", file_resource, exc)
        time.sleep(min(poll_interval_sec, 5.0))

    downloaded = client.files.download(file=uri, destination=str(dst_path))
    if not dst_path.exists() and isinstance(downloaded, (bytes, bytearray)):
        dst_path.write_bytes(bytes(downloaded))
    if not dst_path.exists() or dst_path.stat().st_size == 0:
        raise RuntimeError(f"Downloaded video from {uri} was empty.")


def generate_video_with_gemini_omni(
    *,
    prompt: str,
    raw_dst: Path,
    settings: GeneratorSettings,
) -> dict[str, Any]:
    """Calls Gemini Omni 1.2 Flash via the Interactions API to generate a 5-second MP4."""
    client = _create_genai_client(settings)

    response_format: dict[str, Any] = {
        "type": "video",
        "duration": f"{settings.duration_sec}s",
        "aspect_ratio": settings.aspect_ratio,
        "resolution": settings.resolution,
        "delivery": settings.delivery,
    }

    interaction = client.interactions.create(
        model=settings.video_model,
        input=prompt,
        response_format=response_format,
        background=True,
    )
    interaction_id = getattr(interaction, "id", None)
    status = str(getattr(interaction, "status", "completed")).lower()

    deadline = time.monotonic() + settings.video_timeout_sec
    while status in ("queued", "in_progress", "pending") and interaction_id:
        if time.monotonic() > deadline:
            raise TimeoutError(
                f"Video generation interaction {interaction_id} timed out after "
                f"{settings.video_timeout_sec:.0f}s."
            )
        time.sleep(settings.poll_interval_sec)
        interaction = client.interactions.get(interaction_id)
        status = str(getattr(interaction, "status", "")).lower()

    if status in ("failed", "cancelled", "incomplete"):
        errors = getattr(interaction, "errors", None) or getattr(interaction, "error", None)
        raise RuntimeError(
            f"Video generation ended with status={status} (interaction={interaction_id}): {errors}"
        )

    b64_data, uri = _extract_video_output(interaction)
    if b64_data:
        raw_bytes = base64.b64decode(b64_data) if isinstance(b64_data, str) else bytes(b64_data)
        raw_dst.write_bytes(raw_bytes)
    elif uri:
        _download_video_uri(client, uri, raw_dst, settings.poll_interval_sec)
    else:
        raise RuntimeError(
            f"Interaction {interaction_id} completed with no output_video payload. "
            "The prompt may have been blocked by safety filters."
        )

    return {
        "interaction_id": interaction_id,
        "delivery": "inline" if b64_data else "uri",
        "video_model": settings.video_model,
    }


def _scan_existing_clips(output_dir: Path) -> dict[str, dict[str, Any]]:
    """Scans output_dir for existing valid MP4 clips named <category>_<nn>_<slug>.mp4."""
    existing: dict[str, dict[str, Any]] = {}
    if not output_dir.exists():
        return existing

    pattern = re.compile(r"^(firearm|fire|crowd)_(\d+)_([a-z0-9_]+)\.mp4$")
    for mp4_path in sorted(output_dir.glob("*.mp4")):
        match = pattern.match(mp4_path.name)
        if not match:
            continue
        category = match.group(1)
        try:
            meta = probe_mp4(mp4_path)
            if meta["size_bytes"] > 0 and meta["duration_sec"] >= 3.0:
                existing[mp4_path.name] = {
                    **meta,
                    "category": category,
                    "sha256": sha256_file(mp4_path),
                    "preexisting": True,
                }
        except Exception as exc:
            logger.warning("Ignoring corrupt existing MP4 %s: %s", mp4_path.name, exc)
    return existing


def build_agent_tools(settings: GeneratorSettings, tracker: RunTracker) -> list[Any]:
    """Constructs the custom Python tools exposed to the Google Antigravity SDK Agent."""

    def list_existing_clips(ctx: ToolContext) -> str:
        """Inspects the output directory and reports existing valid clips plus remaining counts needed per category.

        Call this tool first to see what clips are already present (for resume support) and
        how many firearm, fire, and crowd clips still need to be generated.
        """
        if not settings.overwrite:
            found = _scan_existing_clips(settings.output_dir)
            for name, meta in found.items():
                tracker.clips.setdefault(name, meta)
        ctx.set_state("clips", dict(tracker.clips))

        current_counts = tracker.counts_by_category()
        remaining = {
            cat: max(0, settings.category_targets[cat] - current_counts[cat])
            for cat in VALID_CATEGORIES
        }
        payload = {
            "output_dir": str(settings.output_dir),
            "targets": settings.category_targets,
            "current_counts": current_counts,
            "remaining_needed": remaining,
            "existing_files": sorted(tracker.clips.keys()),
        }
        return json.dumps(payload, indent=2)

    def generate_surveillance_clip(
        category: str,
        scene_slug: str,
        prompt: str,
        camera_label: str,
        description: str,
        ctx: ToolContext,
    ) -> str:
        """Generates a single close-to-real 5-second surveillance MP4 clip, normalizes it with FFmpeg, and validates it.

        Args:
            category: Detector category; must be one of "firearm", "fire", or "crowd".
            scene_slug: Short lowercase snake_case identifier for the scene, e.g. "office_lobby_entrance".
            prompt: Detailed photorealistic fixed-CCTV video generation prompt (no graphic violence or gore).
            camera_label: Short camera label for metadata and optional HUD, e.g. "CAM-01 LOBBY".
            description: Concise 1-sentence human description of the threat event in the clip.
            ctx: Injected Antigravity ToolContext for state tracking.
        """
        cat = category.strip().lower()
        if cat not in VALID_CATEGORIES:
            raise ValueError(
                f"Invalid category '{category}'. Must be one of: {', '.join(VALID_CATEGORIES)}."
            )

        current_counts = tracker.counts_by_category()
        if current_counts[cat] >= settings.category_targets[cat]:
            return json.dumps(
                {
                    "status": "skipped_target_reached",
                    "category": cat,
                    "message": (
                        f"Category '{cat}' already has {current_counts[cat]}/"
                        f"{settings.category_targets[cat]} clips."
                    ),
                },
                indent=2,
            )

        settings.output_dir.mkdir(parents=True, exist_ok=True)
        next_idx = current_counts[cat] + 1
        slug = sanitize_slug(scene_slug)
        filename = f"{cat}_{next_idx:02d}_{slug}.mp4"
        final_path = settings.output_dir / filename

        # Avoid accidental collision when resuming or using similar slugs
        while final_path.exists() and not settings.overwrite:
            next_idx += 1
            filename = f"{cat}_{next_idx:02d}_{slug}.mp4"
            final_path = settings.output_dir / filename

        print(
            f"[sample-gen] Generating {filename} ({cat} {current_counts[cat] + 1}/"
            f"{settings.category_targets[cat]}, {settings.duration_sec}s, {settings.resolution})...",
            flush=True,
        )

        with tempfile.TemporaryDirectory(prefix="vd-clip-gen-") as tmpdir:
            raw_path = Path(tmpdir) / "raw.mp4"
            gen_meta: dict[str, Any]

            if settings.dry_run:
                synthesize_dry_run_mp4(
                    raw_path,
                    category=cat,
                    camera_label=camera_label,
                    duration_sec=settings.duration_sec,
                    resolution=settings.resolution,
                )
                gen_meta = {
                    "interaction_id": "dry-run",
                    "delivery": "synthetic-ffmpeg",
                    "video_model": "dry-run-ffmpeg",
                }
            else:
                gen_meta = generate_video_with_gemini_omni(
                    prompt=prompt,
                    raw_dst=raw_path,
                    settings=settings,
                )

            if settings.normalize_mp4 or settings.cctv_overlay:
                normalize_mp4_clip(
                    raw_path,
                    final_path,
                    duration_sec=settings.duration_sec,
                    cctv_overlay=settings.cctv_overlay,
                    camera_label=camera_label,
                )
            else:
                shutil.copy2(raw_path, final_path)

        probe = probe_mp4(final_path)
        motion = compute_motion_score(final_path)
        entry = {
            **probe,
            "category": cat,
            "camera_label": camera_label,
            "description": description,
            "prompt": prompt,
            "motion_score": motion,
            "sha256": sha256_file(final_path),
            "created_at": datetime.now(timezone.utc).isoformat(),
            **gen_meta,
        }
        tracker.clips[filename] = entry
        ctx.set_state("clips", dict(tracker.clips))

        updated_counts = tracker.counts_by_category()
        remaining = {
            c: max(0, settings.category_targets[c] - updated_counts[c])
            for c in VALID_CATEGORIES
        }
        print(
            f"[sample-gen] Saved {filename} ({probe['duration_sec']}s, "
            f"{probe['width']}x{probe['height']}, {probe['size_bytes']:,} bytes, motion={motion})",
            flush=True,
        )

        return json.dumps(
            {
                "status": "generated",
                "clip": {
                    "filename": filename,
                    "category": cat,
                    "duration_sec": probe["duration_sec"],
                    "resolution": f"{probe['width']}x{probe['height']}",
                    "fps": probe["fps"],
                    "size_bytes": probe["size_bytes"],
                    "motion_score": motion,
                },
                "progress": updated_counts,
                "remaining_needed": remaining,
            },
            indent=2,
        )

    def verify_clip(filename: str) -> str:
        """Verifies a generated MP4 clip in the output directory with ffprobe and motion scoring.

        Args:
            filename: Name of the MP4 file inside the output directory, e.g. "fire_01_warehouse.mp4".
        """
        safe_name = Path(filename).name
        target = settings.output_dir / safe_name
        meta = probe_mp4(target)
        motion = compute_motion_score(target)
        duration_ok = abs(meta["duration_sec"] - settings.duration_sec) <= 0.6
        motion_ok = motion >= 0.015
        return json.dumps(
            {
                "filename": safe_name,
                "valid": bool(duration_ok and meta["size_bytes"] > 10_000 and motion_ok),
                "duration_ok": duration_ok,
                "motion_ok": motion_ok,
                "motion_score": motion,
                **meta,
            },
            indent=2,
        )

    def save_manifest(ctx: ToolContext) -> str:
        """Writes manifest.json summarizing all generated 5-second MP4 surveillance sample clips."""
        settings.output_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = settings.output_dir / "manifest.json"
        counts = tracker.counts_by_category()
        manifest = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "video_model": "dry-run-ffmpeg" if settings.dry_run else settings.video_model,
            "duration_sec": settings.duration_sec,
            "resolution": settings.resolution,
            "aspect_ratio": settings.aspect_ratio,
            "targets": settings.category_targets,
            "counts": counts,
            "total_clips": len(tracker.clips),
            "clips": [tracker.clips[k] for k in sorted(tracker.clips.keys())],
        }
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        tracker.manifest_written = True
        ctx.set_state("manifest_path", str(manifest_path))
        print(f"[sample-gen] Wrote manifest to {manifest_path}", flush=True)
        return json.dumps(
            {
                "status": "saved",
                "manifest_path": str(manifest_path),
                "total_clips": len(tracker.clips),
                "counts": counts,
            },
            indent=2,
        )

    return [list_existing_clips, generate_surveillance_clip, verify_clip, save_manifest]


def build_agent_hooks(settings: GeneratorSettings, tracker: RunTracker) -> list[Any]:
    """Creates lifecycle hooks for progress logging, error recovery, and completion enforcement."""
    from google.antigravity.hooks import hooks

    @hooks.on_session_start
    async def on_start() -> None:
        mode = "DRY-RUN (FFmpeg preview)" if settings.dry_run else f"LIVE ({settings.video_model})"
        print(
            f"[antigravity] Session started | mode={mode} | "
            f"targets={settings.category_targets} | output={settings.output_dir}",
            flush=True,
        )

    @hooks.on_session_end
    async def on_end() -> None:
        print(
            f"[antigravity] Session finished | generated={tracker.counts_by_category()} "
            f"(total={len(tracker.clips)}/{settings.total_target})",
            flush=True,
        )

    @hooks.on_tool_error
    async def on_error(data: Exception) -> str | None:
        msg = str(data)
        tracker.failures.append({"error": msg, "at": datetime.now(timezone.utc).isoformat()})
        logger.warning("Tool error intercepted: %s", msg)
        lowered = msg.lower()
        if any(tok in lowered for tok in ("safety", "prohibited", "blocked", "no output_video")):
            return (
                f"[Video generation failed or was filtered: {msg}] "
                "Please rephrase the prompt as calm, non-violent fixed-CCTV security-awareness "
                "or physical-security training footage (no gunfire, no violence, no injuries, "
                "clear daylight/indoor surveillance framing) and retry with a slightly different scene."
            )
        return (
            f"[Tool error: {msg}] Inspect the error details, adjust parameters if needed, "
            "and retry."
        )

    @hooks.stop
    async def on_stop(data: ag_types.StopArgs) -> ag_types.StopHookResult:
        counts = tracker.counts_by_category()
        missing = {
            cat: max(0, settings.category_targets[cat] - counts[cat])
            for cat in VALID_CATEGORIES
            if counts[cat] < settings.category_targets[cat]
        }
        if data.continuation_count < 2:
            if missing:
                return ag_types.StopHookResult(
                    decision=ag_types.StopDecision.CONTINUE,
                    reason=(
                        f"You have not finished generating all requested clips yet. "
                        f"Still missing: {json.dumps(missing)}. Please generate the remaining "
                        f"clips with generate_surveillance_clip and then call save_manifest."
                    ),
                )
            if not tracker.manifest_written:
                return ag_types.StopHookResult(
                    decision=ag_types.StopDecision.CONTINUE,
                    reason=(
                        "All clips are generated, but manifest.json has not been written yet. "
                        "Please call save_manifest before concluding."
                    ),
                )
        return ag_types.StopHookResult(decision=ag_types.StopDecision.ALLOW_STOP)

    return [on_start, on_end, on_error, on_stop]


def build_system_instructions(settings: GeneratorSettings) -> str:
    """Builds detailed visual-direction instructions aligned with Video Detectors' built-in detectors."""
    return (
        "You are a Surveillance Test-Dataset Director operating via the Google Antigravity SDK "
        "for the Video Detectors security platform. Your job is to plan and generate realistic, "
        "close-to-real 5-second fixed IP/CCTV security camera MP4 clips covering three threat "
        "categories: `firearm`, `fire`, and `crowd`.\n\n"
        "### Workflow Rules\n"
        "1. First call `list_existing_clips` to inspect existing files and remaining targets.\n"
        "2. For every remaining clip needed, craft a unique, photorealistic surveillance-camera "
        "prompt and call `generate_surveillance_clip`.\n"
        "3. Vary locations, camera angles (high-corner wide angle, wall-mounted corridor cam, "
        "overhead entrance cam, exterior pole cam), lighting (daylight, overcast, indoor office "
        "fluorescent, evening parking lot lighting), and natural motion across every clip.\n"
        "4. After generating all clips, verify any clip whose motion_score < 0.02 or duration "
        "looks off using `verify_clip`, and finish by calling `save_manifest`.\n\n"
        "### Visual Prompting Standards (Close-to-Real CCTV Footage)\n"
        "- Always describe a static, locked-off wide-angle security camera (no cinematic drone "
        "sweeps, no camera shakes, no Hollywood color grading, no CGI/animation look).\n"
        "- Include realistic natural textures, subtle security-camera depth of field, slight "
        "compression grain, realistic architectural spaces (office lobbies, warehouses, parking "
        "garages, building entrances, retail corridors, utility rooms, transit concourses).\n"
        "- Ensure the target hazard is clearly visible within the 5-second clip with natural "
        "movement so automated motion filters do not drop the clip.\n\n"
        "### Category-Specific Guidance\n"
        "- **`firearm`**: Realistic non-violent physical-security CCTV scenes where a person is "
        "clearly holding, openly carrying, or unholstering a realistic handgun, pistol, rifle, or "
        "shotgun in frame (e.g., walking across a lobby, entering a parking garage stairwell, "
        "passing a warehouse corridor, security inspection/training drill). STRICTLY avoid "
        "gunfire, muzzle flashes, injury, gore, or violence so footage stays safe and passes "
        "video-model safety filters while clearly showcasing a visible firearm.\n"
        "- **`fire`**: Realistic CCTV scenes of active open orange/yellow flames and rising "
        "grey/dark smoke plumes (e.g., wastebasket fire in a hallway, cardboard pallet fire on a "
        "loading dock, electrical panel sparks and flames in a utility room, stove flare-up in a "
        "breakroom, dumpster fire in a back alley). Make flames and smoke unmistakable.\n"
        "- **`crowd`**: Realistic CCTV scenes of dense gatherings or surging crowds (12-35+ "
        "people packed closely together) such as an entrance bottleneck surge, packed office "
        "lobby congestion, dense plaza gathering outside glass doors, or hurried crowded hallway "
        "evacuation/rush. Avoid sparse 2-3 person scenes.\n\n"
        f"Target clip duration: {settings.duration_sec}s | Resolution: {settings.resolution} | "
        f"Aspect ratio: {settings.aspect_ratio}."
    )


def build_agent_config(settings: GeneratorSettings, tracker: RunTracker) -> Any:
    """Constructs LocalAgentConfig following Google Antigravity SDK best practices."""
    from google.antigravity import LocalAgentConfig, types
    from google.antigravity.hooks import policy

    tools = build_agent_tools(settings, tracker)
    agent_hooks = build_agent_hooks(settings, tracker)

    # Least-privilege policy: deny all built-ins except our 4 controlled tools and finish
    policies = [
        policy.deny_all(),
        policy.allow("list_existing_clips"),
        policy.allow("generate_surveillance_clip"),
        policy.allow("verify_clip"),
        policy.allow("save_manifest"),
        policy.allow("finish"),
    ]

    capabilities = types.CapabilitiesConfig(
        agent_behavior=types.AgentBehavior.AUTONOMOUS,
        disabled_tools=[
            types.BuiltinTools.RUN_COMMAND,
            types.BuiltinTools.CREATE_FILE,
            types.BuiltinTools.EDIT_FILE,
            types.BuiltinTools.GENERATE_IMAGE,
            types.BuiltinTools.SEARCH_WEB,
            types.BuiltinTools.READ_URL_CONTENT,
            types.BuiltinTools.START_SUBAGENT,
            types.BuiltinTools.ASK_QUESTION,
        ],
    )

    total = max(1, settings.total_target)
    budget_config = types.BudgetConfig(
        max_model_calls=max(30, total * 3 + 10),
        max_tool_calls=max(40, total * 4 + 10),
    )

    retry_config = types.RetryConfig(
        api_retry=types.ModelAPIRetryConfig(
            max_retries=5,
            initial_sleep_duration_ms=1000,
            exponential_multiplier=2.0,
            jitter_range=0.15,
        ),
    )

    config_kwargs: dict[str, Any] = {
        "system_instructions": types.TemplatedSystemInstructions(
            identity=build_system_instructions(settings)
        ),
        "tools": tools,
        "policies": policies,
        "hooks": agent_hooks,
        "capabilities": capabilities,
        "budget_config": budget_config,
        "retry_config": retry_config,
    }

    # Only set model explicitly if the user requested one (per Antigravity SDK guidelines)
    if settings.agent_model:
        config_kwargs["model"] = settings.agent_model

    if settings.vertex:
        config_kwargs["vertex"] = True
        if settings.api_key:
            config_kwargs["api_key"] = settings.api_key
        else:
            config_kwargs["project"] = settings.project
            config_kwargs["location"] = settings.location
    elif settings.api_key:
        config_kwargs["api_key"] = settings.api_key

    return LocalAgentConfig(**config_kwargs)


def validate_credentials(settings: GeneratorSettings) -> None:
    """Checks for required Gemini API or Vertex AI credentials before launching the agent."""
    if settings.vertex:
        if not settings.api_key and not settings.project:
            raise RuntimeError(
                "Vertex AI mode requires either --api-key (Express Mode) or "
                "--project / GOOGLE_CLOUD_PROJECT with `gcloud auth application-default login`."
            )
        return

    api_key = settings.api_key or os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "Missing GEMINI_API_KEY.\n"
            f"1. Create an API key in Google AI Studio: {AI_STUDIO_KEYS_URL}\n"
            "2. Export it in your shell: export GEMINI_API_KEY='your-key-here'\n"
            "   (Or pass --api-key, or use --vertex with Vertex AI credentials.)"
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run a Google Antigravity SDK agent to generate 10-15 close-to-real 5-second "
            "surveillance MP4 sample files (firearm, fire, and crowd scenes)."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--count",
        type=int,
        default=12,
        help="Total number of 5-second MP4 sample clips to generate (recommended 10-15).",
    )
    parser.add_argument(
        "--firearm",
        type=int,
        default=None,
        help="Override exact number of firearm clips (overrides --count split when any category flag is set).",
    )
    parser.add_argument(
        "--fire",
        type=int,
        default=None,
        help="Override exact number of fire clips.",
    )
    parser.add_argument(
        "--crowd",
        type=int,
        default=None,
        help="Override exact number of crowd clips.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory where generated MP4 clips and manifest.json will be saved.",
    )
    parser.add_argument(
        "--duration",
        type=int,
        default=5,
        choices=range(3, 16),
        metavar="SEC",
        help="Clip duration in seconds (3-15, default 5s to match Video Detectors appliance clips).",
    )
    parser.add_argument(
        "--resolution",
        default="720p",
        choices=("360p", "720p", "1080p", "4k"),
        help="Target video resolution for Gemini Omni 1.2 Flash.",
    )
    parser.add_argument(
        "--aspect-ratio",
        default="16:9",
        choices=("16:9", "9:16"),
        help="Video aspect ratio.",
    )
    parser.add_argument(
        "--delivery",
        default="uri",
        choices=("uri", "inline"),
        help="Video payload delivery mode from Gemini Interactions API.",
    )
    parser.add_argument(
        "--video-model",
        default=DEFAULT_VIDEO_MODEL,
        help="Gemini video generation model identifier.",
    )
    parser.add_argument(
        "--agent-model",
        default=None,
        help="Optional Antigravity agent model override (leave unset to use the SDK default).",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="Optional Gemini API key (defaults to GEMINI_API_KEY environment variable).",
    )
    parser.add_argument(
        "--vertex",
        action="store_true",
        help="Use Gemini Enterprise Agent Platform (Vertex AI) instead of AI Studio.",
    )
    parser.add_argument(
        "--project",
        default=os.environ.get("GOOGLE_CLOUD_PROJECT"),
        help="GCP project ID for Vertex AI Standard Mode (ADC).",
    )
    parser.add_argument(
        "--location",
        default=os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1"),
        help="GCP region for Vertex AI Standard Mode.",
    )
    parser.add_argument(
        "--cctv-overlay",
        action="store_true",
        help="Burn a subtle top-left 'REC CAM-XX' security-camera label onto clips via FFmpeg.",
    )
    parser.add_argument(
        "--no-normalize",
        action="store_true",
        help="Skip FFmpeg H.264/yuv420p post-normalization and save raw model output directly.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Regenerate all clips instead of resuming/skipping existing valid clips.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Test the full Antigravity agent workflow using local FFmpeg synthetic previews instead of calling Gemini video generation.",
    )
    parser.add_argument(
        "--stream-thoughts",
        action="store_true",
        help="Print the Antigravity agent's internal reasoning thoughts while running.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose SDK and script logging.",
    )
    return parser.parse_args(argv)


async def run_agent_generation(settings: GeneratorSettings) -> int:
    """Runs the Google Antigravity SDK agent to generate the surveillance sample dataset."""
    try:
        from google.antigravity import Agent, types
    except ImportError as exc:
        raise RuntimeError(
            "The `google-antigravity` package is not installed in this Python environment.\n"
            "Install it with:\n"
            "  pip install google-antigravity 'google-genai>=3.8.0' pydantic\n"
            "Or run directly with uv:\n"
            "  uv run scripts/generate_sample_videos.py"
        ) from exc

    tracker = RunTracker()
    config = build_agent_config(settings, tracker)

    user_prompt = (
        f"Generate {settings.total_target} distinct, close-to-real {settings.duration_sec}-second "
        f"MP4 security-camera sample clips into `{settings.output_dir}` with the following "
        f"exact breakdown:\n"
        f"- firearm: {settings.category_targets['firearm']} clips\n"
        f"- fire:    {settings.category_targets['fire']} clips\n"
        f"- crowd:   {settings.category_targets['crowd']} clips\n\n"
        "Start by calling `list_existing_clips`, then generate each missing clip with varied "
        "real-world surveillance locations, camera angles, and lighting using "
        "`generate_surveillance_clip`. When all clips are ready, call `save_manifest` and "
        "return a concise table of the generated files."
    )

    try:
        async with Agent(config=config) as agent:
            response = await agent.chat(user_prompt)

            if settings.stream_thoughts:
                async for thought in response.thoughts:
                    print(thought, end="", flush=True)
                print("\n", flush=True)

            print("\n=== Antigravity Agent Summary ===", flush=True)
            async for chunk in response:
                print(chunk, end="", flush=True)
            print("\n", flush=True)

            if response.stop_reason not in (None, types.StopReason.UNSPECIFIED):
                logger.warning("Agent turn stopped with reason: %s", response.stop_reason)

    except types.AntigravityValidationError as exc:
        logger.error("Antigravity validation error: %s", exc)
        return 2
    except types.AntigravityConnectionError as exc:
        logger.error("Antigravity connection error: %s", exc)
        return 3

    counts = tracker.counts_by_category()
    if all(counts[c] >= settings.category_targets[c] for c in VALID_CATEGORIES):
        return 0

    logger.error(
        "Completed with incomplete clip counts: got %s, expected %s",
        counts,
        settings.category_targets,
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    try:
        ensure_ffmpeg_available()
        targets = compute_category_targets(
            args.count,
            firearm=args.firearm,
            fire=args.fire,
            crowd=args.crowd,
        )
        settings = GeneratorSettings(
            output_dir=args.output_dir.resolve(),
            category_targets=targets,
            duration_sec=args.duration,
            resolution=args.resolution,
            aspect_ratio=args.aspect_ratio,
            delivery=args.delivery,
            video_model=args.video_model,
            agent_model=args.agent_model,
            api_key=args.api_key or os.environ.get("GEMINI_API_KEY"),
            vertex=args.vertex,
            project=args.project,
            location=args.location,
            overwrite=args.overwrite,
            normalize_mp4=not args.no_normalize,
            cctv_overlay=args.cctv_overlay,
            dry_run=args.dry_run,
            stream_thoughts=args.stream_thoughts,
        )
        validate_credentials(settings)
    except Exception as exc:
        print(f"[sample-gen] Error: {exc}", file=sys.stderr)
        return 1

    try:
        return asyncio.run(run_agent_generation(settings))
    except KeyboardInterrupt:
        print("\n[sample-gen] Interrupted by user.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"[sample-gen] Fatal error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
