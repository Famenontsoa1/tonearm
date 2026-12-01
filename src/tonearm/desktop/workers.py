"""Running work off the UI thread and reporting back with Qt signals."""

from __future__ import annotations

import traceback
from typing import Callable

from PySide6.QtCore import QThread, Signal

from ..jobs import BatchRunner, Job, JobResult
from ..tools import Cancelled, CancelToken


class BatchThread(QThread):
    """Prepare jobs (may probe files, so it runs here too), then run them in parallel."""

    prepared = Signal(list)                 # list[(item, Job)]
    job_started = Signal(int)
    job_progress = Signal(int, float)
    job_log = Signal(int, str)
    job_done = Signal(int, object)          # JobResult
    overall = Signal(float)
    failed = Signal(str)
    log = Signal(str)

    def __init__(self, prepare: Callable[[CancelToken, Callable[[str], None]], list], workers: int, parent=None):
        super().__init__(parent)
        self._prepare = prepare
        self.workers = workers
        self.cancel = CancelToken()
        self.pairs: list = []
        self.results: list[JobResult] = []

    def stop(self) -> None:
        self.cancel.cancel()

    def run(self) -> None:
        try:
            self.pairs = self._prepare(self.cancel, self.log.emit)
        except Cancelled:
            return
        except Exception as e:
            self.log.emit(traceback.format_exc())
            self.failed.emit(str(e))
            return
        self.prepared.emit(self.pairs)
        jobs = [job for _, job in self.pairs]
        if not jobs:
            return

        def on_event(kind, i, payload):
            if kind == "start":
                self.job_started.emit(i)
            elif kind == "progress":
                self.job_progress.emit(i, float(payload))
            elif kind == "log":
                self.job_log.emit(i, str(payload))
            elif kind == "done":
                self.job_done.emit(i, payload)
            elif kind == "overall":
                self.overall.emit(float(payload))

        self.results = BatchRunner(self.workers, self.cancel).run(jobs, on_event)


class TaskThread(QThread):
    """Run one function in the background (lookups, spectrograms...)."""

    progress = Signal(float)
    log = Signal(str)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable, parent=None):
        super().__init__(parent)
        self._fn = fn
        self.cancel = CancelToken()

    def stop(self) -> None:
        self.cancel.cancel()

    def run(self) -> None:
        from ..jobs import JobContext
        ctx = JobContext(self.cancel, self.progress.emit, self.log.emit)
        try:
            self.succeeded.emit(self._fn(ctx))
        except Cancelled:
            self.failed.emit("Stopped.")
        except Exception as e:
            self.log.emit(traceback.format_exc())
            self.failed.emit(str(e))


def make_job(label: str, fn: Callable, path=None) -> Job:
    return Job(label, fn, path)
