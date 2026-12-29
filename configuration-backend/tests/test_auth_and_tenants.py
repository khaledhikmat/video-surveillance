"""Tests for health, SQLite pragmas, X-API-Key auth, seed data, and strict multi-tenancy."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text


def test_health_and_sqlite_pragmas(client: TestClient, app: FastAPI) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"

    with app.state.session_factory() as db:
        journal_mode = db.execute(text("PRAGMA journal_mode;")).scalar_one()
        foreign_keys = db.execute(text("PRAGMA foreign_keys;")).scalar_one()
    assert str(journal_mode).lower() == "wal"
    assert int(foreign_keys) == 1


def test_seed_data_builtins_and_demo_tenant(
    client: TestClient,
    internal_headers: dict[str, str],
    acme_headers: dict[str, str],
) -> None:
    # Built-in detectors
    det_resp = client.get("/api/v1/detectors?tenant_id=tenant-acme", headers=acme_headers)
    assert det_resp.status_code == 200
    detectors = {d["key"]: d for d in det_resp.json()}
    assert {"firearm", "fire", "crowd"}.issubset(detectors.keys())
    for key in ("firearm", "fire", "crowd"):
        assert detectors[key]["default_threshold"] == 0.70
        assert detectors[key]["abort_on_detect"] is True
        assert detectors[key]["tenant_id"] is None
        assert len(detectors[key]["prompt_instructions"]) > 50

    # Demo tenant Acme Corp
    tenant_resp = client.get("/api/v1/tenants/tenant-acme", headers=acme_headers)
    assert tenant_resp.status_code == 200
    tenant = tenant_resp.json()
    assert tenant["name"] == "Acme Corp"
    assert tenant["slug"] == "acme-corp"
    assert tenant["api_key"] == "acme-dev-api-key"
    assert tenant["notification_emails"] == ["security@acme.example.com"]

    # Seeded sample webhook
    wh_resp = client.get("/api/v1/tenants/tenant-acme/webhooks", headers=internal_headers)
    assert wh_resp.status_code == 200
    webhooks = wh_resp.json()
    assert len(webhooks) == 1
    assert webhooks[0]["url"] == "http://localhost:8090/webhook"


def test_api_key_auth_enforcement(client: TestClient, acme_headers: dict[str, str]) -> None:
    # Missing key -> 401
    assert client.get("/api/v1/tenants").status_code == 401
    # Invalid key -> 401
    assert client.get("/api/v1/tenants", headers={"X-API-Key": "bogus-key"}).status_code == 401
    # Tenant key cannot create another tenant -> 403
    resp = client.post(
        "/api/v1/tenants",
        headers=acme_headers,
        json={"name": "Rogue", "slug": "rogue"},
    )
    assert resp.status_code == 403


def test_strict_multi_tenant_isolation(
    client: TestClient,
    internal_headers: dict[str, str],
    acme_headers: dict[str, str],
    second_tenant: dict,
) -> None:
    globex_headers = {"X-API-Key": second_tenant["api_key"]}

    # Tenant listing is scoped to own tenant for tenant keys, full for internal
    acme_list = client.get("/api/v1/tenants", headers=acme_headers).json()
    assert [t["id"] for t in acme_list] == ["tenant-acme"]
    internal_list = client.get("/api/v1/tenants", headers=internal_headers).json()
    assert len(internal_list) == 2

    # Create appliance, camera, webhook, detection in Acme
    app_resp = client.post(
        "/api/v1/tenants/tenant-acme/appliances",
        headers=acme_headers,
        json={"name": "Acme Worker", "role": "worker"},
    )
    assert app_resp.status_code == 201
    appliance_id = app_resp.json()["id"]

    cam_resp = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={
            "name": "Acme Lobby",
            "rtsp_url": "rtsp://acme.local/lobby",
            "appliance_id": appliance_id,
            "detector_keys": ["firearm"],
        },
    )
    assert cam_resp.status_code == 201
    camera_id = cam_resp.json()["id"]

    wh_resp = client.post(
        "/api/v1/tenants/tenant-acme/webhooks",
        headers=acme_headers,
        json={"name": "Acme Hook", "url": "http://example.com/hook", "secret": "s"},
    )
    assert wh_resp.status_code == 201
    webhook_id = wh_resp.json()["id"]

    det_resp = client.post(
        "/api/v1/detections",
        headers=internal_headers,
        json={
            "tenant_id": "tenant-acme",
            "camera_id": camera_id,
            "appliance_id": appliance_id,
            "detector_key": "firearm",
            "confidence": 0.91,
        },
    )
    assert det_resp.status_code == 201
    detection_id = det_resp.json()["id"]

    # Globex key must be forbidden (403) on every Acme endpoint
    assert client.get("/api/v1/tenants/tenant-acme", headers=globex_headers).status_code == 403
    assert client.get("/api/v1/tenants/tenant-acme/summary", headers=globex_headers).status_code == 403
    assert client.get("/api/v1/tenants/tenant-acme/appliances", headers=globex_headers).status_code == 403
    assert client.get(f"/api/v1/appliances/{appliance_id}/config", headers=globex_headers).status_code == 403
    assert client.patch(
        f"/api/v1/appliances/{appliance_id}",
        headers=globex_headers,
        json={"name": "Hijacked"},
    ).status_code == 403
    assert client.get("/api/v1/tenants/tenant-acme/cameras", headers=globex_headers).status_code == 403
    assert client.get(f"/api/v1/cameras/{camera_id}", headers=globex_headers).status_code == 403
    assert client.get(
        f"/api/v1/cameras/{camera_id}/inference-config", headers=globex_headers
    ).status_code == 403
    assert client.post(
        f"/api/v1/cameras/{camera_id}/pause",
        headers=globex_headers,
        json={"duration_minutes": 10},
    ).status_code == 403
    assert client.patch(
        f"/api/v1/webhooks/{webhook_id}",
        headers=globex_headers,
        json={"name": "Hijacked"},
    ).status_code == 403
    assert client.get(f"/api/v1/detections/{detection_id}", headers=globex_headers).status_code == 403
    assert client.get(
        "/api/v1/tenants/tenant-acme/notifications", headers=globex_headers
    ).status_code == 403

    # X-Tenant-Id header mismatch -> 403
    bad_hdr = {**acme_headers, "X-Tenant-Id": "tenant-globex"}
    assert client.get("/api/v1/tenants/tenant-acme", headers=bad_hdr).status_code == 403

    # Cross-tenant appliance assignment -> 403
    cross_cam = client.post(
        "/api/v1/tenants/tenant-globex/cameras",
        headers=internal_headers,
        json={
            "name": "Cross Cam",
            "rtsp_url": "rtsp://globex.local/c1",
            "appliance_id": appliance_id,
        },
    )
    assert cross_cam.status_code == 403


def test_tenant_crud_and_summary(
    client: TestClient,
    internal_headers: dict[str, str],
    acme_headers: dict[str, str],
) -> None:
    # Patch Acme
    patch_resp = client.patch(
        "/api/v1/tenants/tenant-acme",
        headers=acme_headers,
        json={"notification_emails": ["ops@acme.example.com", "soc@acme.example.com"]},
    )
    assert patch_resp.status_code == 200
    assert len(patch_resp.json()["notification_emails"]) == 2

    # Populate resources for summary
    app1 = client.post(
        "/api/v1/tenants/tenant-acme/appliances",
        headers=acme_headers,
        json={"name": "W1", "role": "worker"},
    ).json()
    app2 = client.post(
        "/api/v1/tenants/tenant-acme/appliances",
        headers=acme_headers,
        json={"name": "W2", "role": "worker"},
    ).json()
    client.patch(
        f"/api/v1/appliances/{app2['id']}",
        headers=acme_headers,
        json={"status": "offline"},
    )

    cam_online = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={"name": "C1", "rtsp_url": "rtsp://x/1", "appliance_id": app1["id"]},
    ).json()
    cam_paused = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={"name": "C2", "rtsp_url": "rtsp://x/2", "appliance_id": app1["id"]},
    ).json()
    client.post(
        f"/api/v1/cameras/{cam_paused['id']}/pause",
        headers=acme_headers,
        json={"duration_minutes": 30},
    )
    cam_fail = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={"name": "C3", "rtsp_url": "rtsp://x/3", "appliance_id": app1["id"]},
    ).json()
    client.post(
        f"/api/v1/appliances/{app1['id']}/heartbeat",
        headers=acme_headers,
        json={
            "tenant_id": "tenant-acme",
            "camera_statuses": [
                {
                    "camera_id": cam_fail["id"],
                    "status": "failing",
                    "consecutive_failures": 3,
                    "last_error": "RTSP 503",
                }
            ],
        },
    )
    client.post(
        "/api/v1/detections",
        headers=internal_headers,
        json={
            "tenant_id": "tenant-acme",
            "camera_id": cam_online["id"],
            "detector_key": "fire",
            "confidence": 0.85,
        },
    )

    summary = client.get("/api/v1/tenants/tenant-acme/summary", headers=acme_headers).json()
    assert summary == {
        "appliances_total": 2,
        "appliances_online": 1,
        "appliances_offline": 1,
        "cameras_total": 3,
        "cameras_online": 1,
        "cameras_failing": 1,
        "cameras_paused": 1,
        "pending_reviews": 1,
        "confirmed_alerts": 0,
        "dismissed_alerts": 0,
        "unread_notifications": 2,  # 1 camera_failure + 1 detection_pending
    }
