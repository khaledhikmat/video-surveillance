"""Shared router dependencies (notifier, injectable HTTP client)."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import httpx
from fastapi import Request

from app.services.notifier import NotifierService


def get_notifier(request: Request) -> NotifierService:
    return request.app.state.notifier


async def get_http_client(request: Request) -> AsyncGenerator[httpx.AsyncClient, None]:
    custom_client = getattr(request.app.state, "http_client", None)
    if custom_client is not None:
        yield custom_client
        return
    async with httpx.AsyncClient(timeout=15.0) as client:
        yield client
