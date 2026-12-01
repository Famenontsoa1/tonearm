"""Running batches of file jobs in parallel with progress, logging and cancellation."""

from __future__ import annotations

import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .tools import Cancelled, CancelToken, ToolError, ToolNotFound


@dataclass
class JobContext:
    cancel: CancelToken = field(default_factory=CancelToken)
    progress_cb: Callable[[float], None] | None = None
    log_cb: Callable[[str], None] | None = None

    def progress(self, fraction: float) -> None:
        if self.progress_cb:
            self.progress_cb(max(0.0, min(1.0, fraction)))

    def log(self, message: str) -> None:
        if self.log_cb:
            self.log_cb(message)

    def check(self) -> None:
        self.cancel.check()


@dataclass
class Job:
    label: str
    fn: Callable[[JobContext], object]
    path: Path | None = None


@dataclass
class JobResult:
    job: Job
    ok: bool = False
    value: object = None
    error: str | None = None
    cancelled: bool = False
    skipped: bool = False


class Skipped(Exception):
    """A job decided there was nothing to do (e.g. output exists and policy is 'skip')."""


# on_event(kind, index, payload)
#   kinds: "start", "progress" (float), "log" (str), "done" (JobResult), "overall" (float)
EventCallback = Callable[[str, int, object], None]


class BatchRunner:
    def __init__(self, workers: int = 2, cancel: CancelToken | None = None):
        self.workers = max(1, int(workers))
        self.cancel = cancel or CancelToken()
        self._progress: dict[int, float] = {}
        self._lock = threading.Lock()

    def run(self, jobs: list[Job], on_event: EventCallback | None = None) -> list[JobResult]:
        results: list[JobResult | None] = [None] * len(jobs)
        n = len(jobs)

        def emit(kind, index, payload):
            if on_event:
                try:
                    on_event(kind, index, payload)
                except Exception:  # a UI callback must never kill a worker
                    traceback.print_exc()

        def overall():
            with self._lock:
                total = sum(self._progress.values())
            emit("overall", -1, total / n if n else 1.0)

        def work(i: int, job: Job) -> JobResult:
            res = JobResult(job)
            if self.cancel.cancelled:
                res.cancelled = True
                emit("done", i, res)
                return res
            emit("start", i, None)

            def prog(f: float) -> None:
                with self._lock:
                    self._progress[i] = f
                emit("progress", i, f)
                overall()

            ctx = JobContext(self.cancel, prog, lambda m: emit("log", i, m))
            try:
                res.value = job.fn(ctx)
                res.ok = True
            except Skipped as e:
                res.ok, res.skipped, res.error = True, True, str(e) or "skipped"
            except Cancelled:
                res.cancelled = True
                res.error = "cancelled"
            except (ToolError, ToolNotFound, OSError, ValueError, RuntimeError) as e:
                res.error = str(e)
            except Exception as e:  # unexpected: keep the trace in the log
                res.error = f"{type(e).__name__}: {e}"
                emit("log", i, traceback.format_exc())
            with self._lock:
                self._progress[i] = 1.0
            overall()
            emit("done", i, res)
            return res

        if self.workers == 1 or n <= 1:
            for i, job in enumerate(jobs):
                results[i] = work(i, job)
        else:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                futures = [pool.submit(work, i, job) for i, job in enumerate(jobs)]
                for i, fut in enumerate(futures):
                    results[i] = fut.result()
        return [r for r in results if r is not None]


def summarize(results: list[JobResult]) -> str:
    ok = sum(1 for r in results if r.ok and not r.skipped)
    skipped = sum(1 for r in results if r.skipped)
    failed = sum(1 for r in results if not r.ok and not r.cancelled)
    cancelled = sum(1 for r in results if r.cancelled)
    parts = [f"{ok} done"]
    if skipped:
        parts.append(f"{skipped} skipped")
    if failed:
        parts.append(f"{failed} failed")
    if cancelled:
        parts.append(f"{cancelled} cancelled")
    return ", ".join(parts)
