"""Unit tests for ParallelEarlyAbortDetectorNode and mock/detector behavior."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from google.adk.apps import App
from google.adk.runners import InMemoryRunner
from google.adk.workflow import START, Workflow, node
from google.genai import types

from app.detectors import ParallelEarlyAbortDetectorNode, analyze_clip_mock
from app.schemas import DetectorResult, DetectorSpec, ParallelDetectionOutput, ResolvedInferenceContext


def _make_context(clip_path: Path, detectors: list[DetectorSpec]) -> ResolvedInferenceContext:
    return ResolvedInferenceContext(
        tenant_id="tenant-acme",
        camera_id="cam-lobby",
        camera_name="Lobby North",
        appliance_id="app-worker-1",
        clip_path=str(clip_path),
        clip_filename=clip_path.name,
        captured_at="2026-12-27T18:00:00Z",
        detectors=detectors,
    )


@pytest.mark.asyncio
async def test_parallel_early_abort_cancels_slower_detectors(synthetic_mp4_path: Path):
    """Proves detectors launch in parallel and first confirmed hit immediately cancels remaining tasks."""
    started: dict[str, float] = {}
    cancelled: list[str] = []
    all_started = asyncio.Event()

    async def fake_detector(
        spec: DetectorSpec,
        mp4_bytes: bytes,
        ctx: ResolvedInferenceContext,
    ) -> DetectorResult:
        assert len(mp4_bytes) > 0
        started[spec.key] = time.monotonic()
        if len(started) == 3:
            all_started.set()

        if spec.key == "firearm":
            # Wait briefly so all 3 tasks are provably running concurrently before firing
            await asyncio.wait_for(all_started.wait(), timeout=1.0)
            await asyncio.sleep(0.03)
            return DetectorResult(
                detector_key="firearm",
                detected=True,
                confidence=0.94,
                timestamp_sec=1.8,
                bounding_box=[120, 200, 700, 620],
                summary="Handgun visible near lobby door.",
            )

        # Slower detectors should be cancelled immediately when firearm hits
        try:
            await asyncio.sleep(10.0)
            return DetectorResult(
                detector_key=spec.key,
                detected=False,
                confidence=0.05,
                summary="No threat.",
            )
        except asyncio.CancelledError:
            cancelled.append(spec.key)
            raise

    specs = [
        DetectorSpec(key="firearm", display_name="Firearm", threshold=0.70),
        DetectorSpec(key="fire", display_name="Fire", threshold=0.70),
        DetectorSpec(key="crowd", display_name="Crowd", threshold=0.70),
    ]
    resolved_ctx = _make_context(synthetic_mp4_path, specs)

    @node(name="seed_input")
    async def seed_input(ctx, node_input):
        return resolved_ctx.model_dump()

    detect_node = ParallelEarlyAbortDetectorNode(
        name="parallel_detect_test",
        detector_fn=fake_detector,
    )
    wf = Workflow(
        name="test_parallel_abort",
        edges=[(START, seed_input), (seed_input, detect_node)],
    )
    runner = InMemoryRunner(app=App(name="test_app", root_agent=wf))
    await runner.session_service.create_session(
        app_name="test_app", user_id="u1", session_id="s1"
    )

    t0 = time.monotonic()
    outputs: list[dict] = []
    routes: list[str] = []
    async for ev in runner.run_async(
        user_id="u1",
        session_id="s1",
        new_message=types.Content(role="user", parts=[types.Part.from_text(text="go")]),
    ):
        if isinstance(ev.output, dict) and "triggered" in ev.output:
            outputs.append(ev.output)
        if ev.actions and ev.actions.route:
            routes.append(str(ev.actions.route))
    elapsed = time.monotonic() - t0

    assert len(started) == 3, "All 3 detectors must start concurrently"
    assert elapsed < 2.0, f"Expected early abort well under 2s, took {elapsed:.2f}s"
    assert set(cancelled) == {"fire", "crowd"}, f"Expected fire & crowd cancelled, got {cancelled}"
    assert outputs, "Expected ParallelDetectionOutput event"

    result = ParallelDetectionOutput.model_validate(outputs[-1])
    assert result.triggered is True
    assert result.aborted_early is True
    assert result.winning_detection is not None
    assert result.winning_detection.detector_key == "firearm"
    assert result.winning_detection.confidence == pytest.approx(0.94)
    assert set(result.cancelled_detectors) == {"fire", "crowd"}
    assert "detected" in routes


@pytest.mark.asyncio
async def test_parallel_below_threshold_and_clear_completes_all(synthetic_mp4_path: Path):
    """Detections below confidence threshold do NOT abort; all detectors finish with route='clear'."""
    completed: list[str] = []

    async def fake_detector(
        spec: DetectorSpec,
        mp4_bytes: bytes,
        ctx: ResolvedInferenceContext,
    ) -> DetectorResult:
        await asyncio.sleep(0.02)
        completed.append(spec.key)
        if spec.key == "firearm":
            # detected=True but below threshold 0.70
            return DetectorResult(
                detector_key="firearm",
                detected=True,
                confidence=0.42,
                timestamp_sec=2.0,
                summary="Low-confidence ambiguous object.",
            )
        return DetectorResult(
            detector_key=spec.key,
            detected=False,
            confidence=0.08,
            summary="Clear.",
        )

    specs = [
        DetectorSpec(key="firearm", threshold=0.70),
        DetectorSpec(key="fire", threshold=0.70),
        DetectorSpec(key="crowd", threshold=0.70),
    ]
    resolved_ctx = _make_context(synthetic_mp4_path, specs)

    @node(name="seed_input")
    async def seed_input(ctx, node_input):
        return resolved_ctx.model_dump()

    detect_node = ParallelEarlyAbortDetectorNode(
        name="parallel_detect_clear",
        detector_fn=fake_detector,
    )
    wf = Workflow(
        name="test_parallel_clear",
        edges=[(START, seed_input), (seed_input, detect_node)],
    )
    runner = InMemoryRunner(app=App(name="test_app", root_agent=wf))
    await runner.session_service.create_session(
        app_name="test_app", user_id="u1", session_id="s2"
    )

    outputs: list[dict] = []
    routes: list[str] = []
    async for ev in runner.run_async(
        user_id="u1",
        session_id="s2",
        new_message=types.Content(role="user", parts=[types.Part.from_text(text="go")]),
    ):
        if isinstance(ev.output, dict) and "triggered" in ev.output:
            outputs.append(ev.output)
        if ev.actions and ev.actions.route:
            routes.append(str(ev.actions.route))

    assert set(completed) == {"firearm", "fire", "crowd"}
    result = ParallelDetectionOutput.model_validate(outputs[-1])
    assert result.triggered is False
    assert result.aborted_early is False
    assert result.winning_detection is None
    assert result.cancelled_detectors == []
    assert len(result.all_results) == 3
    assert "clear" in routes


@pytest.mark.asyncio
async def test_mock_inference_mode_deterministic(monkeypatch: pytest.MonkeyPatch, synthetic_mp4_path: Path):
    """MOCK_INFERENCE matches clip filename or MOCK_TRIGGER_DETECTOR deterministically."""
    monkeypatch.setenv("MOCK_INFERENCE", "true")
    monkeypatch.delenv("MOCK_TRIGGER_DETECTOR", raising=False)

    firearm_spec = DetectorSpec(key="firearm", display_name="Firearm", threshold=0.70)
    fire_spec = DetectorSpec(key="fire", display_name="Fire", threshold=0.70)
    ctx = _make_context(synthetic_mp4_path, [firearm_spec, fire_spec])

    # synthetic_5s_firearm.mp4 contains "firearm"
    res_hit = await analyze_clip_mock(firearm_spec, b"fake-bytes", ctx)
    res_miss = await analyze_clip_mock(fire_spec, b"fake-bytes", ctx)

    assert res_hit.detected is True
    assert res_hit.confidence >= 0.70
    assert res_hit.bounding_box is not None
    assert res_miss.detected is False
    assert res_miss.confidence < 0.70


@pytest.mark.asyncio
async def test_no_abort_mode_collects_all_positive_detections_and_picks_highest_confidence(
    monkeypatch: pytest.MonkeyPatch,
    synthetic_mp4_path: Path,
):
    """DETECTION_EXECUTION_MODE=no_abort runs every detector to completion and orders matches by confidence."""
    monkeypatch.setenv("DETECTION_EXECUTION_MODE", "no_abort")
    completed: list[str] = []

    async def fake_detector(
        spec: DetectorSpec,
        mp4_bytes: bytes,
        ctx: ResolvedInferenceContext,
    ) -> DetectorResult:
        if spec.key == "crowd":
            await asyncio.sleep(0.01)
            completed.append("crowd")
            return DetectorResult(
                detector_key="crowd",
                detected=True,
                confidence=0.81,
                timestamp_sec=1.0,
                summary="Dense crowd near entrance.",
            )
        if spec.key == "fire":
            await asyncio.sleep(0.05)
            completed.append("fire")
            return DetectorResult(
                detector_key="fire",
                detected=True,
                confidence=0.95,
                timestamp_sec=2.5,
                summary="Open flames visible on left.",
            )
        await asyncio.sleep(0.08)
        completed.append("firearm")
        return DetectorResult(
            detector_key="firearm",
            detected=False,
            confidence=0.04,
            summary="No firearm visible.",
        )

    specs = [
        DetectorSpec(key="firearm", threshold=0.70, abort_on_detect=True),
        DetectorSpec(key="fire", threshold=0.70, abort_on_detect=True),
        DetectorSpec(key="crowd", threshold=0.70, abort_on_detect=True),
    ]
    resolved_ctx = _make_context(synthetic_mp4_path, specs)

    @node(name="seed_no_abort")
    async def seed_input(ctx, node_input):
        return resolved_ctx.model_dump()

    detect_node = ParallelEarlyAbortDetectorNode(
        name="parallel_detect_no_abort",
        detector_fn=fake_detector,
    )
    wf = Workflow(
        name="test_no_abort",
        edges=[(START, seed_input), (seed_input, detect_node)],
    )
    runner = InMemoryRunner(app=App(name="test_app", root_agent=wf))
    await runner.session_service.create_session(app_name="test_app", user_id="u1", session_id="s-no-abort")

    outputs: list[dict] = []
    async for ev in runner.run_async(
        user_id="u1",
        session_id="s-no-abort",
        new_message=types.Content(role="user", parts=[types.Part.from_text(text="go")]),
    ):
        if isinstance(ev.output, dict) and "triggered" in ev.output:
            outputs.append(ev.output)

    assert set(completed) == {"crowd", "fire", "firearm"}
    result = ParallelDetectionOutput.model_validate(outputs[-1])
    assert result.triggered is True
    assert result.aborted_early is False
    assert result.execution_mode == "no_abort"
    assert result.cancelled_detectors == []
    assert result.winning_detection is not None
    assert result.winning_detection.detector_key == "fire"
    assert result.winning_detection.confidence == pytest.approx(0.95)
    assert [d.detector_key for d in result.matched_detections] == ["fire", "crowd"]


@pytest.mark.asyncio
async def test_respect_detector_mode_honors_per_detector_abort_flag(
    monkeypatch: pytest.MonkeyPatch,
    synthetic_mp4_path: Path,
):
    """respect_detector lets abort_on_detect=False keep siblings running, then aborts when abort_on_detect=True hits."""
    monkeypatch.setenv("DETECTION_EXECUTION_MODE", "respect_detector")
    cancelled: list[str] = []

    async def fake_detector(
        spec: DetectorSpec,
        mp4_bytes: bytes,
        ctx: ResolvedInferenceContext,
    ) -> DetectorResult:
        if spec.key == "crowd":
            await asyncio.sleep(0.01)
            return DetectorResult(
                detector_key="crowd",
                detected=True,
                confidence=0.80,
                timestamp_sec=1.2,
                summary="Crowd gathering.",
            )
        if spec.key == "fire":
            await asyncio.sleep(0.05)
            return DetectorResult(
                detector_key="fire",
                detected=True,
                confidence=0.92,
                timestamp_sec=2.1,
                summary="Active flames.",
            )
        try:
            await asyncio.sleep(10.0)
            return DetectorResult(detector_key="firearm", detected=False, confidence=0.01)
        except asyncio.CancelledError:
            cancelled.append("firearm")
            raise

    specs = [
        DetectorSpec(key="crowd", threshold=0.70, abort_on_detect=False),
        DetectorSpec(key="fire", threshold=0.70, abort_on_detect=True),
        DetectorSpec(key="firearm", threshold=0.70, abort_on_detect=True),
    ]
    resolved_ctx = _make_context(synthetic_mp4_path, specs)

    @node(name="seed_respect")
    async def seed_input(ctx, node_input):
        return resolved_ctx.model_dump()

    detect_node = ParallelEarlyAbortDetectorNode(
        name="parallel_detect_respect",
        detector_fn=fake_detector,
    )
    wf = Workflow(
        name="test_respect_detector",
        edges=[(START, seed_input), (seed_input, detect_node)],
    )
    runner = InMemoryRunner(app=App(name="test_app", root_agent=wf))
    await runner.session_service.create_session(app_name="test_app", user_id="u1", session_id="s-respect")

    outputs: list[dict] = []
    async for ev in runner.run_async(
        user_id="u1",
        session_id="s-respect",
        new_message=types.Content(role="user", parts=[types.Part.from_text(text="go")]),
    ):
        if isinstance(ev.output, dict) and "triggered" in ev.output:
            outputs.append(ev.output)

    result = ParallelDetectionOutput.model_validate(outputs[-1])
    assert result.triggered is True
    assert result.aborted_early is True
    assert cancelled == ["firearm"]
    assert result.cancelled_detectors == ["firearm"]
    assert result.winning_detection is not None
    assert result.winning_detection.detector_key == "fire"
    assert [d.detector_key for d in result.matched_detections] == ["fire", "crowd"]


@pytest.mark.asyncio
async def test_abort_on_first_mode_overrides_detector_abort_flag(
    monkeypatch: pytest.MonkeyPatch,
    synthetic_mp4_path: Path,
):
    """abort_on_first cancels remaining tasks on the first hit even if spec.abort_on_detect=False."""
    monkeypatch.setenv("DETECTION_EXECUTION_MODE", "abort_on_first")
    cancelled: list[str] = []

    async def fake_detector(
        spec: DetectorSpec,
        mp4_bytes: bytes,
        ctx: ResolvedInferenceContext,
    ) -> DetectorResult:
        if spec.key == "crowd":
            await asyncio.sleep(0.02)
            return DetectorResult(
                detector_key="crowd",
                detected=True,
                confidence=0.88,
                timestamp_sec=1.0,
                summary="Dense crowd.",
            )
        try:
            await asyncio.sleep(10.0)
            return DetectorResult(detector_key=spec.key, detected=False, confidence=0.01)
        except asyncio.CancelledError:
            cancelled.append(spec.key)
            raise

    specs = [
        DetectorSpec(key="crowd", threshold=0.70, abort_on_detect=False),
        DetectorSpec(key="fire", threshold=0.70, abort_on_detect=False),
    ]
    resolved_ctx = _make_context(synthetic_mp4_path, specs)

    @node(name="seed_strict")
    async def seed_input(ctx, node_input):
        return resolved_ctx.model_dump()

    detect_node = ParallelEarlyAbortDetectorNode(
        name="parallel_detect_strict",
        detector_fn=fake_detector,
    )
    wf = Workflow(
        name="test_abort_first",
        edges=[(START, seed_input), (seed_input, detect_node)],
    )
    runner = InMemoryRunner(app=App(name="test_app", root_agent=wf))
    await runner.session_service.create_session(app_name="test_app", user_id="u1", session_id="s-strict")

    outputs: list[dict] = []
    async for ev in runner.run_async(
        user_id="u1",
        session_id="s-strict",
        new_message=types.Content(role="user", parts=[types.Part.from_text(text="go")]),
    ):
        if isinstance(ev.output, dict) and "triggered" in ev.output:
            outputs.append(ev.output)

    result = ParallelDetectionOutput.model_validate(outputs[-1])
    assert result.triggered is True
    assert result.aborted_early is True
    assert result.execution_mode == "abort_on_first"
    assert cancelled == ["fire"]
    assert [d.detector_key for d in result.matched_detections] == ["crowd"]
