"""Tests for camera lifecycle, pause/resume & expiry, detector attachments, and custom detectors."""

from __future__ import annotations

from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models import Camera, utcnow


def test_camera_pause_resume_and_expiry(
    client: TestClient,
    app: FastAPI,
    acme_headers: dict[str, str],
) -> None:
    worker = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={"id": "app-cam-1", "tenant_id": "tenant-acme", "name": "Cam Worker"},
    ).json()

    cam = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={
            "name": "Vault Door",
            "rtsp_url": "rtsp://vault/1",
            "appliance_id": worker["id"],
            "detector_keys": ["firearm"],
        },
    ).json()

    # Disable & re-enable
    dis = client.post(f"/api/v1/cameras/{cam['id']}/disable", headers=acme_headers).json()
    assert dis["enabled"] is False
    en = client.post(f"/api/v1/cameras/{cam['id']}/enable", headers=acme_headers).json()
    assert en["enabled"] is True

    # Pause by duration_minutes
    paused = client.post(
        f"/api/v1/cameras/{cam['id']}/pause",
        headers=acme_headers,
        json={"duration_minutes": 15},
    )
    assert paused.status_code == 200
    assert paused.json()["is_paused"] is True
    assert paused.json()["status"] == "paused"

    inf_cfg = client.get(
        f"/api/v1/cameras/{cam['id']}/inference-config", headers=acme_headers
    ).json()
    assert inf_cfg["is_paused"] is True
    assert inf_cfg["paused_until"] is not None

    # Resume immediately
    resumed = client.post(f"/api/v1/cameras/{cam['id']}/resume", headers=acme_headers).json()
    assert resumed["is_paused"] is False
    assert resumed["paused_until"] is None
    assert resumed["status"] == "online"

    # Pause again with paused_until, then expire in DB and verify auto-clear on read
    future_ts = (utcnow() + timedelta(minutes=20)).isoformat()
    paused2 = client.post(
        f"/api/v1/cameras/{cam['id']}/pause",
        headers=acme_headers,
        json={"paused_until": future_ts},
    )
    assert paused2.status_code == 200
    assert paused2.json()["is_paused"] is True

    with app.state.session_factory() as db:
        row = db.get(Camera, cam["id"])
        assert row is not None
        row.paused_until = utcnow() - timedelta(seconds=5)
        db.commit()

    # Inference config automatically expires the stale pause
    inf_after = client.get(
        f"/api/v1/cameras/{cam['id']}/inference-config", headers=acme_headers
    ).json()
    assert inf_after["is_paused"] is False
    assert inf_after["paused_until"] is None

    # Camera status restored to online
    cam_after = client.get(f"/api/v1/cameras/{cam['id']}", headers=acme_headers).json()
    assert cam_after["status"] == "online"
    assert cam_after["is_paused"] is False


def test_camera_detectors_and_custom_tenant_detector(
    client: TestClient,
    internal_headers: dict[str, str],
    acme_headers: dict[str, str],
    second_tenant: dict,
) -> None:
    # Tenant cannot create/edit global detector -> 403
    assert (
        client.post(
            "/api/v1/detectors",
            headers=acme_headers,
            json={
                "tenant_id": None,
                "key": "intrusion",
                "display_name": "Intrusion",
                "prompt_instructions": "Detect intrusion",
            },
        ).status_code
        == 403
    )

    # Tenant creates a custom tenant-scoped detector
    custom_resp = client.post(
        "/api/v1/detectors",
        headers=acme_headers,
        json={
            "tenant_id": "tenant-acme",
            "key": "hard_hat_missing",
            "display_name": "Missing Hard Hat",
            "description": "PPE compliance detector",
            "prompt_instructions": "Detect workers in the warehouse without safety helmets.",
            "default_threshold": 0.75,
            "abort_on_detect": False,
        },
    )
    assert custom_resp.status_code == 201
    custom_id = custom_resp.json()["id"]

    # Globex must NOT see Acme's custom detector
    globex_dets = client.get(
        "/api/v1/detectors?tenant_id=tenant-globex",
        headers={"X-API-Key": second_tenant["api_key"]},
    ).json()
    assert all(d["key"] != "hard_hat_missing" for d in globex_dets)

    # Create camera and attach built-in + custom detector with threshold override
    cam = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={"name": "Warehouse 1", "rtsp_url": "rtsp://wh/1"},
    ).json()

    put_resp = client.put(
        f"/api/v1/cameras/{cam['id']}/detectors",
        headers=acme_headers,
        json={
            "detectors": [
                {"detector_key": "fire", "threshold_override": 0.85},
                {
                    "detector_key": "hard_hat_missing",
                    "config_json": {"zone": "loading_bay"},
                },
            ]
        },
    )
    assert put_resp.status_code == 200
    attached = {d["detector_key"]: d for d in put_resp.json()["detectors"]}
    assert set(attached.keys()) == {"fire", "hard_hat_missing"}
    assert attached["fire"]["threshold"] == 0.85
    assert attached["hard_hat_missing"]["threshold"] == 0.75
    assert attached["hard_hat_missing"]["config_json"] == {"zone": "loading_bay"}

    # Verify /inference-config payload contract
    inf_cfg = client.get(
        f"/api/v1/cameras/{cam['id']}/inference-config", headers=internal_headers
    ).json()
    assert inf_cfg["tenant_id"] == "tenant-acme"
    assert inf_cfg["camera_id"] == cam["id"]
    assert inf_cfg["camera_name"] == "Warehouse 1"
    by_key = {d["key"]: d for d in inf_cfg["detectors"]}
    assert by_key["fire"]["threshold"] == 0.85
    assert by_key["fire"]["abort_on_detect"] is True
    assert by_key["hard_hat_missing"]["abort_on_detect"] is False

    # Update & delete custom detector
    patch_det = client.patch(
        f"/api/v1/detectors/{custom_id}",
        headers=acme_headers,
        json={"default_threshold": 0.80},
    )
    assert patch_det.status_code == 200
    assert patch_det.json()["default_threshold"] == 0.80

    del_det = client.delete(f"/api/v1/detectors/{custom_id}", headers=acme_headers)
    assert del_det.status_code == 200
