"""Bounded async inference queue, worker pool, job tracking, and optional Cloud Tasks dispatcher."""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.config import get_settings
from app.metrics import record_queue_wait_duration
from app.schemas import InferJobStatusResponse, InferenceInput, InferResponse

logger = logging.getLogger(__name__)

JobExecutor = Callable[[InferenceInput], Awaitable[InferResponse]]
CloudTasksDispatcher = Callable[[str, InferenceInput], Awaitable[None]]

_cloud_tasks_dispatcher_override: CloudTasksDispatcher | None = None


def set_cloud_tasks_dispatcher(fn: CloudTasksDispatcher | None) -> None:
    """Allows tests to inject a custom Cloud Tasks dispatcher."""
    global _cloud_tasks_dispatcher_override
    _cloud_tasks_dispatcher_override = fn


def reset_cloud_tasks_dispatcher() -> None:
    """Restores the default Cloud Tasks dispatcher."""
    set_cloud_tasks_dispatcher(None)


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: str | None) -> datetime.datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=datetime.UTC)
        return dt.astimezone(datetime.UTC)
    except ValueError:
        return None


class QueueFullError(Exception):
    """Raised when the bounded in-memory async inference queue is at capacity."""


@dataclass
class _QueuedItem:
    job_id: str
    workflow_input: InferenceInput
    executor: JobExecutor


async def _dispatch_to_cloud_tasks(job_id: str, workflow_input: InferenceInput) -> None:
    """Enqueues an HTTP task on Google Cloud Tasks targeting POST /api/v1/infer/worker."""
    if _cloud_tasks_dispatcher_override is not None:
        await _cloud_tasks_dispatcher_override(job_id, workflow_input)
        return

    settings = get_settings()
    if not settings.cloud_tasks_queue:
        raise RuntimeError(
            "INFER_QUEUE_BACKEND=cloud_tasks requires CLOUD_TASKS_QUEUE "
            "(e.g. projects/<proj>/locations/<region>/queues/<queue>)"
        )

    def _enqueue() -> None:
        from google.cloud import tasks_v2

        client = tasks_v2.CloudTasksClient()
        payload = json.dumps(
            {
                "job_id": job_id,
                "workflow_input": workflow_input.model_dump(),
            }
        ).encode("utf-8")
        task = {
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": f"{settings.public_base_url}/api/v1/infer/worker",
                "headers": {
                    "Content-Type": "application/json",
                    "X-API-Key": settings.internal_service_api_key,
                },
                "body": payload,
            }
        }
        client.create_task(parent=settings.cloud_tasks_queue, task=task)

    await asyncio.to_thread(_enqueue)
    logger.info("Enqueued job=%s onto Cloud Tasks queue=%s", job_id, settings.cloud_tasks_queue)


class InferenceJobQueue:
    """Manages bounded async worker tasks and tracks recent job statuses."""

    def __init__(self, *, max_size: int = 128, worker_count: int = 4, max_history: int = 1000):
        self._max_size = max(1, max_size)
        self._worker_count = max(1, worker_count)
        self._max_history = max(10, max_history)
        self._queue: asyncio.Queue[_QueuedItem] | None = None
        self._workers: list[asyncio.Task[None]] = []
        self._jobs: OrderedDict[str, InferJobStatusResponse] = OrderedDict()
        self._started = False

    @property
    def depth(self) -> int:
        return self._queue.qsize() if self._queue is not None else 0

    @property
    def max_size(self) -> int:
        return self._max_size

    @property
    def worker_count(self) -> int:
        return self._worker_count

    def _record_job(self, status: InferJobStatusResponse) -> None:
        self._jobs[status.job_id] = status
        self._jobs.move_to_end(status.job_id)
        while len(self._jobs) > self._max_history:
            self._jobs.popitem(last=False)

    def get_job(self, job_id: str) -> InferJobStatusResponse | None:
        return self._jobs.get(job_id)

    async def start(self) -> None:
        if self._started and self._queue is not None:
            return
        self._queue = asyncio.Queue(maxsize=self._max_size)
        self._workers = [
            asyncio.create_task(self._worker_loop(idx), name=f"infer-worker-{idx}")
            for idx in range(self._worker_count)
        ]
        self._started = True
        logger.info(
            "Started InferenceJobQueue (workers=%d, max_size=%d)",
            self._worker_count,
            self._max_size,
        )

    async def stop(self) -> None:
        if not self._started:
            return
        for task in self._workers:
            task.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        self._queue = None
        self._started = False

    async def enqueue(
        self,
        workflow_input: InferenceInput,
        executor: JobExecutor,
    ) -> InferJobStatusResponse:
        """Accepts a clip for async inference via in-memory pool or Google Cloud Tasks."""
        settings = get_settings()
        job_id = f"job-{uuid.uuid4().hex[:14]}"
        queued_at = workflow_input.enqueued_at or _utc_now_iso()
        stamped_input = workflow_input.model_copy(update={"enqueued_at": queued_at})
        job = InferJobStatusResponse(
            job_id=job_id,
            status="queued",
            tenant_id=stamped_input.tenant_id,
            camera_id=stamped_input.camera_id,
            appliance_id=stamped_input.appliance_id,
            clip_gcs_uri=stamped_input.clip_gcs_uri,
            queued_at=queued_at,
        )
        self._record_job(job)

        if settings.infer_queue_backend == "cloud_tasks":
            await _dispatch_to_cloud_tasks(job_id, stamped_input)
            return job

        if not self._started or self._queue is None:
            await self.start()
        assert self._queue is not None

        item = _QueuedItem(job_id=job_id, workflow_input=stamped_input, executor=executor)
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull as exc:
            self._jobs.pop(job_id, None)
            raise QueueFullError(
                f"Inference queue is full ({self._max_size} pending clips); retry shortly."
            ) from exc

        return job

    async def execute_job(
        self,
        job_id: str,
        workflow_input: InferenceInput,
        executor: JobExecutor,
    ) -> InferJobStatusResponse:
        """Executes a queued job (used by both in-memory workers and /api/v1/infer/worker)."""
        existing = self._jobs.get(job_id)
        started_dt = datetime.datetime.now(datetime.UTC)
        queued_at = workflow_input.enqueued_at or (existing.queued_at if existing else None)
        queued_dt = _parse_iso_utc(queued_at)
        if queued_dt is not None:
            wait_sec = max(0.0, (started_dt - queued_dt).total_seconds())
            record_queue_wait_duration(
                wait_sec,
                queue_backend=get_settings().infer_queue_backend,
            )
        queued_at_str = queued_at or started_dt.isoformat().replace("+00:00", "Z")
        running = InferJobStatusResponse(
            job_id=job_id,
            status="processing",
            tenant_id=workflow_input.tenant_id,
            camera_id=workflow_input.camera_id,
            appliance_id=workflow_input.appliance_id,
            clip_gcs_uri=workflow_input.clip_gcs_uri,
            queued_at=queued_at_str,
            started_at=started_dt.isoformat().replace("+00:00", "Z"),
        )
        self._record_job(running)

        try:
            result = await executor(workflow_input)
            done = running.model_copy(
                update={
                    "status": "completed",
                    "finished_at": _utc_now_iso(),
                    "result": result,
                    "error": None,
                }
            )
            self._record_job(done)
            return done
        except Exception as exc:
            logger.exception("Async inference job=%s failed: %s", job_id, exc)
            failed = running.model_copy(
                update={
                    "status": "failed",
                    "finished_at": _utc_now_iso(),
                    "error": str(exc),
                }
            )
            self._record_job(failed)
            return failed

    async def _worker_loop(self, worker_idx: int) -> None:
        assert self._queue is not None
        while True:
            try:
                item = await self._queue.get()
            except asyncio.CancelledError:
                return
            try:
                await self.execute_job(item.job_id, item.workflow_input, item.executor)
            finally:
                self._queue.task_done()
