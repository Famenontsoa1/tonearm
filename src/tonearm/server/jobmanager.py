"""Jobs for the web version: one at a time, a queue, Stop. Mirrors MainWindow.run_batch in the desktop app.

Every change is published on the event stream, so all open tabs show the same job bar and statuses.
"""

from __future__ import annotations

import itertools
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable

from ..jobs import BatchRunner, Job, JobResult
from ..library import FileItem, auth_to_dict, integrity_to_dict, status_from_checks
from ..tools import Cancelled, CancelToken
from .state import Library

# prepare(cancel) -> [(item, Job)]; describe(result, item) -> (status, level[, detail]); summarize(state) -> str
Prepare = Callable[[CancelToken], list]
Describe = Callable[[JobResult, FileItem], tuple]
Summarize = Callable[[dict], str]


@dataclass
class JobSpec:
    kind: str
    title: str                       # "Checking quality"
    prepare: Prepare
    describe: Describe
    done_title: str = ""             # "Quality check finished"
    working: str = "Working…"
    summarize: Summarize | None = None
    id: str = ""


@dataclass
class _Run:
    spec: JobSpec
    cancel: CancelToken = field(default_factory=CancelToken)
    pairs: list = field(default_factory=list)
    finished: int = 0
    ok: int = 0
    failed: int = 0
    skipped: int = 0
    stopped: int = 0
    verified: int = 0
    overall: float = 0.0
    current: str = ""
    results: list = field(default_factory=list)
    started: float = field(default_factory=time.monotonic)

    def caption(self) -> str:
        n, f = len(self.pairs), self.finished
        text = f"{f} of {n} done"
        if self.verified and self.verified == f:
            text += ", verified bit-perfect" if f == 1 else (", both verified bit-perfect" if f == 2
                                                              else ", all verified bit-perfect")
        if self.failed:
            text += f", {self.failed} failed"
        if self.skipped:
            text += f", {self.skipped} skipped"
        return text

    def json(self) -> dict:
        return {"id": self.spec.id, "kind": self.spec.kind, "title": self.spec.title, "total": len(self.pairs),
                "finished": self.finished, "overall": round(self.overall, 4), "current": self.current,
                "caption": self.caption()}


class JobManager:
    def __init__(self, library: Library, workers: int = 2):
        self.library = library
        self.hub = library.hub
        self.workers = workers
        self._lock = threading.Lock()
        self._queue: list[JobSpec] = []
        self._run: _Run | None = None
        self._ids = itertools.count(1)

    # ------------------------------------------------------------------ public

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._run is not None

    def submit(self, spec: JobSpec) -> str:
        spec.id = f"job-{next(self._ids)}"
        with self._lock:
            if self._run is not None:
                self._queue.append(spec)
                queued = True
            else:
                self._run = _Run(spec)
                queued = False
        if queued:
            self.hub.publish("job.queued", {"id": spec.id, "kind": spec.kind, "title": spec.title,
                                            "message": f"{spec.title} will start when the current job finishes."})
        else:
            self._start()
        return spec.id

    def stop(self) -> bool:
        """Stop the running job and clear the queue (like the desktop's Stop)."""
        with self._lock:
            dropped, self._queue = self._queue, []
            run = self._run
        for spec in dropped:
            self.hub.publish("job.dropped", {"id": spec.id, "title": spec.title})
        if run is None:
            return bool(dropped)
        run.cancel.cancel()
        return True

    def snapshot(self) -> dict:
        with self._lock:
            run = self._run
            queue = list(self._queue)
        return {"current": run.json() if run else None,
                "queue": [{"id": s.id, "kind": s.kind, "title": s.title} for s in queue]}

    def wait(self, timeout: float = 30.0) -> bool:
        """Block until nothing is running or queued (tests and shutdown)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self.busy:
                return True
            time.sleep(0.02)
        return False

    # ------------------------------------------------------------------ running

    def _start(self) -> None:
        with self._lock:
            run = self._run
        assert run is not None
        threading.Thread(target=self._work, args=(run,), name=f"tonearm-{run.spec.id}", daemon=True).start()

    def _work(self, run: _Run) -> None:
        spec, lib = run.spec, self.library
        self.hub.publish("job.started", run.json())
        error = None
        try:
            run.pairs = spec.prepare(run.cancel)
        except Cancelled:
            run.pairs = []
        except Exception as e:
            traceback.print_exc()
            error = str(e)
            run.pairs = []
        for it, _ in run.pairs:
            lib.set_status(it, "Waiting", "idle")
        self.hub.publish("job.progress", run.json())

        last = {"overall": -1}

        def on_event(kind, i, payload):
            if kind == "start":
                it = run.pairs[i][0]
                run.current = it.name
                lib.set_status(it, spec.working, "busy")
                self.hub.publish("job.progress", run.json())
            elif kind == "progress":
                it = run.pairs[i][0]
                pct = int(float(payload) * 100)
                if it.status != f"{spec.working.rstrip('…')}, {pct}%":
                    lib.set_status(it, f"{spec.working.rstrip('…')}, {pct}%", "busy")
            elif kind == "overall":
                run.overall = float(payload)
                pct = int(run.overall * 100)
                if pct != last["overall"]:
                    last["overall"] = pct
                    self.hub.publish("job.progress", run.json())
            elif kind == "log":
                self.hub.publish("job.log", {"id": spec.id, "file": run.pairs[i][0].name, "text": str(payload)})
            elif kind == "done":
                self._done(run, run.pairs[i][0], payload)

        if run.pairs and not run.cancel.cancelled:
            BatchRunner(self.workers, run.cancel).run([job for _, job in run.pairs], on_event)
        elif run.cancel.cancelled:
            for it, _ in run.pairs:
                run.stopped += 1
                lib.set_status(it, "Stopped", "idle")

        lib.cache.save()
        lib.changed()
        self._finish(run, error)

    def _done(self, run: _Run, it: FileItem, res: JobResult) -> None:
        lib = self.library
        run.finished += 1
        if res.cancelled:
            run.stopped += 1
            lib.set_status(it, "Stopped", "idle")
        elif res.skipped:
            run.skipped += 1
            lib.set_status(it, f"Skipped: {res.error}", "warn")
        elif res.ok:
            run.ok += 1
            try:
                out = tuple(run.spec.describe(res, it))
            except Exception as e:  # never let a status message break the batch
                out = (f"Done ({e})", "ok")
            if out[0] == "Verified bit-perfect":
                run.verified += 1
            run.results.append((it, out))
            lib.set_status(it, *out)
        else:
            run.failed += 1
            lib.set_status(it, f"Failed: {res.error}", "error", res.error or "")
        self.hub.publish("job.progress", run.json())

    def _finish(self, run: _Run, error: str | None) -> None:
        spec = run.spec
        n = len(run.pairs)
        st = {"pairs": run.pairs, "finished": run.finished, "ok": run.ok, "failed": run.failed,
              "skipped": run.skipped, "stopped": run.stopped, "verified": run.verified, "results": run.results}
        if error:
            level, summary = "error", f"{spec.title} failed: {error}"
        elif not n:
            level, summary = "warn", "Nothing to do."
        else:
            level = "error" if run.failed else ("warn" if run.skipped or run.stopped or run.cancel.cancelled
                                                else "ok")
            summary = ""
            if spec.summarize is not None:
                try:
                    summary = spec.summarize(st)
                except Exception:
                    traceback.print_exc()
            if not summary:
                summary = run.caption()
            if run.cancel.cancelled:
                summary = f"Stopped. {summary}"
        title = "Stopped" if run.cancel.cancelled else (spec.done_title or spec.title)
        self.hub.publish("job.finished", {**run.json(), "done_title": title, "summary": summary, "level": level,
                                          "seconds": round(time.monotonic() - run.started, 2),
                                          "stopped": run.cancel.cancelled})
        with self._lock:
            self._run = None
            nxt = self._queue.pop(0) if self._queue else None
            if nxt is not None:
                self._run = _Run(nxt)
        if nxt is not None:
            self._start()


# ---------------------------------------------------------------------- the jobs the server offers so far


def media_items(items: list[FileItem]) -> list[FileItem]:
    """Audio and video files the tools can read: not SACD disc images, which only playback reads for now."""
    from ..library import is_sacd_item
    return [i for i in items if i.kind in ("audio", "video") and not is_sacd_item(i)]


def check_quality(lib: Library, items: list[FileItem]) -> JobSpec:
    """Fake-lossless / upsampling / padding check: same words as the desktop's Quality check."""
    from ..spectrum import analyze_authenticity
    media = media_items(items)

    def prepare(cancel):
        return [(it, Job(it.path.name, lambda ctx, it=it: analyze_authenticity(it.path, cancel=ctx.cancel),
                         it.path)) for it in media]

    def describe(res, it):
        a = res.value
        if a.verdict not in ("suspect", "upsampled", "padded"):
            it.checks.pop("reviewed", None)       # nothing left to review
        lib.set_checks(it, auth=auth_to_dict(a))
        status_from_checks(it)
        return it.status, it.level, it.detail

    def summarize(st):
        res = [it.checks.get("auth", {}).get("verdict") for it, _ in st["results"]]
        gen = res.count("genuine")
        lossy = res.count("lossy")
        dsd = res.count("dsd")
        flag = sum(1 for v in res if v in ("suspect", "upsampled", "padded"))
        other = len(res) - gen - lossy - dsd - flag
        parts = []
        if gen:
            parts.append(f"{gen} look{'s' if gen == 1 else ''} genuine")
        if lossy:
            parts.append(f"{lossy} lossy as expected")
        if dsd:
            parts.append(f"{dsd} DSD (check doesn't apply)")
        if other:
            parts.append(f"{other} can't tell")
        parts.append(f"{flag} worth a look")
        if st["failed"]:
            parts.append(f"{st['failed']} failed")
        return ", ".join(parts)

    return JobSpec("check", "Checking quality", prepare, describe, done_title="Quality check finished",
                   working="Checking…", summarize=summarize)


def verify_integrity(lib: Library, items: list[FileItem]) -> JobSpec:
    """Decode everything; for FLAC compare with the stored MD5. Same words as the desktop."""
    from ..verify import check_integrity
    media = media_items(items)

    def prepare(cancel):
        return [(it, Job(it.path.name, lambda ctx, it=it: check_integrity(it.path, cancel=ctx.cancel), it.path))
                for it in media]

    def describe(res, it):
        r = res.value
        lib.set_checks(it, integrity=integrity_to_dict(r))
        return r.summary(), "ok" if r.ok else "error"

    def summarize(st):
        bad = sum(1 for it, _ in st["results"] if not it.checks.get("integrity", {}).get("ok", True))
        good = len(st["results"]) - bad
        return f"{good} decode cleanly" + (f", {bad} damaged" if bad else "") + \
            (f", {st['failed']} couldn't be read" if st["failed"] else "")

    return JobSpec("verify", "Verifying integrity", prepare, describe, done_title="Integrity check finished",
                   working="Verifying…", summarize=summarize)


JOB_KINDS: dict[str, Callable[[Library, list[FileItem]], JobSpec]] = {
    "check": check_quality,
    "verify": verify_integrity,
}
