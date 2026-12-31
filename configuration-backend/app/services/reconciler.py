"""Appliance failover reconciliation, least-loaded camera auto-pairing, and config revisioning."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import Appliance, Camera, CameraDetector, DetectorDefinition, ensure_utc, utcnow
from app.schemas import (
    ApplianceConfigCamera,
    ApplianceConfigDetector,
    ApplianceConfigResponse,
    CameraDetectorAttachment,
    CameraResponse,
    ReassignedCamera,
    ReconcileResponse,
)
from app.services.notifier import NotifierService


def normalize_camera_pause(camera: Camera, now: datetime | None = None) -> bool:
    """Clear expired pauses in-place and return whether the camera is currently paused."""
    ts = now or utcnow()
    paused_until = ensure_utc(camera.paused_until)
    if paused_until is None:
        return False
    if paused_until <= ts:
        camera.paused_until = None
        if camera.status == "paused":
            camera.status = "online" if camera.appliance_id else "unassigned"
        return False
    return True


def serialize_camera(camera: Camera, now: datetime | None = None) -> CameraResponse:
    """Build a CameraResponse with accurate pause state and attached detectors."""
    is_paused = normalize_camera_pause(camera, now=now)
    attachments: list[CameraDetectorAttachment] = []
    for link in sorted(
        camera.detector_links,
        key=lambda l: l.detector.key if l.detector else "",
    ):
        det = link.detector
        if det is None:
            continue
        effective_threshold = (
            link.threshold_override
            if link.threshold_override is not None
            else det.default_threshold
        )
        attachments.append(
            CameraDetectorAttachment(
                detector_id=det.id,
                detector_key=det.key,
                display_name=det.display_name,
                threshold=effective_threshold,
                threshold_override=link.threshold_override,
                abort_on_detect=det.abort_on_detect,
                config_json=link.config_json or {},
            )
        )

    return CameraResponse(
        id=camera.id,
        tenant_id=camera.tenant_id,
        appliance_id=camera.appliance_id,
        name=camera.name,
        location=camera.location,
        rtsp_url=camera.rtsp_url,
        enabled=camera.enabled,
        paused_until=ensure_utc(camera.paused_until),
        is_paused=is_paused,
        motion_threshold=camera.motion_threshold,
        keepalive_interval_sec=camera.keepalive_interval_sec,
        status=camera.status,
        consecutive_failures=camera.consecutive_failures,
        last_seen_at=ensure_utc(camera.last_seen_at),
        last_error=camera.last_error,
        created_at=ensure_utc(camera.created_at) or utcnow(),
        updated_at=ensure_utc(camera.updated_at) or utcnow(),
        detectors=attachments,
    )


def resolve_detectors_by_key(
    db: Session,
    tenant_id: str,
    detector_keys: list[str],
) -> dict[str, DetectorDefinition]:
    """Resolve detector keys within a tenant, preferring tenant-specific over global built-ins."""
    unique_keys = list(dict.fromkeys(detector_keys))
    if not unique_keys:
        return {}

    rows = db.execute(
        select(DetectorDefinition).where(
            DetectorDefinition.key.in_(unique_keys),
            (DetectorDefinition.tenant_id == tenant_id)
            | (DetectorDefinition.tenant_id.is_(None)),
        )
    ).scalars().all()

    resolved: dict[str, DetectorDefinition] = {}
    # First place global detectors, then let tenant-specific detectors override.
    for row in rows:
        if row.tenant_id is None and row.key not in resolved:
            resolved[row.key] = row
    for row in rows:
        if row.tenant_id == tenant_id:
            resolved[row.key] = row

    missing = [key for key in unique_keys if key not in resolved]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown detector key(s): {', '.join(missing)}",
        )
    return resolved


def build_appliance_config(
    db: Session,
    appliance: Appliance,
    now: datetime | None = None,
) -> ApplianceConfigResponse:
    """Build deterministic appliance desired-state config with SHA-256 revision hash."""
    ts = now or utcnow()
    cameras = db.execute(
        select(Camera)
        .options(selectinload(Camera.detector_links).selectinload(CameraDetector.detector))
        .where(
            Camera.tenant_id == appliance.tenant_id,
            Camera.appliance_id == appliance.id,
        )
        .order_by(Camera.id.asc())
    ).scalars().all()

    dirty = False
    cam_items: list[ApplianceConfigCamera] = []
    for cam in cameras:
        had_pause = cam.paused_until is not None
        is_paused = normalize_camera_pause(cam, now=ts)
        if had_pause and not is_paused:
            dirty = True

        det_items: list[ApplianceConfigDetector] = []
        for link in sorted(
            cam.detector_links,
            key=lambda l: l.detector.key if l.detector else "",
        ):
            det = link.detector
            if det is None or not det.enabled:
                continue
            threshold = (
                link.threshold_override
                if link.threshold_override is not None
                else det.default_threshold
            )
            det_items.append(
                ApplianceConfigDetector(
                    id=det.id,
                    key=det.key,
                    display_name=det.display_name,
                    threshold=threshold,
                    prompt_instructions=det.prompt_instructions,
                    abort_on_detect=det.abort_on_detect,
                )
            )

        cam_items.append(
            ApplianceConfigCamera(
                id=cam.id,
                name=cam.name,
                location=cam.location,
                rtsp_url=cam.rtsp_url,
                enabled=cam.enabled,
                paused_until=ensure_utc(cam.paused_until),
                motion_threshold=cam.motion_threshold,
                keepalive_interval_sec=cam.keepalive_interval_sec,
                detectors=det_items,
            )
        )

    if dirty:
        db.commit()

    payload_for_hash: dict[str, Any] = {
        "appliance_id": appliance.id,
        "tenant_id": appliance.tenant_id,
        "cameras": [c.model_dump(mode="json") for c in cam_items],
    }
    canonical = json.dumps(payload_for_hash, sort_keys=True, separators=(",", ":"))
    revision = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    return ApplianceConfigResponse(
        revision=revision,
        appliance_id=appliance.id,
        tenant_id=appliance.tenant_id,
        cameras=cam_items,
    )


async def reconcile_tenant_appliances(
    db: Session,
    calling_appliance: Appliance,
    notifier: NotifierService,
    *,
    timeout_sec: int,
    now: datetime | None = None,
) -> ReconcileResponse:
    """Detect timed-out worker/hybrid appliances, detach their cameras, and rebalance orphans."""
    ts = now or utcnow()
    tenant_id = calling_appliance.tenant_id

    # Mark the calling manager/hybrid appliance alive.
    calling_appliance.last_heartbeat_at = ts
    calling_appliance.status = "online"

    cutoff = ts - timedelta(seconds=timeout_sec)

    tenant_appliances = db.execute(
        select(Appliance)
        .where(
            Appliance.tenant_id == tenant_id,
            Appliance.role.in_(("worker", "hybrid")),
        )
        .order_by(Appliance.id.asc())
    ).scalars().all()

    offline_appliances: list[str] = []
    healthy_workers: list[Appliance] = []

    for app in tenant_appliances:
        last_hb = ensure_utc(app.last_heartbeat_at)
        created_at = ensure_utc(app.created_at) or ts
        is_timed_out = (last_hb is not None and last_hb < cutoff) or (
            last_hb is None and created_at < cutoff
        )

        if is_timed_out and app.id != calling_appliance.id:
            if app.status != "offline":
                app.status = "offline"
                offline_appliances.append(app.id)
                await notifier.emit_notification(
                    db,
                    tenant_id=tenant_id,
                    severity="critical",
                    category="appliance_failure",
                    title=f"Appliance offline: {app.name}",
                    message=(
                        f"Appliance '{app.name}' ({app.id}) missed heartbeats for more than "
                        f"{timeout_sec}s and has been marked offline. Assigned cameras are being "
                        f"rebalanced to healthy workers."
                    ),
                    resource_type="appliance",
                    resource_id=app.id,
                    deduplicate=True,
                    send_email=True,
                    now=ts,
                )
            else:
                offline_appliances.append(app.id)

            # Detach all cameras from this offline appliance.
            attached_cams = db.execute(
                select(Camera).where(
                    Camera.tenant_id == tenant_id,
                    Camera.appliance_id == app.id,
                )
            ).scalars().all()
            for cam in attached_cams:
                cam.appliance_id = None
                if not normalize_camera_pause(cam, now=ts):
                    cam.status = "unassigned"
        elif app.status == "offline":
            offline_appliances.append(app.id)
            attached_cams = db.execute(
                select(Camera).where(
                    Camera.tenant_id == tenant_id,
                    Camera.appliance_id == app.id,
                )
            ).scalars().all()
            for cam in attached_cams:
                cam.appliance_id = None
                if not normalize_camera_pause(cam, now=ts):
                    cam.status = "unassigned"
        else:
            healthy_workers.append(app)

    db.flush()

    # Count currently assigned cameras on each healthy worker/hybrid appliance.
    counts_rows = db.execute(
        select(Camera.appliance_id, func.count(Camera.id))
        .where(
            Camera.tenant_id == tenant_id,
            Camera.appliance_id.is_not(None),
        )
        .group_by(Camera.appliance_id)
    ).all()
    load_map: dict[str, int] = {app.id: 0 for app in healthy_workers}
    for app_id, count in counts_rows:
        if app_id in load_map:
            load_map[app_id] = int(count)

    # Find all unassigned enabled cameras in the tenant and assign least-loaded first.
    orphan_cameras = db.execute(
        select(Camera)
        .where(
            Camera.tenant_id == tenant_id,
            Camera.appliance_id.is_(None),
            Camera.enabled.is_(True),
        )
        .order_by(Camera.created_at.asc(), Camera.id.asc())
    ).scalars().all()

    reassigned: list[ReassignedCamera] = []
    for cam in orphan_cameras:
        eligible = [w for w in healthy_workers if load_map[w.id] < w.max_cameras]
        if not eligible:
            break
        target = min(eligible, key=lambda w: (load_map[w.id], w.id))
        cam.appliance_id = target.id
        is_paused = normalize_camera_pause(cam, now=ts)
        if not is_paused and cam.status == "unassigned":
            cam.status = "online"
        load_map[target.id] += 1
        reassigned.append(ReassignedCamera(camera_id=cam.id, appliance_id=target.id))

    db.commit()
    return ReconcileResponse(
        offline_appliances=offline_appliances,
        reassigned_cameras=reassigned,
    )
