"""Tests for notification read/read-all flows and SSE real-time event stream."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_notifications_read_and_read_all(
    client: TestClient,
    internal_headers: dict[str, str],
    acme_headers: dict[str, str],
) -> None:
    cam = client.post(
        "/api/v1/tenants/tenant-acme/cameras",
        headers=acme_headers,
        json={"name": "Garage Cam", "rtsp_url": "rtsp://garage/1"},
    ).json()

    # Create two detections -> 2 unread notifications
    for key in ("fire", "crowd"):
        r = client.post(
            "/api/v1/detections",
            headers=internal_headers,
            json={
                "tenant_id": "tenant-acme",
                "camera_id": cam["id"],
                "detector_key": key,
                "confidence": 0.82,
            },
        )
        assert r.status_code == 201

    unread = client.get(
        "/api/v1/tenants/tenant-acme/notifications?unread_only=true",
        headers=acme_headers,
    ).json()
    assert len(unread) == 2

    # Mark first read
    r_read = client.post(
        f"/api/v1/notifications/{unread[0]['id']}/read",
        headers=acme_headers,
    )
    assert r_read.status_code == 200
    assert r_read.json()["read"] is True

    still_unread = client.get(
        "/api/v1/tenants/tenant-acme/notifications?unread_only=true",
        headers=acme_headers,
    ).json()
    assert len(still_unread) == 1

    # Mark all read
    r_all = client.post(
        "/api/v1/tenants/tenant-acme/notifications/read-all",
        headers=acme_headers,
    )
    assert r_all.status_code == 200
    assert r_all.json()["updated"] == 1

    after_all = client.get(
        "/api/v1/tenants/tenant-acme/notifications?unread_only=true",
        headers=acme_headers,
    ).json()
    assert len(after_all) == 0


def test_sse_events_endpoint_and_auth(
    client: TestClient,
    app: FastAPI,
    acme_headers: dict[str, str],
) -> None:
    # Unauthenticated SSE rejected
    assert client.get("/api/v1/tenants/tenant-acme/events?max_events=1").status_code == 401

    # Authenticated via api_key query param (browser EventSource pattern)
    with client.stream(
        "GET",
        "/api/v1/tenants/tenant-acme/events?api_key=acme-dev-api-key&max_events=1",
    ) as stream:
        assert stream.status_code == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        body = "".join(stream.iter_text())
        assert "event: connected" in body
        assert '"tenant_id": "tenant-acme"' in body

    # Authenticated via X-API-Key header
    with client.stream(
        "GET",
        "/api/v1/tenants/tenant-acme/events?max_events=1",
        headers=acme_headers,
    ) as stream:
        assert stream.status_code == 200
        body = "".join(stream.iter_text())
        assert "event: connected" in body

    # Notifier pub/sub subscriber cleanup verified
    assert "tenant-acme" not in app.state.notifier._subscribers


async def test_sse_live_notification_delivery(app: FastAPI) -> None:
    import asyncio
    import httpx

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        # Ensure DB initialized via lifespan
        with TestClient(app):
            chunks: list[str] = []

            async def _reader() -> None:
                async with ac.stream(
                    "GET",
                    "/api/v1/tenants/tenant-acme/events?api_key=acme-dev-api-key&max_events=2",
                ) as resp:
                    assert resp.status_code == 200
                    async for text in resp.aiter_text():
                        chunks.append(text)

            reader_task = asyncio.create_task(_reader())
            # Wait briefly until subscriber registers, then publish live event
            for _ in range(50):
                if "tenant-acme" in app.state.notifier._subscribers:
                    break
                await asyncio.sleep(0.01)

            app.state.notifier.publish_event(
                "tenant-acme",
                "notification",
                {"title": "Live camera alert", "severity": "critical"},
            )
            await asyncio.wait_for(reader_task, timeout=5.0)
            combined = "".join(chunks)
            assert "event: connected" in combined
            assert "event: notification" in combined
            assert "Live camera alert" in combined
