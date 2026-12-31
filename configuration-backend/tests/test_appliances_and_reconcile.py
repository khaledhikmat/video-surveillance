"""Tests for appliance registration, config ETag/304, heartbeat dedup, failover reconcile & discovery."""

from __future__ import annotations

from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models import Appliance, Notification, utcnow


def test_register_idempotent_and_config_etag_304(
    client: TestClient,
    acme_headers: dict[str, str],
) -> None:
    r1 = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={
            "id": "app-worker-1",
            "tenant_id": "tenant-acme",
            "name": "Worker 1",
            "role": "worker",
            "max_cameras": 40,
        },
    )
    assert r1.status_code == 200
    assert r1.json()["id"] == "app-worker-1"

    # Idempotent update
    r2 = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={
            "id": "app-worker-1",
            "tenant_id": "tenant-acme",
            "name": "Worker 1 Renamed",
            "role": "hybrid",
            "max_cameras": 35,
        },
    )
    assert r2.status_code == 200
    assert r2.json()["name"] == "Worker 1 Renamed"
    assert r2.json()["role"] == "hybrid"
    assert r2.json()["max_cameras"] == 35

    # Attach camera + detector
    cam = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={
            "name": "Gate Cam",
            "location": "Main Gate",
            "rtsp_url": "rtsp://cam.local/gate",
            "appliance_id": "app-worker-1",
            "detector_keys": ["firearm", "fire"],
        },
    ).json()

    cfg1 = client.get("/api/v1/appliances/app-worker-1/config", headers=acme_headers)
    assert cfg1.status_code == 200
    body = cfg1.json()
    assert len(body["revision"]) == 64
    assert body["appliance_id"] == "app-worker-1"
    assert body["tenant_id"] == "tenant-acme"
    assert len(body["cameras"]) == 1
    assert [d["key"] for d in body["cameras"][0]["detectors"]] == ["fire", "firearm"]

    # Matching If-None-Match -> 304
    cfg_304 = client.get(
        "/api/v1/appliances/app-worker-1/config",
        headers={**acme_headers, "If-None-Match": f'"{body["revision"]}"'},
    )
    assert cfg_304.status_code == 304

    # Mutate camera -> revision changes -> 200
    client.patch(
        f"/api/v1/cameras/{cam['id']}",
        headers=acme_headers,
        json={"motion_threshold": 0.05},
    )
    cfg2 = client.get(
        "/api/v1/appliances/app-worker-1/config",
        headers={**acme_headers, "If-None-Match": f'"{body["revision"]}"'},
    )
    assert cfg2.status_code == 200
    assert cfg2.json()["revision"] != body["revision"]


def test_heartbeat_failure_notification_deduplication(
    client: TestClient,
    app: FastAPI,
    acme_headers: dict[str, str],
) -> None:
    worker = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={"id": "app-hb-1", "tenant_id": "tenant-acme", "name": "HB Worker"},
    ).json()
    cam = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={"name": "Dock Cam", "rtsp_url": "rtsp://dock/1", "appliance_id": worker["id"]},
    ).json()

    hb_payload = {
        "tenant_id": "tenant-acme",
        "role": "worker",
        "camera_statuses": [
            {
                "camera_id": cam["id"],
                "status": "failing",
                "consecutive_failures": 2,
                "last_error": "Connection refused",
            }
        ],
    }

    # First failing heartbeat emits 1 notification
    res1 = client.post(
        f"/api/v1/appliances/{worker['id']}/heartbeat",
        headers=acme_headers,
        json=hb_payload,
    )
    assert res1.status_code == 200
    assert res1.json()["notifications_emitted"] == 1

    # Immediate second failing heartbeat within 5-min cooldown emits 0 notifications
    res2 = client.post(
        f"/api/v1/appliances/{worker['id']}/heartbeat",
        headers=acme_headers,
        json=hb_payload,
    )
    assert res2.status_code == 200
    assert res2.json()["notifications_emitted"] == 0

    notifs = client.get("/api/v1/tenants/tenant-acme/notifications", headers=acme_headers).json()
    assert len(notifs) == 1
    assert notifs[0]["category"] == "camera_failure"

    # Backdate the notification past 5 minutes -> next failing heartbeat emits again
    with app.state.session_factory() as db:
        n = db.get(Notification, notifs[0]["id"])
        assert n is not None
        n.created_at = utcnow() - timedelta(minutes=6)
        db.commit()

    res3 = client.post(
        f"/api/v1/appliances/{worker['id']}/heartbeat",
        headers=acme_headers,
        json=hb_payload,
    )
    assert res3.status_code == 200
    assert res3.json()["notifications_emitted"] == 1


def test_reconcile_appliance_failover_and_max_cameras_40(
    client: TestClient,
    app: FastAPI,
    acme_headers: dict[str, str],
) -> None:
    # Register 1 manager + 2 workers (worker-dead and worker-healthy with default max_cameras=40)
    mgr = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={
            "id": "app-mgr",
            "tenant_id": "tenant-acme",
            "name": "Manager",
            "role": "manager",
            "max_cameras": 0,
        },
    ).json()
    w_dead = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={
            "id": "app-w-dead",
            "tenant_id": "tenant-acme",
            "name": "Dead Worker",
            "role": "worker",
            "max_cameras": 40,
        },
    ).json()
    w_live = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={
            "id": "app-w-live",
            "tenant_id": "tenant-acme",
            "name": "Live Worker",
            "role": "worker",
            "max_cameras": 40,
        },
    ).json()

    # Put 38 cameras on w_live, 3 cameras on w_dead, 2 unassigned enabled, 1 unassigned disabled
    for i in range(38):
        r = client.post(
            "/api/v1/tenants/tenant-acme/cameras",
            headers=acme_headers,
            json={
                "name": f"Live-{i}",
                "rtsp_url": f"rtsp://live/{i}",
                "appliance_id": w_live["id"],
            },
        )
        assert r.status_code == 201

    dead_cam_ids = []
    for i in range(3):
        r = client.post(
            "/api/v1/tenants/tenant-acme/cameras",
            headers=acme_headers,
            json={
                "name": f"Dead-{i}",
                "rtsp_url": f"rtsp://dead/{i}",
                "appliance_id": w_dead["id"],
            },
        )
        assert r.status_code == 201
        dead_cam_ids.append(r.json()["id"])

    for i in range(2):
        r = client.post(
            "/api/v1/tenants/tenant-acme/cameras",
            headers=acme_headers,
            json={"name": f"Orphan-{i}", "rtsp_url": f"rtsp://orphan/{i}"},
        )
        assert r.status_code == 201

    disabled_orphan = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={
            "name": "Disabled Orphan",
            "rtsp_url": "rtsp://disabled/1",
            "enabled": False,
        },
    ).json()

    # Simulate w_dead timing out (60s old heartbeat > 30s timeout)
    with app.state.session_factory() as db:
        dead_row = db.get(Appliance, w_dead["id"])
        assert dead_row is not None
        dead_row.last_heartbeat_at = utcnow() - timedelta(seconds=60)
        db.commit()

    rec = client.post(f"/api/v1/appliances/{mgr['id']}/reconcile", headers=acme_headers)
    assert rec.status_code == 200
    data = rec.json()

    assert data["offline_appliances"] == [w_dead["id"]]
    # w_live had 38/40 cameras, so it can only absorb 2 of the 5 enabled orphans!
    assert len(data["reassigned_cameras"]) == 2
    assert all(item["appliance_id"] == w_live["id"] for item in data["reassigned_cameras"])

    # Verify manager received 0 cameras, w_live has exactly 40, disabled orphan still unassigned
    apps = {
        a["id"]: a
        for a in client.get("/api/v1/tenants/tenant-acme/appliances", headers=acme_headers).json()
    }
    assert apps[w_dead["id"]]["status"] == "offline"
    assert apps[w_dead["id"]]["camera_count"] == 0
    assert apps[w_live["id"]]["camera_count"] == 40
    assert apps[mgr["id"]]["camera_count"] == 0

    disabled_check = client.get(
        f"/api/v1/cameras/{disabled_orphan['id']}", headers=acme_headers
    ).json()
    assert disabled_check["appliance_id"] is None

    # Verify appliance_failure notification was generated
    notifs = client.get("/api/v1/tenants/tenant-acme/notifications", headers=acme_headers).json()
    assert any(
        n["category"] == "appliance_failure" and n["resource_id"] == w_dead["id"] for n in notifs
    )

    # Now add a second healthy worker -> reconcile distributes the remaining 3 enabled orphans to it
    w_new = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={
            "id": "app-w-new",
            "tenant_id": "tenant-acme",
            "name": "New Worker",
            "role": "worker",
            "max_cameras": 40,
        },
    ).json()
    rec2 = client.post(f"/api/v1/appliances/{mgr['id']}/reconcile", headers=acme_headers).json()
    assert len(rec2["reassigned_cameras"]) == 3
    assert all(item["appliance_id"] == w_new["id"] for item in rec2["reassigned_cameras"])


def test_reconcile_least_loaded_balancing(
    client: TestClient,
    acme_headers: dict[str, str],
) -> None:
    mgr = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={"id": "mgr-bal", "tenant_id": "tenant-acme", "name": "Mgr", "role": "manager"},
    ).json()
    w1 = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={"id": "w-bal-1", "tenant_id": "tenant-acme", "name": "W1", "role": "worker"},
    ).json()
    w2 = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={"id": "w-bal-2", "tenant_id": "tenant-acme", "name": "W2", "role": "worker"},
    ).json()

    # Give w1 2 cameras, w2 0 cameras, then create 4 unassigned cameras
    for i in range(2):
        client.post(
            "/api/v1/tenants/tenant-acme/cameras",
            headers=acme_headers,
            json={"name": f"Pre-{i}", "rtsp_url": f"rtsp://pre/{i}", "appliance_id": w1["id"]},
        )
    for i in range(4):
        client.post(
            "/api/v1/tenants/tenant-acme/cameras",
            headers=acme_headers,
            json={"name": f"New-{i}", "rtsp_url": f"rtsp://new/{i}"},
        )

    rec = client.post(f"/api/v1/appliances/{mgr['id']}/reconcile", headers=acme_headers).json()
    assert len(rec["reassigned_cameras"]) == 4

    apps = {
        a["id"]: a
        for a in client.get("/api/v1/tenants/tenant-acme/appliances", headers=acme_headers).json()
    }
    # Balanced: 2+1=3 on w1 and 0+3=3 on w2
    assert apps[w1["id"]]["camera_count"] == 3
    assert apps[w2["id"]]["camera_count"] == 3


def test_discover_camera_auto_pair_and_capacity_fallback(
    client: TestClient,
    acme_headers: dict[str, str],
) -> None:
    worker = client.post(
        "/api/v1/appliances/register",
        headers=acme_headers,
        json={
            "id": "app-disc-1",
            "tenant_id": "tenant-acme",
            "name": "Edge 1",
            "role": "worker",
            "max_cameras": 1,
        },
    ).json()

    d1 = client.post(
        f"/api/v1/appliances/{worker['id']}/discover-camera",
        headers=acme_headers,
        json={
            "tenant_id": "tenant-acme",
            "name": "Hallway East",
            "rtsp_url": "rtsp://edge/hallway-east",
            "location": "Floor 2",
            "detector_keys": ["crowd"],
        },
    )
    assert d1.status_code == 200
    body1 = d1.json()
    assert body1["created"] is True
    assert body1["appliance_id"] == worker["id"]
    assert body1["detectors"][0]["detector_key"] == "crowd"

    # Duplicate discovery is idempotent
    d1_dup = client.post(
        f"/api/v1/appliances/{worker['id']}/discover-camera",
        headers=acme_headers,
        json={
            "tenant_id": "tenant-acme",
            "name": "Hallway East",
            "rtsp_url": "rtsp://edge/hallway-east",
        },
    )
    assert d1_dup.status_code == 200
    assert d1_dup.json()["created"] is False
    assert d1_dup.json()["id"] == body1["id"]

    # Second camera exceeds max_cameras=1 -> created unassigned
    d2 = client.post(
        f"/api/v1/appliances/{worker['id']}/discover-camera",
        headers=acme_headers,
        json={
            "tenant_id": "tenant-acme",
            "name": "Hallway West",
            "rtsp_url": "rtsp://edge/hallway-west",
        },
    )
    assert d2.status_code == 200
    assert d2.json()["created"] is True
    assert d2.json()["appliance_id"] is None
    assert d2.json()["status"] == "unassigned"
