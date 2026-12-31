"""Tests for detections, HITL review proxy, webhook HMAC test, and delivery audit trail."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_webhook_hmac_test_and_filtering(
    client: TestClient,
    app: FastAPI,
    acme_headers: dict[str, str],
) -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = request.content
        return httpx.Response(200, json={"received": True})

    app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    wh = client.post(
        "/api/v1/tenants/tenant-acme/webhooks",
        headers=acme_headers,
        json={
            "name": "Fire Pager",
            "url": "http://mock-receiver.local/alert",
            "secret": "super-secret-key",
            "detector_keys": ["fire"],
            "headers_json": {"X-Custom": "yes"},
        },
    ).json()

    # Filter by detector_key
    fire_hooks = client.get(
        "/api/v1/tenants/tenant-acme/webhooks?detector_key=fire&enabled_only=true",
        headers=acme_headers,
    ).json()
    assert len(fire_hooks) == 2  # seeded catch-all + Fire Pager

    crowd_hooks = client.get(
        "/api/v1/tenants/tenant-acme/webhooks?detector_key=crowd&enabled_only=true",
        headers=acme_headers,
    ).json()
    assert len(crowd_hooks) == 1  # only seeded catch-all

    # Send signed test POST
    res = client.post(f"/api/v1/webhooks/{wh['id']}/test", headers=acme_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["success"] is True
    assert body["http_status"] == 200

    expected_sig = (
        "sha256="
        + hmac.new(b"super-secret-key", captured["body"], hashlib.sha256).hexdigest()
    )
    assert captured["headers"]["x-videodetector-signature"] == expected_sig
    assert captured["headers"]["x-custom"] == "yes"
    assert json.loads(captured["body"])["event"] == "webhook.test"


def test_detection_review_proxies_to_inference_and_records_deliveries(
    client: TestClient,
    app: FastAPI,
    internal_headers: dict[str, str],
    acme_headers: dict[str, str],
) -> None:
    cam = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={"name": "Lobby North", "location": "Building A Lobby", "rtsp_url": "rtsp://lobby/north"},
    ).json()

    inf_cfg = client.get(
        f"/api/v1/cameras/{cam['id']}/inference-config",
        headers=internal_headers,
    )
    assert inf_cfg.status_code == 200
    assert inf_cfg.json()["camera_location"] == "Building A Lobby"

    det = client.post(
        "/api/v1/detections",
        headers=internal_headers,
        json={
            "id": "det-001",
            "tenant_id": "tenant-acme",
            "camera_id": cam["id"],
            "detector_key": "firearm",
            "confidence": 0.94,
            "timestamp_sec": 2.3,
            "bounding_box_json": [100, 200, 400, 500],
            "summary": "Person holding handgun near turnstile",
            "description": "Individual in dark jacket holding a handgun near the Building A turnstile.",
            "frame_url": "/api/v1/evidence/det-001.jpg",
            "clip_url": "/api/v1/evidence/det-001.mp4",
            "adk_session_id": "sess-123",
            "adk_invocation_id": "inv-456",
            "interrupt_id": "review_det-001",
        },
    )
    assert det.status_code == 201
    assert det.json()["status"] == "pending_review"
    assert det.json()["description"] == (
        "Individual in dark jacket holding a handgun near the Building A turnstile."
    )

    # Verify detection_pending notification created
    notifs = client.get("/api/v1/tenants/tenant-acme/notifications", headers=acme_headers).json()
    assert any(
        n["category"] == "detection_pending" and n["resource_id"] == "det-001" for n in notifs
    )

    # Mock inference-backend review resume endpoint
    resume_calls: list[dict] = []

    def inference_handler(request: httpx.Request) -> httpx.Response:
        resume_calls.append(
            {
                "url": str(request.url),
                "api_key": request.headers.get("x-api-key"),
                "json": json.loads(request.content),
            }
        )
        return httpx.Response(200, json={"status": "confirmed", "deliveries": []})

    app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(inference_handler))

    # Human confirms detection
    review_resp = client.post(
        "/api/v1/detections/det-001/review",
        headers=acme_headers,
        json={
            "decision": "confirmed",
            "reviewer": "analyst@acme.example.com",
            "notes": "Verified weapon on camera",
        },
    )
    assert review_resp.status_code == 200
    reviewed = review_resp.json()
    assert reviewed["status"] == "confirmed"
    assert reviewed["reviewed_by"] == "analyst@acme.example.com"
    assert reviewed["review_notes"] == "Verified weapon on camera"
    assert reviewed["reviewed_at"] is not None
    assert reviewed["inference_resume_status"] == "resumed"

    assert len(resume_calls) == 1
    assert resume_calls[0]["url"] == "http://inference.test:8000/api/v1/reviews/det-001/decision"
    assert resume_calls[0]["api_key"] == "test-internal-key"
    assert resume_calls[0]["json"] == {
        "approved": True,
        "reviewer": "analyst@acme.example.com",
        "notes": "Verified weapon on camera",
        "adk_session_id": "sess-123",
        "adk_invocation_id": "inv-456",
        "interrupt_id": "review_det-001",
    }

    # Reviewing again -> 409 Conflict
    dup_review = client.post(
        "/api/v1/detections/det-001/review",
        headers=acme_headers,
        json={"decision": "dismissed", "reviewer": "analyst@acme.example.com"},
    )
    assert dup_review.status_code == 409

    # Record webhook delivery audit from inference-backend
    webhooks = client.get("/api/v1/tenants/tenant-acme/webhooks", headers=acme_headers).json()
    wh_id = webhooks[0]["id"]
    deliv = client.post(
        "/api/v1/detections/det-001/webhook-deliveries",
        headers=internal_headers,
        json={
            "webhook_id": wh_id,
            "status": "success",
            "http_status": 200,
            "attempts": 1,
            "response_snippet": '{"ok": true}',
            "payload_json": {"event": "detection.confirmed", "detection_id": "det-001"},
        },
    )
    assert deliv.status_code == 201

    # Deliveries available both via dedicated endpoint and embedded in GET /detections/{id}
    deliv_list = client.get("/api/v1/detections/det-001/deliveries", headers=acme_headers).json()
    assert len(deliv_list) == 1
    assert deliv_list[0]["http_status"] == 200

    det_get = client.get("/api/v1/detections/det-001", headers=acme_headers).json()
    assert len(det_get["deliveries"]) == 1
    assert det_get["camera_name"] == "Lobby North"
    assert det_get["description"] == (
        "Individual in dark jacket holding a handgun near the Building A turnstile."
    )


def test_review_gracefully_handles_unreachable_inference_backend(
    client: TestClient,
    app: FastAPI,
    internal_headers: dict[str, str],
    acme_headers: dict[str, str],
) -> None:
    cam = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={"name": "Exit Cam", "rtsp_url": "rtsp://exit/1"},
    ).json()
    det = client.post(
        "/api/v1/detections",
        headers=internal_headers,
        json={
            "tenant_id": "tenant-acme",
            "camera_id": cam["id"],
            "detector_key": "crowd",
            "confidence": 0.78,
        },
    ).json()

    def failing_transport(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused")

    app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(failing_transport))

    res = client.post(
        f"/api/v1/detections/{det['id']}/review",
        headers=acme_headers,
        json={"decision": "dismissed", "reviewer": "soc@acme.example.com", "notes": "False alarm"},
    )
    assert res.status_code == 200
    assert res.json()["status"] == "dismissed"
    assert res.json()["inference_resume_status"] == "unreachable"

    # Filtering detections by status works
    dismissed = client.get(
        "/api/v1/tenants/tenant-acme/detections?status=dismissed&detector_key=crowd",
        headers=acme_headers,
    ).json()
    assert len(dismissed) == 1
    assert dismissed[0]["id"] == det["id"]


def test_startup_adds_missing_description_column_to_legacy_db(tmp_path) -> None:
    """Verifies idempotent schema upgrade adds description column to pre-existing DBs."""
    from sqlalchemy import create_engine, inspect, text

    from app.config import Settings
    from app.main import create_app

    db_file = tmp_path / "legacy.db"
    db_url = f"sqlite:///{db_file}"
    legacy_engine = create_engine(db_url)
    with legacy_engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE detection_events (
                    id VARCHAR(64) PRIMARY KEY,
                    tenant_id VARCHAR(64) NOT NULL,
                    camera_id VARCHAR(64) NOT NULL,
                    appliance_id VARCHAR(64),
                    detector_key VARCHAR(100) NOT NULL,
                    confidence FLOAT NOT NULL,
                    timestamp_sec FLOAT,
                    bounding_box_json JSON,
                    summary TEXT NOT NULL DEFAULT '',
                    frame_url VARCHAR(1024),
                    clip_url VARCHAR(1024),
                    adk_session_id VARCHAR(128),
                    adk_invocation_id VARCHAR(128),
                    interrupt_id VARCHAR(128),
                    status VARCHAR(32) NOT NULL DEFAULT 'pending_review',
                    reviewed_by VARCHAR(200),
                    reviewed_at DATETIME,
                    review_notes TEXT,
                    created_at DATETIME NOT NULL
                )
                """
            )
        )
    legacy_engine.dispose()

    app = create_app(
        Settings(
            database_url=db_url,
            internal_service_api_key="test-key",
            seed_demo_data=True,
        )
    )
    with TestClient(app):
        cols = {c["name"] for c in inspect(app.state.engine).get_columns("detection_events")}
        assert "description" in cols
        assert "matched_detections_json" in cols


def test_co_detected_multi_detector_persistence_and_notification(
    client: TestClient,
    internal_headers: dict[str, str],
    acme_headers: dict[str, str],
) -> None:
    cam = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={"name": "South Plaza", "rtsp_url": "rtsp://plaza/south"},
    ).json()

    matched = [
        {"detector_key": "crowd", "detected": True, "confidence": 0.89, "timestamp_sec": 1.0, "summary": "Dense crowd."},
        {"detector_key": "fire", "detected": True, "confidence": 0.82, "timestamp_sec": 2.4, "summary": "Smoke plume."},
    ]
    res = client.post(
        "/api/v1/detections",
        headers=internal_headers,
        json={
            "id": "det-multi-1",
            "tenant_id": "tenant-acme",
            "camera_id": cam["id"],
            "detector_key": "crowd",
            "confidence": 0.89,
            "matched_detections_json": matched,
            "summary": "Dense crowd.",
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert len(body["matched_detections_json"]) == 2
    assert [m["detector_key"] for m in body["matched_detections_json"]] == ["crowd", "fire"]

    # Secondary co-detected "fire" escalates notification severity to critical and appears in title
    notifs = client.get("/api/v1/tenants/tenant-acme/notifications", headers=acme_headers).json()
    det_notif = next(n for n in notifs if n["resource_id"] == "det-multi-1")
    assert det_notif["severity"] == "critical"
    assert "+fire" in det_notif["title"]
    assert "Co-detected: fire" in det_notif["message"]
