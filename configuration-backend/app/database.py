"""SQLAlchemy 2.x database engine and session management with SQLite WAL & foreign keys."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def _ensure_sqlite_dir(database_url: str) -> None:
    if not database_url.startswith("sqlite:///"):
        return
    raw_path = database_url.removeprefix("sqlite:///")
    if not raw_path or raw_path == ":memory:" or raw_path.startswith("file:"):
        return
    path = Path(raw_path)
    if path.parent:
        path.parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(database_url: str | URL) -> Engine:
    """Create a SQLAlchemy engine configured for SQLite (WAL/FK) or PostgreSQL (pooled)."""
    is_sqlite = (
        database_url.startswith("sqlite")
        if isinstance(database_url, str)
        else database_url.drivername.startswith("sqlite")
    )
    kwargs: dict[str, Any] = {"future": True}
    if is_sqlite:
        url_str = str(database_url)
        _ensure_sqlite_dir(url_str)
        kwargs["connect_args"] = {"check_same_thread": False}
        if url_str.endswith(":memory:"):
            kwargs["poolclass"] = StaticPool
    else:
        kwargs["pool_pre_ping"] = True
        kwargs["pool_size"] = 5
        kwargs["max_overflow"] = 10

    engine = create_engine(database_url, **kwargs)

    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL;")
                cursor.execute("PRAGMA foreign_keys=ON;")
                cursor.execute("PRAGMA busy_timeout=5000;")
            finally:
                cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def get_db_generator(
    session_factory: sessionmaker[Session],
) -> Generator[Session, None, None]:
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
