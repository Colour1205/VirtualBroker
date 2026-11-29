"""Runs long lab calculations on background threads and lets the web server poll their progress."""
from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from typing import Any, Callable

from backend.app.backtesting.optimizer import LabCancelled

FINISHED = ("done", "error", "cancelled")


class _Job:
    def __init__(self, job_id: str, kind: str, fn: Callable):
        self.id, self.kind, self.fn = job_id, kind, fn
        self.status = "queued"
        self.done = self.total = 0
        self.note = ""  # what the job is doing right now, e.g. "Downloading history"
        self.result: Any = None
        self.error: str | None = None
        self.created = time.time()
        self.cancel = threading.Event()
        self.finished_seq = 0


class JobManager:
    def __init__(self, max_workers: int = 2, keep: int = 25):
        self.max_workers, self.keep = max_workers, keep
        self._jobs: dict[str, _Job] = {}
        self._queue: deque[_Job] = deque()
        self._running = 0
        self._seq = 0
        self._changed = threading.Condition()

    def submit(self, kind: str, fn: Callable[[Callable[[int, int], None], threading.Event], Any]) -> str:
        job = _Job(uuid.uuid4().hex[:12], kind, fn)
        with self._changed:
            self._jobs[job.id] = job
            self._queue.append(job)
            self._dispatch()
        return job.id

    def get(self, job_id: str) -> dict | None:
        with self._changed:
            job = self._jobs.get(job_id)
            return self._snapshot(job, with_result=True) if job else None

    def list(self) -> list[dict]:
        """Newest first. Results are left out; fetch them with ``get``."""
        with self._changed:
            jobs = sorted(self._jobs.values(), key=lambda j: j.created, reverse=True)
            return [self._snapshot(job, with_result=False) for job in jobs]

    def cancel(self, job_id: str) -> bool:
        with self._changed:
            job = self._jobs.get(job_id)
            if job is None or job.status in FINISHED:
                return False
            job.cancel.set()
            if job.status == "queued":
                self._queue.remove(job)
                self._finish(job, "cancelled")
            return True

    def wait(self, job_id: str, timeout: float = 30.0) -> dict | None:
        """Block until the job finishes (used by tests and scripts)."""
        deadline = time.monotonic() + timeout
        with self._changed:
            while job_id in self._jobs and self._jobs[job_id].status not in FINISHED:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._changed.wait(left)
        return self.get(job_id)

    def _dispatch(self) -> None:  # call with the lock held
        while self._queue and self._running < self.max_workers:
            job = self._queue.popleft()
            job.status = "running"
            self._running += 1
            threading.Thread(target=self._run, args=(job,), daemon=True).start()

    def _run(self, job: _Job) -> None:
        def progress(done: int, total: int) -> None:
            with self._changed:
                job.done, job.total = done, total

        def note(text: str) -> None:
            with self._changed:
                job.note = text
        progress.note = note  # long jobs may label their phases; plain callbacks simply do not have this

        status, result, error = "done", None, None
        try:
            result = job.fn(progress, job.cancel)
        except LabCancelled:
            status = "cancelled"
        except ValueError as exc:
            status, error = "error", str(exc)
        except Exception as exc:  # a job must never take the server down
            status, error = "error", f"Unexpected error: {type(exc).__name__}: {exc}"
        with self._changed:
            job.result, job.error = result, error
            self._running -= 1
            self._finish(job, status)
            self._dispatch()

    def _finish(self, job: _Job, status: str) -> None:  # call with the lock held
        job.status = status
        self._seq += 1
        job.finished_seq = self._seq
        finished = sorted((j for j in self._jobs.values() if j.status in FINISHED), key=lambda j: j.finished_seq)
        for old in finished[:max(0, len(finished) - self.keep)]:
            del self._jobs[old.id]
        self._changed.notify_all()

    @staticmethod
    def _snapshot(job: _Job, with_result: bool) -> dict:
        data = {"id": job.id, "kind": job.kind, "status": job.status,
                "progress": {"done": job.done, "total": job.total, "note": job.note}, "error": job.error, "created": job.created}
        if with_result:
            data["result"] = job.result
        return data
