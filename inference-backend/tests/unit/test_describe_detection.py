"""Unit tests for describe_detection_node and configurable frame/clip modes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.adk.apps import App
from google.adk.runners import InMemoryRunner
from google.adk.workflow import START, Workflow, node
from google.genai import types

from app.agent import describe_detection_node
from app.config import DescriptionMode, parse_description_mode
from app.describer import describe_detection_with_gemini, set_describer_callable
from app.schemas import (
    DescribedEvidenceOutput,
    DetectorResult,
    ExtractedEvidenceOutput,
    SceneDescriptionResponse,
)
from app.tools import extract_evidence_frame


async def _make_extracted_evidence(
    tmp_path: Path,
    synthetic_mp4_path: Path,
) -> ExtractedEvidenceOutput:
    frame_path = tmp_path / "det-unit123.jpg"
    await extract_evidence_frame(str(synthetic_mp4_path), 1.5, frame_path)
    return ExtractedEvidenceOutput(
        detection_id="det-unit123",
        tenant_id="tenant-acme",
        camera_id="cam-lobby",
        camera_name="Lobby North",
        camera_location="Building A Main Entrance",
        appliance_id="app-worker-1",
        clip_path=str(synthetic_mp4_path),
        clip_filename=synthetic_mp4_path.name,
        frame_path=str(frame_path),
        frame_url="/api/v1/evidence/det-unit123.jpg",
        clip_url=f"/api/v1/evidence/{synthetic_mp4_path.name}",
        captured_at="2026-12-31T14:00:00Z",
        aborted_early=True,
        cancelled_detectors=["fire"],
        detection=DetectorResult(
            detector_key="firearm",
            detected=True,
            confidence=0.93,
            timestamp_sec=1.5,
            bounding_box=[120, 200, 680, 600],
            summary="Subject holding dark handgun near entrance.",
        ),
    )


async def _run_describe_node(extracted: ExtractedEvidenceOutput) -> DescribedEvidenceOutput:
    @node(name="seed_extracted")
    async def seed_extracted(ctx, node_input):
        return extracted.model_dump()

    wf = Workflow(
        name="test_describe_wf",
        edges=[(START, seed_extracted), (seed_extracted, describe_detection_node)],
    )
    runner = InMemoryRunner(app=App(name="test_app", root_agent=wf))
    await runner.session_service.create_session(
        app_name="test_app", user_id="u1", session_id="s-desc"
    )

    outputs: list[dict[str, Any]] = []
    async for ev in runner.run_async(
        user_id="u1",
        session_id="s-desc",
        new_message=types.Content(role="user", parts=[types.Part.from_text(text="go")]),
    ):
        if isinstance(ev.output, dict) and "description_mode" in ev.output:
            outputs.append(ev.output)

    assert outputs, "Expected DescribedEvidenceOutput from describe_detection_node"
    return DescribedEvidenceOutput.model_validate(outputs[-1])


def test_parse_description_mode_variants():
    assert parse_description_mode(None) == "frame_only"
    assert parse_description_mode("") == "frame_only"
    assert parse_description_mode("frame_only") == "frame_only"
    assert parse_description_mode("FRAME") == "frame_only"
    assert parse_description_mode("frame_and_clip") == "frame_and_clip"
    assert parse_description_mode("both") == "frame_and_clip"
    assert parse_description_mode("frame+clip") == "frame_and_clip"
    assert parse_description_mode("disabled") == "disabled"
    assert parse_description_mode("off") == "disabled"
    assert parse_description_mode("unexpected-value") == "frame_only"


@pytest.mark.asyncio
async def test_describe_detection_node_frame_only_passes_only_jpeg(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    monkeypatch.setenv("DESCRIPTION_MODE", "frame_only")
    extracted = await _make_extracted_evidence(tmp_path, synthetic_mp4_path)

    captured: dict[str, Any] = {}

    async def fake_describer(
        ev: ExtractedEvidenceOutput,
        frame_bytes: bytes,
        mp4_bytes: bytes | None,
        mode: DescriptionMode,
    ) -> str:
        captured["frame_bytes"] = frame_bytes
        captured["mp4_bytes"] = mp4_bytes
        captured["mode"] = mode
        captured["camera_location"] = ev.camera_location
        return "Person in dark jacket holding a metallic handgun near the lobby glass door."

    set_describer_callable(fake_describer)
    result = await _run_describe_node(extracted)

    assert captured["mode"] == "frame_only"
    assert captured["frame_bytes"][:2] == b"\xff\xd8"
    assert captured["mp4_bytes"] is None
    assert captured["camera_location"] == "Building A Main Entrance"
    assert result.description_mode == "frame_only"
    assert "metallic handgun" in result.description
    assert result.detection.summary == "Subject holding dark handgun near entrance."


@pytest.mark.asyncio
async def test_describe_detection_node_frame_and_clip_passes_both(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    monkeypatch.setenv("DESCRIPTION_MODE", "frame_and_clip")
    extracted = await _make_extracted_evidence(tmp_path, synthetic_mp4_path)

    captured: dict[str, Any] = {}

    async def fake_describer(
        ev: ExtractedEvidenceOutput,
        frame_bytes: bytes,
        mp4_bytes: bytes | None,
        mode: DescriptionMode,
    ) -> str:
        captured["frame_bytes"] = frame_bytes
        captured["mp4_bytes"] = mp4_bytes
        captured["mode"] = mode
        return "Over the 5s clip, the individual enters from the left and raises a handgun."

    set_describer_callable(fake_describer)
    result = await _run_describe_node(extracted)

    assert captured["mode"] == "frame_and_clip"
    assert captured["frame_bytes"][:2] == b"\xff\xd8"
    assert captured["mp4_bytes"] is not None
    assert len(captured["mp4_bytes"]) == synthetic_mp4_path.stat().st_size
    assert result.description_mode == "frame_and_clip"
    assert "raises a handgun" in result.description


@pytest.mark.asyncio
async def test_describe_detection_node_disabled_skips_describer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    monkeypatch.setenv("DESCRIPTION_MODE", "disabled")
    extracted = await _make_extracted_evidence(tmp_path, synthetic_mp4_path)

    called = False

    async def should_not_be_called(ev, frame_bytes, mp4_bytes, mode):
        nonlocal called
        called = True
        return "unexpected"

    set_describer_callable(should_not_be_called)
    result = await _run_describe_node(extracted)

    assert called is False
    assert result.description_mode == "disabled"
    assert result.description == extracted.detection.summary


@pytest.mark.asyncio
async def test_describe_detection_node_fails_open_on_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    monkeypatch.setenv("DESCRIPTION_MODE", "frame_and_clip")
    extracted = await _make_extracted_evidence(tmp_path, synthetic_mp4_path)

    async def failing_describer(ev, frame_bytes, mp4_bytes, mode):
        raise RuntimeError("Simulated Gemini 503 outage")

    set_describer_callable(failing_describer)
    result = await _run_describe_node(extracted)

    assert result.description_mode == "fallback"
    assert result.description == extracted.detection.summary


@pytest.mark.asyncio
async def test_describe_detection_with_gemini_sends_expected_parts_and_model(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    monkeypatch.setenv("MOCK_INFERENCE", "false")
    monkeypatch.setenv("DETECTOR_MODEL", "gemini-helium")
    monkeypatch.setenv("DESCRIPTION_MODEL", "gemini-pro-custom")

    extracted = await _make_extracted_evidence(tmp_path, synthetic_mp4_path)
    frame_bytes = Path(extracted.frame_path).read_bytes()
    mp4_bytes = synthetic_mp4_path.read_bytes()

    calls: list[dict[str, Any]] = []

    class _FakeModels:
        async def generate_content(self, *, model: str, contents: list[Any], config: Any):
            calls.append({"model": model, "contents": contents, "config": config})
            return SimpleNamespace(
                parsed=SceneDescriptionResponse(
                    scene_description="Individual near reception holding a compact handgun.",
                    false_positive_notes="Lighting glare on object; verify grip shape in clip.",
                ),
                text="",
            )

    fake_client = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels()))
    monkeypatch.setattr("app.describer._get_genai_client", lambda: fake_client)

    # 1. frame_only -> 2 contents: [jpeg Part, prompt str]
    desc_frame = await describe_detection_with_gemini(
        extracted, frame_bytes, None, "frame_only"
    )
    assert len(calls) == 1
    assert calls[0]["model"] == "gemini-pro-custom"
    assert len(calls[0]["contents"]) == 2
    assert calls[0]["contents"][0].inline_data.mime_type == "image/jpeg"
    assert isinstance(calls[0]["contents"][1], str)
    assert "Individual near reception holding a compact handgun." in desc_frame
    assert "Reviewer caveats: Lighting glare on object" in desc_frame

    # 2. frame_and_clip -> 3 contents: [jpeg Part, mp4 Part, prompt str]
    desc_both = await describe_detection_with_gemini(
        extracted, frame_bytes, mp4_bytes, "frame_and_clip"
    )
    assert len(calls) == 2
    assert len(calls[1]["contents"]) == 3
    assert calls[1]["contents"][0].inline_data.mime_type == "image/jpeg"
    assert calls[1]["contents"][1].inline_data.mime_type == "video/mp4"
    assert isinstance(calls[1]["contents"][2], str)
    assert "BOTH the extracted JPEG evidence frame" in calls[1]["contents"][2]
    assert "Individual near reception holding a compact handgun." in desc_both
