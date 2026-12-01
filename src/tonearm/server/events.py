"""Server-Sent Events: one hub that worker threads publish to and every open browser tab listens on."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import AsyncIterator

KEEPALIVE_SECONDS = 15.0
QUEUE_SIZE = 2000


class _Subscriber:
    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self.lagged = False

    def put(self, message: str) -> None:
        """Runs on the subscriber's event loop."""
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            # A tab that stops reading must not hold up the others: it gets a "resync" instead.
            self.lagged = True


class EventHub:
    """Thread-safe fan-out of events to every connected event stream."""

    def __init__(self):
        self._subs: set[_Subscriber] = set()
        self._lock = threading.Lock()
        self._next_id = 0

    @property
    def listeners(self) -> int:
        with self._lock:
            return len(self._subs)

    def publish(self, kind: str, data: object) -> None:
        """Send an event to every listener. Safe to call from any thread."""
        with self._lock:
            self._next_id += 1
            message = format_event(kind, data, self._next_id)
            subs = list(self._subs)
        for sub in subs:
            try:
                sub.loop.call_soon_threadsafe(sub.put, message)
            except RuntimeError:  # that loop has closed: the connection is gone
                self._drop(sub)

    def _drop(self, sub: _Subscriber) -> None:
        with self._lock:
            self._subs.discard(sub)

    async def stream(self, hello: dict | None = None, keepalive: float = KEEPALIVE_SECONDS) -> AsyncIterator[str]:
        """The text of an event stream for one connection, until the client goes away."""
        sub = _Subscriber(asyncio.get_running_loop())
        with self._lock:
            self._subs.add(sub)
        try:
            yield "retry: 2000\n\n"
            yield format_event("hello", hello or {})
            while True:
                if sub.lagged:
                    sub.lagged = False
                    while not sub.queue.empty():
                        sub.queue.get_nowait()
                    yield format_event("resync", {"reason": "Too many events were missed; reload the library."})
                    continue
                try:
                    message = await asyncio.wait_for(sub.queue.get(), timeout=keepalive)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield message
        finally:
            self._drop(sub)


def format_event(kind: str, data: object, event_id: int | None = None) -> str:
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {kind}\ndata: {body}\n\n"
