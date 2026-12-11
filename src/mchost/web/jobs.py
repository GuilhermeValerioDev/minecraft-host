"""Background jobs for long operations.

Routes submit a job and render immediately. The job runs in a thread pool and
publishes ``job`` events through the hub when it starts, finishes, fails, or
makes progress (throttled); the browser refreshes on those events and shows
the result in the instance's activity area.
"""

from __future__ import annotations

import itertools
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from .events import EventHub

MAX_FINISHED = 50
PROGRESS_INTERVAL = 0.5


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    """One background operation, shown in the dashboard's activity area."""

    id: str
    kind: str
    label: str
    slug: str | None = None
    status: str = "running"  # running | done | error
    detail: str = ""
    error: str = ""
    progress: tuple[int, int] | None = None
    progress_text: str = ""
    created_at: str = field(default_factory=_now)
    finished_at: str | None = None
    hub: EventHub | None = field(default=None, repr=False)
    _last_progress: float = field(default=-999.0, repr=False)

    def set_progress(self, done: int, total: int, text: str | None = None) -> None:
        self.progress = (int(done), max(0, int(total)))
        if text is not None:
            self.progress_text = text
        now = time.monotonic()
        if self.hub is not None and now - self._last_progress >= PROGRESS_INTERVAL:
            self._last_progress = now
            self.hub.publish("job", job=self.public())

    def note(self, text: str) -> None:
        self.detail = text

    def public(self) -> dict[str, object]:
        """The subset of fields the browser needs."""
        data: dict[str, object] = {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "slug": self.slug,
            "status": self.status,
            "detail": self.detail,
            "error": self.error,
        }
        if self.progress is not None:
            data["progress"] = self.progress
            data["progress_text"] = self.progress_text
        return data


class JobManager:
    """Runs ``fn(job)`` callables in a worker thread and tracks their state."""

    def __init__(self, hub: EventHub, max_workers: int = 4) -> None:
        self.hub = hub
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="mchost-job"
        )
        self._counter = itertools.count(1)
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}

    # -- submission ---------------------------------------------------------

    def submit(self, kind: str, label: str, fn: Callable[[Job], object], *, slug: str | None = None) -> Job:
        job = Job(id=f"{kind}-{next(self._counter)}", kind=kind, label=label, slug=slug, hub=self.hub)
        with self._lock:
            self._jobs[job.id] = job
        self.hub.publish("job", job=job.public())
        self._executor.submit(self._run, job, fn)
        return job

    def _run(self, job: Job, fn: Callable[[Job], object]) -> None:
        try:
            result = fn(job)
        except Exception as exc:  # noqa: BLE001 - jobs must never kill the thread silently
            job.status = "error"
            job.error = str(exc) or type(exc).__name__
            job.finished_at = _now()
            traceback.print_exc()
        else:
            job.status = "done"
            if isinstance(result, str):
                job.detail = result
            job.finished_at = _now()
        finally:
            self._prune()
            self.hub.publish("job", job=job.public())

    def _prune(self) -> None:
        with self._lock:
            finished = [job for job in self._jobs.values() if job.status != "running"]
            finished.sort(key=lambda job: job.created_at)
            for stale in finished[:-MAX_FINISHED]:
                self._jobs.pop(stale.id, None)

    # -- queries ------------------------------------------------------------

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def active(self, slug: str | None = None) -> list[Job]:
        with self._lock:
            return [
                job
                for job in self._jobs.values()
                if job.status == "running" and (slug is None or job.slug == slug)
            ]

    def last_for(self, slug: str) -> Job | None:
        """The most recent job for a slug, any status."""
        with self._lock:
            relevant = [job for job in self._jobs.values() if job.slug == slug]
        if not relevant:
            return None
        relevant.sort(key=lambda job: (job.created_at, job.id), reverse=True)
        return relevant[0]
