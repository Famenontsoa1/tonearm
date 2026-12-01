"""Tonearm's web version: a small server on this computer that a browser talks to.

Start it with `tonearm web`. It needs the extra packages from `pip install "tonearm[web]"`.
"""

from __future__ import annotations

import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

DEFAULT_PORT = 8710
PORT_TRIES = 20


class MissingWebPackages(RuntimeError):
    pass


def check_packages() -> None:
    from importlib.util import find_spec
    missing = [name for name in ("starlette", "uvicorn") if find_spec(name) is None]
    if missing:
        raise MissingWebPackages(
            f"The web version needs packages that aren't installed ({', '.join(missing)}). "
            'Install them with: pip install "tonearm[web]"')


def bind(host: str, port: int) -> socket.socket:
    """A listening socket on the first free port from `port` (any free port when 0)."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    last: OSError | None = None
    for p in ([0] if port == 0 else range(port, port + PORT_TRIES)):
        sock = socket.socket(family, socket.SOCK_STREAM)
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, p))
        except OSError as e:
            sock.close()
            last = e
            continue
        sock.listen(128)
        sock.set_inheritable(True)
        return sock
    raise OSError(f"Couldn't listen on {host} ports {port}–{port + PORT_TRIES - 1}: {last}. "
                  "Pick another with --port.")


def url_for(host: str, port: int) -> str:
    shown = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    if ":" in shown:
        shown = f"[{shown}]"
    return f"http://{shown}:{port}/"


def run(host: str = "127.0.0.1", port: int = DEFAULT_PORT, *, roots: list[str] | None = None,
        open_browser: bool = True, new_token: bool = False, say=print) -> int:
    """Start the server and block until Ctrl+C."""
    check_packages()
    import uvicorn

    from ..settings import Settings
    from . import auth
    from .app import create_app
    from .events import EventHub
    from .jobmanager import JobManager
    from .state import Library

    local = auth.is_loopback(host)
    token = None
    if not local:
        token = auth.ensure_token(new=new_token)

    s = Settings.load()
    root_paths = [Path(r).expanduser() for r in (roots or [str(Path.home())])]
    for r in root_paths:
        if not r.is_dir():
            raise OSError(f"{r} isn't a folder. Give folders the server may open with --root.")
    hub = EventHub()
    library = Library(hub, root_paths)
    jobs = JobManager(library, workers=s.jobs)
    app = create_app(library, jobs, require_token=not local, loopback_only_hosts=local)

    sock = bind(host, port)
    actual_port = sock.getsockname()[1]
    url = url_for(host, actual_port)
    config = uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=2, lifespan="off")
    server = uvicorn.Server(config)

    say(f"Tonearm is running at {url}")
    say("Folders it may open: " + ", ".join(str(r) for r in library.roots))
    if not local:
        if token:
            say(f"Access token (shown only this once): {token}")
            say(f"Open this address on the device you'll use: {url}?token={token}")
        else:
            say("Browsers need the access token shown the first time this server started. "
                "Lost it? Start again with --new-token.")
    say("Press Ctrl+C to stop.")

    threading.Thread(target=library.restore, name="tonearm-restore", daemon=True).start()

    if open_browser:
        def opener():
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            webbrowser.open(url + (f"?token={token}" if token else ""))
        threading.Thread(target=opener, daemon=True).start()

    try:
        server.run(sockets=[sock])
    finally:
        jobs.stop()
        jobs.wait(5)
        library.close()
        sock.close()
    say("Tonearm stopped.")
    return 0
