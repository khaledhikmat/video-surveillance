"""Idempotent startup seeding for built-in detectors and optional demo tenant data."""

from __future__ import annotations

import os

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DetectorDefinition, Tenant, Webhook

BUILTIN_DETECTORS: list[dict] = [
    {
        "id": "det-builtin-firearm",
        "key": "firearm",
        "display_name": "Firearm Detection",
        "description": (
            "Detects handguns, rifles, shotguns, and other firearms held, brandished, "
            "or visibly carried in security camera footage."
        ),
        "prompt_instructions": (
            "You are a security-surveillance video threat analyst specializing in weapon detection. "
            "Inspect every frame of this 5-second surveillance clip for any visible firearm, including "
            "handguns, pistols, revolvers, rifles, shotguns, or submachine guns being held, aimed, "
            "drawn, or openly carried. Carefully distinguish real firearms from benign everyday "
            "objects such as smartphones, umbrellas, power tools, flashlights, or camera tripods. "
            "Return detected=true ONLY when there is clear visual evidence of a firearm. Provide "
            "calibrated confidence (0.0 to 1.0), the timestamp_sec where the firearm is most clearly "
            "visible, a normalized bounding_box [ymin, xmin, ymax, xmax] on a 0-1000 scale, and a "
            "concise factual summary describing the subject's position and weapon type."
        ),
        "default_threshold": 0.70,
        "abort_on_detect": True,
        "enabled": True,
    },
    {
        "id": "det-builtin-fire",
        "key": "fire",
        "display_name": "Fire & Smoke Detection",
        "description": (
            "Detects active flames, sparks, or dense smoke plumes indicating a fire hazard."
        ),
        "prompt_instructions": (
            "You are a security-surveillance safety analyst specializing in early fire and smoke "
            "detection. Examine the entire 5-second video clip for active open flames, glowing embers, "
            "sudden combustion flashes, electrical arcing sparks, or dense rising smoke plumes. "
            "Carefully distinguish actual fire/smoke from benign sources such as sunlit dust, steam, "
            "fog, vehicle exhaust in normal traffic, orange LED indicators, or lens flare. "
            "Return detected=true when visible flames or hazardous smoke accumulation are present. "
            "Provide calibrated confidence (0.0 to 1.0), timestamp_sec of peak visibility, a "
            "normalized bounding_box [ymin, xmin, ymax, xmax] on a 0-1000 scale around the flame or "
            "smoke origin, and a concise summary of the hazard location and intensity."
        ),
        "default_threshold": 0.70,
        "abort_on_detect": True,
        "enabled": True,
    },
    {
        "id": "det-builtin-crowd",
        "key": "crowd",
        "display_name": "Crowd Detection",
        "description": (
            "Detects dense gatherings, surging crowds, or congested groups posing a safety or "
            "security risk."
        ),
        "prompt_instructions": (
            "You are a security-surveillance crowd-monitoring analyst. Inspect this 5-second video "
            "clip for unusually dense gatherings of people, rapid crowd formation or surging, "
            "bottleneck congestion at entrances/exits, or large loitering groups (typically 8 or more "
            "people clustered closely together) that may represent a safety or security incident. "
            "Ignore normal sparse pedestrian flow. Return detected=true when a dense or anomalous "
            "crowd is clearly observed. Provide calibrated confidence (0.0 to 1.0), timestamp_sec of "
            "peak crowd density, a normalized bounding_box [ymin, xmin, ymax, xmax] on a 0-1000 scale "
            "covering the primary cluster, and a concise summary including estimated headcount and "
            "movement behavior."
        ),
        "default_threshold": 0.70,
        "abort_on_detect": True,
        "enabled": True,
    },
]


def seed_database(db: Session, *, seed_demo_data: bool = True) -> None:
    """Idempotently seed built-in global detectors and optional Acme Corp demo tenant."""
    for spec in BUILTIN_DETECTORS:
        existing = db.execute(
            select(DetectorDefinition).where(
                DetectorDefinition.tenant_id.is_(None),
                DetectorDefinition.key == spec["key"],
            )
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                DetectorDefinition(
                    id=spec["id"],
                    tenant_id=None,
                    key=spec["key"],
                    display_name=spec["display_name"],
                    description=spec["description"],
                    prompt_instructions=spec["prompt_instructions"],
                    default_threshold=spec["default_threshold"],
                    abort_on_detect=spec["abort_on_detect"],
                    enabled=spec["enabled"],
                )
            )

    if seed_demo_data:
        demo_tenant = db.get(Tenant, "tenant-acme")
        if demo_tenant is None:
            demo_tenant = db.execute(
                select(Tenant).where(Tenant.slug == "acme-corp")
            ).scalar_one_or_none()

        if demo_tenant is None:
            demo_tenant = Tenant(
                id="tenant-acme",
                name="Acme Corp",
                slug="acme-corp",
                api_key="acme-dev-api-key",
                notification_emails=["security@acme.example.com"],
            )
            db.add(demo_tenant)
            db.flush()

        demo_webhook_url = os.getenv(
            "DEMO_WEBHOOK_URL", "http://localhost:8090/webhook"
        )
        existing_webhook = db.execute(
            select(Webhook).where(
                Webhook.tenant_id == demo_tenant.id,
                Webhook.id == "webhook-acme-local",
            )
        ).scalar_one_or_none()
        if existing_webhook is None:
            db.add(
                Webhook(
                    id="webhook-acme-local",
                    tenant_id=demo_tenant.id,
                    name="Local Mock Security Webhook",
                    url=demo_webhook_url,
                    secret="acme-webhook-secret",
                    detector_keys=[],
                    headers_json={},
                    enabled=True,
                )
            )
        elif existing_webhook.url != demo_webhook_url and os.getenv("DEMO_WEBHOOK_URL"):
            existing_webhook.url = demo_webhook_url

    db.commit()
