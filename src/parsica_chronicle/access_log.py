"""An access log that cannot leak the token.

Uvicorn's own access log prints the request path, and the path door carries the
token in the path. This ASGI middleware replaces it (the service runs uvicorn with
--no-access-log): one line per request with the method, the path with any
/t/<token>/ prefix written as /t/***/, the status and the duration. Query
strings are not logged at all.

A token can hold a slash (the one a hosting service such as Render makes is in
base64, which has one), so the token is not taken to end at the first slash.
Everything after /t/ is masked up to one of the routes the door serves, and a
path that ends in none of them is masked whole.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Awaitable, Callable

from .store import visible

log = logging.getLogger("parsica_chronicle.access")

# The routes the door serves after its token (app.py): everything between /t/ and one of these is the token.
_DOOR = re.compile(r"^/t/.+?(?=/(?:mcp|health|hooks/(?:start|turn|end))/?$)")


def mask_path(path: str) -> str:
    path = path or ""
    if not path.startswith("/t/"):
        return path
    masked = _DOOR.sub("/t/***", path)
    return masked if masked != path else "/t/***"


class AccessLogMiddleware:
    def __init__(self, app: Callable[..., Awaitable[Any]]):
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        started = time.monotonic()
        status_holder = {"status": 0}

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                status_holder["status"] = int(message.get("status", 0))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            client = scope.get("client") or ("-", 0)
            # The address, the method and the path are the client's own text, each made visible, one line; the
            # path is masked first, so the mask reads it as it came.
            log.info(
                "%s %s %s %d %dms",
                visible(str(client[0])),
                visible(str(scope.get("method", "-"))),
                visible(mask_path(scope.get("path", ""))),
                status_holder["status"],
                int((time.monotonic() - started) * 1000),
            )
