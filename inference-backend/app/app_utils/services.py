# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Process-wide ADK session/artifact services shared by every serving surface.

Registered under ``shared://`` so the ADK web routes, the A2A path, and the
custom FastAPI REST routes share one durable session store. Local development
defaults to SQLite (``sqlite+aiosqlite:///./data/adk_sessions.db``) so paused
Human-in-the-Loop workflows survive server restarts.
"""

from __future__ import annotations

import functools
import logging
import os
from pathlib import Path

from google.adk.artifacts import GcsArtifactService, InMemoryArtifactService
from google.adk.cli.service_registry import get_service_registry
from google.adk.cli.utils.service_factory import create_session_service_from_options

logger = logging.getLogger(__name__)

SESSION_SERVICE_URI = "shared://session"
ARTIFACT_SERVICE_URI = "shared://artifact"

_AGENT_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
_DEFAULT_SQLITE_DB_PATH = Path(_AGENT_DIR) / "data" / "adk_sessions.db"


def _build_sqlite_session_service(uri_or_path: str):
    """Instantiates ADK's aiosqlite-backed SqliteSessionService, creating parent dirs."""
    from google.adk.sessions.sqlite_session_service import (
        SqliteSessionService,
        _parse_db_path,
    )

    fs_path, _, _ = _parse_db_path(uri_or_path)
    if fs_path and fs_path != ":memory:":
        path_obj = Path(fs_path)
        if not path_obj.is_absolute():
            path_obj = (Path(_AGENT_DIR) / path_obj).resolve()
            uri_or_path = str(path_obj)
        path_obj.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSessionService(db_path=uri_or_path)


@functools.cache
def get_session_service():
    """Process-wide session service shared across every serving surface."""
    if uri := os.environ.get("SESSION_SERVICE_URI"):
        if uri.startswith(("sqlite:", "sqlite+aiosqlite:")):
            try:
                return _build_sqlite_session_service(uri)
            except ImportError:
                logger.warning(
                    "aiosqlite unavailable for %s; falling back to ADK service factory",
                    uri,
                )
        return create_session_service_from_options(
            base_dir=_AGENT_DIR, session_service_uri=uri
        )

    # Cloud SQL PostgreSQL via Unix socket (Cloud Run --add-cloudsql-instances)
    if instance_conn := os.environ.get("CLOUDSQL_INSTANCE_CONNECTION_NAME"):
        from urllib.parse import quote_plus

        db_user = quote_plus(os.environ.get("DB_USER", "video_app"))
        db_pass = quote_plus(os.environ.get("DB_PASSWORD", ""))
        db_name = os.environ.get("SESSION_DB_NAME", "adk_sessions")
        pg_uri = (
            f"postgresql+asyncpg://{db_user}:{db_pass}@/{db_name}"
            f"?host=/cloudsql/{instance_conn}"
        )
        logger.info(
            "Using Cloud SQL PostgreSQL session store (instance=%s, db=%s)",
            instance_conn,
            db_name,
        )
        return create_session_service_from_options(
            base_dir=_AGENT_DIR, session_service_uri=pg_uri
        )

    if agent_engine_id := os.environ.get("GOOGLE_CLOUD_AGENT_ENGINE_ID"):
        from google.adk.sessions.vertex_ai_session_service import VertexAiSessionService

        return VertexAiSessionService(
            project=os.environ.get("GOOGLE_CLOUD_PROJECT"),
            location=os.environ.get("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION")
            or os.environ.get("GOOGLE_CLOUD_LOCATION"),
            agent_engine_id=agent_engine_id,
        )

    # Durable local SQLite sessions so paused RequestInput HITL workflows survive restarts
    try:
        import aiosqlite  # noqa: F401

        return _build_sqlite_session_service(
            f"sqlite+aiosqlite:///{_DEFAULT_SQLITE_DB_PATH}"
        )
    except Exception as exc:
        logger.warning(
            "Falling back to InMemorySessionService because SQLite session init failed: %s",
            exc,
        )
        from google.adk.sessions.in_memory_session_service import InMemorySessionService

        return InMemorySessionService()


def reset_session_service_cache() -> None:
    """Clears cached session/artifact services (intended for test isolation)."""
    get_session_service.cache_clear()
    get_artifact_service.cache_clear()


@functools.cache
def get_artifact_service():
    """Process-wide artifact service: GCS when a bucket is set, else in-memory."""
    if bucket := os.environ.get("LOGS_BUCKET_NAME"):
        return GcsArtifactService(bucket_name=bucket)
    return InMemoryArtifactService()


_registry = get_service_registry()
_registry.register_session_service("shared", lambda uri, **kw: get_session_service())
_registry.register_artifact_service("shared", lambda uri, **kw: get_artifact_service())
