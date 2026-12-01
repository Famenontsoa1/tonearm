"""The HTTP side: a JSON API, the event stream and the browser UI's files (see docs/architecture.md)."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlencode, parse_qsl

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .. import __version__
from . import auth
from .events import EventHub
from .jobmanager import JOB_KINDS, JobManager
from .state import Library, OutsideRoots, album_cover

STATIC_DIR = Path(__file__).with_name("static")

PLACEHOLDER = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tonearm</title>
<style>
body{margin:0;font:16px/1.5 system-ui,sans-serif;background:#F6F4EF;color:#1F1D1A}
main{max-width:36rem;margin:12vh auto;padding:0 16px}
h1{font-size:1.6rem;margin:0 0 .5rem}code{background:#0001;padding:.1em .3em;border-radius:4px}
a{color:#0F766E}
@media (prefers-color-scheme:dark){body{background:#16140F;color:#EDE9E1}a{color:#5EC8BC}code{background:#fff1}}
</style></head>
<body><main>
<h1>Tonearm is running</h1>
<p>The server works, but the browser interface isn't built yet. Until it is, you can look at the
library as JSON at <a href="/api/library">/api/library</a> and follow progress at
<a href="/api/events">/api/events</a>.</p>
<p>Stop the server with <code>Ctrl+C</code> in the terminal where you started <code>tonearm web</code>.</p>
</main></body></html>
"""


class Guard:
    """ASGI middleware that applies the rules in auth.py to every request."""

    def __init__(self, app, *, require_token: bool, loopback_only_hosts: bool):
        self.app = app
        self.require_token = require_token
        self.loopback_only_hosts = loopback_only_hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        method = scope["method"]
        host = headers.get("host", "")

        if self.loopback_only_hosts and not auth.is_loopback(_hostname(host)):
            return await _send(scope, receive, send, _error("This server only answers on localhost.", 403))

        if method not in ("GET", "HEAD", "OPTIONS"):
            origin = headers.get("origin")
            if origin and origin.split("://", 1)[-1] != host:
                return await _send(scope, receive, send, _error("Requests from other sites aren't allowed.", 403))
            if method in ("POST", "PUT") and not headers.get("content-type", "").startswith("application/json"):
                return await _send(scope, receive, send, _error("Send JSON (Content-Type: application/json).", 415))

        if self.require_token:
            query = dict(parse_qsl(scope.get("query_string", b"").decode("latin-1")))
            given = query.get("token")
            if given and auth.token_matches(given):
                if method == "GET" and not scope["path"].startswith("/api/"):
                    # First visit with the token in the address: keep it in a cookie and clean the address.
                    rest = {k: v for k, v in query.items() if k != "token"}
                    url = scope["path"] + (f"?{urlencode(rest)}" if rest else "")
                    resp = RedirectResponse(url, status_code=303)
                    resp.set_cookie(auth.COOKIE, given, httponly=True, samesite="strict", max_age=400 * 86400)
                    return await _send(scope, receive, send, resp)
            else:
                cookie = _cookie(headers.get("cookie", ""), auth.COOKIE)
                bearer = headers.get("authorization", "")
                bearer = bearer[7:] if bearer.lower().startswith("bearer ") else ""
                if not (auth.token_matches(cookie) or auth.token_matches(bearer)):
                    return await _send(scope, receive, send, _error(
                        "This Tonearm server needs its access token. Open the address it printed when it "
                        "started, or start it with --new-token to get a new one.", 401))
        return await self.app(scope, receive, send)


def _hostname(host: str) -> str:
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def _cookie(header: str, name: str) -> str | None:
    for part in header.split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return None


async def _send(scope, receive, send, response: Response):
    await response(scope, receive, send)


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise _BadRequest("The request body isn't valid JSON.")
    if not isinstance(data, dict):
        raise _BadRequest("Send a JSON object.")
    return data


class _BadRequest(Exception):
    pass


def _str_list(data: dict, key: str) -> list[str]:
    v = data.get(key, [])
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise _BadRequest(f"'{key}' must be a list of strings.")
    return v


MAX_COVER_SIZE = 2000


def scale_image(data: bytes, mime: str, size: int) -> tuple[bytes, str]:
    """Shrink a cover to fit `size` pixels when Pillow is installed; otherwise send it as it is."""
    try:
        from PIL import Image
    except ImportError:
        return data, mime
    import io
    size = max(16, min(size, MAX_COVER_SIZE))
    try:
        with Image.open(io.BytesIO(data)) as im:
            if max(im.size) <= size:
                return data, mime
            im.thumbnail((size, size))
            out = io.BytesIO()
            if im.mode in ("RGBA", "LA", "P"):
                im.save(out, "PNG")
                return out.getvalue(), "image/png"
            im.convert("RGB").save(out, "JPEG", quality=88)
            return out.getvalue(), "image/jpeg"
    except Exception:
        return data, mime


def create_app(library: Library, jobs: JobManager, *, require_token: bool = False,
               loopback_only_hosts: bool = True, static_dir: Path = STATIC_DIR) -> Starlette:
    hub: EventHub = library.hub

    async def index(request: Request):
        page = static_dir / "index.html"
        if page.is_file():
            return HTMLResponse(page.read_text(encoding="utf-8"))
        return HTMLResponse(PLACEHOLDER)

    async def status(request: Request):
        return JSONResponse({"version": __version__, "roots": [str(r) for r in library.roots],
                             "library_version": library.version, "jobs": jobs.snapshot(),
                             "listeners": hub.listeners})

    async def get_library(request: Request):
        return JSONResponse(await run_in_threadpool(library.snapshot))

    async def add(request: Request):
        paths = _str_list(await _body(request), "paths")
        if not paths:
            raise _BadRequest("Give at least one folder or file in 'paths'.")
        ids = await run_in_threadpool(library.add, paths)
        msg = f"Added {len(ids)} file{'' if len(ids) == 1 else 's'}." if ids \
            else "No new audio, video or cue files there."
        return JSONResponse({"added": ids, "message": msg})

    async def remove(request: Request):
        ids = _str_list(await _body(request), "ids")
        if jobs.busy:
            return _error("Wait for the current job to finish before removing files.", 409)
        n = await run_in_threadpool(library.remove, ids)
        return JSONResponse({"removed": n, "message": f"Removed {n} file{'' if n == 1 else 's'} from Tonearm. "
                                                      "The files are still on disk."})

    async def browse(request: Request):
        return JSONResponse(await run_in_threadpool(library.browse, request.query_params.get("path")))

    async def get_item(request: Request):
        it = library.get(request.path_params["id"])
        if it is None:
            return _error("No file with that ID. It may have been removed.", 404)
        return JSONResponse(library.item_json(it))

    async def cover(request: Request):
        album = library.album(request.path_params["id"])
        if album is None:
            return _error("No album with that ID. The library may have changed; reload it.", 404)
        size = request.query_params.get("size")
        try:
            size_px = int(size) if size else None
        except ValueError:
            return _error("'size' must be a number of pixels.", 400)
        found = await run_in_threadpool(album_cover, album)
        if found is None:
            return _error("This album has no cover art. Use its 'art' colours for generated artwork.", 404)
        data, mime = found
        if size_px:
            data, mime = await run_in_threadpool(scale_image, data, mime, size_px)
        return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=31536000, immutable"})

    async def start_job(request: Request):
        kind = request.path_params["kind"]
        make = JOB_KINDS.get(kind)
        if make is None:
            return _error(f"There is no '{kind}' job. Available: {', '.join(sorted(JOB_KINDS))}.", 404)
        data = await _body(request)
        ids = _str_list(data, "ids")
        for aid in _str_list(data, "albums"):
            album = library.album(aid)
            if album is None:
                return _error("No album with that ID. The library may have changed; reload it.", 404)
            ids.extend(i.extra.get("id") for i in album.items)
        items = [library.get(i) for i in dict.fromkeys(ids)]
        if any(i is None for i in items):
            return _error("Some files aren't in the library any more. Reload it and try again.", 404)
        if not items:
            return _error("Pick some files or albums first ('ids' or 'albums').", 400)
        spec = make(library, items)
        job_id = jobs.submit(spec)
        queued = any(q["id"] == job_id for q in jobs.snapshot()["queue"])
        return JSONResponse({"id": job_id, "title": spec.title, "queued": queued}, status_code=202)

    async def list_jobs(request: Request):
        return JSONResponse(jobs.snapshot())

    async def stop(request: Request):
        stopped = jobs.stop()
        return JSONResponse({"stopped": stopped, "message": "Stopping…" if stopped else "Nothing is running."})

    async def events(request: Request):
        hello = {"version": __version__, "library_version": library.version, "jobs": jobs.snapshot()}
        return StreamingResponse(hub.stream(hello), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    routes = [
        Route("/", index),
        Route("/api/status", status),
        Route("/api/library", get_library),
        Route("/api/library/add", add, methods=["POST"]),
        Route("/api/library/items", remove, methods=["DELETE"]),
        Route("/api/browse", browse),
        Route("/api/items/{id}", get_item),
        Route("/api/albums/{id}/cover", cover),
        Route("/api/jobs", list_jobs),
        Route("/api/jobs/current", stop, methods=["DELETE"]),
        Route("/api/jobs/{kind}", start_job, methods=["POST"]),
        Route("/api/events", events),
    ]
    if (static_dir / "assets").is_dir():
        routes.append(Mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets"))

    async def bad_request(request, exc):
        return _error(str(exc), 400)

    async def outside(request, exc):
        return _error(str(exc), 403)

    async def missing(request, exc):
        return _error(str(exc) or "Not found.", 404)

    app = Starlette(routes=routes, exception_handlers={_BadRequest: bad_request, OutsideRoots: outside,
                                                       FileNotFoundError: missing, NotADirectoryError: missing})
    app.state.library, app.state.jobs = library, jobs
    app.add_middleware(Guard, require_token=require_token, loopback_only_hosts=loopback_only_hosts)
    return app
