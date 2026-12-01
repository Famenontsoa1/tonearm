"""Who may talk to the server.

On 127.0.0.1 (the default) only pages served by this server may call it: the Host header must be a
loopback name (stops DNS-rebinding pages) and changes need a same-origin JSON request (stops other sites
posting to it). On any other address an access token is required too. It is generated on first start,
shown once, and only its hash is kept. The browser gets it once in the address and keeps it in a cookie.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets
from pathlib import Path

from ..settings import config_dir

COOKIE = "tonearm_token"
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1", "[::1]"}


def is_loopback(host: str) -> bool:
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def token_path() -> Path:
    return config_dir() / "web-token"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def ensure_token(new: bool = False) -> str | None:
    """Make a token if there is none (or `new`). Returns it when it was just made, else None."""
    p = token_path()
    if p.exists() and not new:
        return None
    token = secrets.token_urlsafe(24)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(_digest(token) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)
    return token


def token_matches(token: str | None) -> bool:
    if not token:
        return False
    try:
        stored = token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return bool(stored) and hmac.compare_digest(stored, _digest(token))
