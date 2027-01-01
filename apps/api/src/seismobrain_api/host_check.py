"""
File: host_check.py
Description: Reject requests for unexpected Host names (DNS rebinding protection)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2027-01-01
Modified: 2027-01-01
Version: 0.1.0
Copyright: © 2027 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

from urllib.parse import urlsplit

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from seismobrain_api.config import Settings

_LOOPBACK = ("127.0.0.1", "localhost", "::1")
_WILDCARD_BINDS = ("0.0.0.0", "::")
# Probes reach these by IP address, and they return no user data.
_EXEMPT_PATHS = frozenset({"/health", "/ready"})


def allowed_hosts(settings: Settings) -> frozenset[str]:
    """Loopback names, the PUBLIC_URL and BIND_HOST names, and ALLOWED_HOSTS."""
    hosts = {*_LOOPBACK, urlsplit(settings.public_url).hostname or ""}
    if settings.bind_host not in _WILDCARD_BINDS:
        hosts.add(settings.bind_host)
    hosts.update(h.strip().strip("[]") for h in settings.allowed_hosts.split(","))
    return frozenset(h.lower() for h in hosts if h)


def _host_name(header: str) -> str:
    try:
        return urlsplit(f"//{header}").hostname or ""
    except ValueError:
        return ""


class HostCheckMiddleware:
    def __init__(self, app: ASGIApp, *, hosts: frozenset[str]) -> None:
        self.app = app
        self.hosts = hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] in ("http", "websocket")
            and "*" not in self.hosts
            and scope["path"] not in _EXEMPT_PATHS
        ):
            header = dict(scope["headers"]).get(b"host", b"").decode("latin-1")
            if _host_name(header) not in self.hosts:
                response = PlainTextResponse("invalid host header", status_code=400)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
