"""Shared pytest fixtures for inference-backend tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.app_utils.services import reset_session_service_cache
from app.describer import reset_describer_callable
from app.detectors import reset_detector_callable
from app.queue import reset_cloud_tasks_dispatcher
from app.tools import reset_gcs_overrides, reset_http_client_factory


@pytest.fixture(scope="session")
def synthetic_mp4_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Generates a real 5-second synthetic MP4 clip using ffmpeg once per test session."""
    out_dir = tmp_path_factory.mktemp("clips")
    clip_path = out_dir / "synthetic_5s_firearm.mp4"
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=5:size=320x240:rate=10",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(clip_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"ffmpeg failed: {res.stderr}"
    assert clip_path.exists() and clip_path.stat().st_size > 0
    return clip_path


@pytest.fixture(autouse=True)
def reset_overrides():
    """Ensures every test starts and ends with clean global overrides."""
    reset_detector_callable()
    reset_describer_callable()
    reset_http_client_factory()
    reset_gcs_overrides()
    reset_cloud_tasks_dispatcher()
    yield
    reset_detector_callable()
    reset_describer_callable()
    reset_http_client_factory()
    reset_gcs_overrides()
    reset_cloud_tasks_dispatcher()
    reset_session_service_cache()
