"""Bounded background scheduler for file-analysis jobs.

After repository indexing completes, eligible file-analysis jobs are
enqueued as queued documents in analysis_jobs. This scheduler claims
them in a bounded pool, reusing the existing lease/heartbeat/resume
machinery -- there is no second worker system.

Concurrency is bounded by an asyncio.Semaphore configurable through
FILE_ANALYSIS_MAX_CONCURRENT. The scheduler wakes up when new work is
enqueued and also polls periodically as a safety net (e.g. after restart).
"""

import asyncio

from app.core.logging import get_logger

logger = get_logger("file_analysis_scheduler")


class FileAnalysisScheduler:
    """Bounded dispatcher for file-analysis jobs.

    Lifecycle:
      - start() creates the background dispatcher task
      - notify() signals new work is available
      - stop() gracefully shuts down, waiting for active tasks
    """

    def __init__(self, max_concurrent: int) -> None:
        self._max_concurrent = max(1, max_concurrent)
        self._semaphore: asyncio.Semaphore | None = None
        self._active_tasks: set[asyncio.Task] = set()
        self._wakeup: asyncio.Event | None = None
        self._stop_event: asyncio.Event | None = None
        self._dispatcher_task: asyncio.Task | None = None
        self._started = False

    async def start(self) -> None:
        if self._started:
            return
        # Create events in the running loop to avoid cross-loop binding.
        self._wakeup = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._semaphore = asyncio.Semaphore(self._max_concurrent)
        self._dispatcher_task = asyncio.create_task(self._dispatcher_loop())
        self._started = True
        logger.info(
            "file_analysis_scheduler_started",
            extra={"max_concurrent": self._max_concurrent},
        )

    async def stop(self) -> None:
        if not self._started:
            return
        assert self._stop_event is not None
        assert self._wakeup is not None
        self._stop_event.set()
        self._wakeup.set()
        if self._dispatcher_task:
            self._dispatcher_task.cancel()
            try:
                await self._dispatcher_task
            except asyncio.CancelledError:
                pass
        # Wait for active workers to finish (with a hard ceiling).
        if self._active_tasks:
            done, _ = await asyncio.wait(
                self._active_tasks, timeout=30.0
            )
            for task in done:
                try:
                    task.result()
                except Exception:  # noqa: BLE001
                    pass
        self._active_tasks.clear()
        self._started = False
        logger.info("file_analysis_scheduler_stopped")

    def notify(self) -> None:
        """Signal that new file-analysis work may be available."""
        if self._started and self._wakeup is not None:
            self._wakeup.set()

    @property
    def active_count(self) -> int:
        return len(self._active_tasks)

    async def _dispatcher_loop(self) -> None:
        assert self._wakeup is not None
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._wakeup.wait(), timeout=30.0
                )
            except asyncio.TimeoutError:
                pass
            self._wakeup.clear()

            while not self._stop_event.is_set():
                job = await self._claim_next_queued_job()
                if job is None:
                    break

                assert self._semaphore is not None
                await self._semaphore.acquire()
                task = asyncio.create_task(
                    self._execute_bounded(
                        job["job_id"],
                        job["repository_id"],
                        job["user_id"],
                    )
                )
                self._active_tasks.add(task)
                task.add_done_callback(self._on_task_done)
                # Yield so _execute_bounded can register in ACTIVE_TASKS
                # before the inner loop re-queries for queued jobs.
                await asyncio.sleep(0)

    def _on_task_done(self, task: asyncio.Task) -> None:
        self._active_tasks.discard(task)
        if self._semaphore is not None:
            self._semaphore.release()
        if self._wakeup is not None:
            self._wakeup.set()

    async def _claim_next_queued_job(self) -> dict | None:
        """Select the next queued file-analysis job for dispatch.

        Does NOT acquire the lease -- the runner (_run_file_analysis_job)
        acquires it atomically via acquire_job_lease(), matching the
        _run_index_job / _run_intelligence_job pattern.  We skip jobs
        already in ACTIVE_TASKS to avoid redundant task creation.
        """
        from app.database.mongodb import analysis_jobs_collection
        from app.intelligence.file_analysis import FILE_ANALYSIS_JOB_KIND
        from app.intelligence.jobs import ACTIVE_TASKS, TASKS_LOCK

        cursor = analysis_jobs_collection.find(
            {
                "kind": FILE_ANALYSIS_JOB_KIND,
                "status": "queued",
            }
        )
        async for job in cursor:
            job_id = job["job_id"]
            async with TASKS_LOCK:
                if job_id in ACTIVE_TASKS:
                    continue
            return job
        return None

    async def _execute_bounded(
        self,
        job_id: str,
        repository_id,
        user_id,
    ) -> None:
        from app.intelligence.jobs import (
            ACTIVE_TASKS,
            TASKS_LOCK,
            _run_file_analysis_job,
        )

        async with TASKS_LOCK:
            ACTIVE_TASKS[job_id] = asyncio.current_task()
        try:
            await _run_file_analysis_job(job_id, repository_id, user_id)
        finally:
            async with TASKS_LOCK:
                ACTIVE_TASKS.pop(job_id, None)


# Module-level singleton -- created at import, started/stopped in lifespan.
scheduler = FileAnalysisScheduler(max_concurrent=3)


def configure_scheduler(max_concurrent: int) -> None:
    """Update the concurrency bound before start(). Called from lifespan."""
    scheduler._max_concurrent = max(1, max_concurrent)
