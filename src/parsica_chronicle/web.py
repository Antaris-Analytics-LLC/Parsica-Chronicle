"""The two ways a hook or the bridge sends to a Chronicle service, on Python's standard library alone, so that a hook
can load them in a moment (quick.py): request, to a Chronicle in the cloud over HTTPS (remote.py hands it on as its
own), and post_local, to the service on this computer (bridge.py's _post). Each can say when its whole request is
out, before the answer is waited for.
"""

from __future__ import annotations

import http.client
import io
import socket
import ssl
import threading
import urllib.error
import urllib.request
from email.message import Message
from typing import Any

from .place import ADDRESS

REQUEST_SECONDS = 60.0          # a tool call: what a client waits for its answer


class Unreachable(Exception):
    """Nothing answered at the address: no network, a name that is not known, a certificate that does not check,
    or no answer in time. The message says which, in plain words."""


class Down(Exception):
    """The service on this computer did not answer: nothing listens, or the connection broke."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is never followed: the token goes to the address setup checked, and nowhere else. The answer
    that asked for one comes back as it is, by its status."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201 - urllib's own names
        return None


# The computer's proxy settings (urllib's ProxyHandler, from the environment and the system), HTTPS with Python's
# default context, which checks the certificate and the name, and no redirects.
_OPENER = urllib.request.build_opener(_NoRedirect())


def why(exc: BaseException) -> str:
    """Why nothing answered, in plain words, without anything the request held."""
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ssl.SSLCertVerificationError):
        return ("its certificate could not be checked. If this computer reaches the internet through a company "
                "proxy, or its Python has no list of certificates to trust, that is the likely cause")
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "it did not answer in time"
    if isinstance(reason, socket.gaierror):
        return "that name is not known"
    if isinstance(reason, ConnectionRefusedError):
        return "nothing listens there"
    return f"the connection failed ({type(reason).__name__})"


class _Telling(io.BytesIO):
    """A request's body that sets *sent* once all of it has been read out to be sent. The standard library's HTTP
    client sends each block it reads before it reads the next, so the end of the body is the end of the request."""

    def __init__(self, body: bytes, sent: threading.Event) -> None:
        super().__init__(body)
        self._sent = sent

    def read(self, size: int | None = -1) -> bytes:
        block = super().read(size)
        if not block:
            self._sent.set()
        return block


def request(address: str, token: str | None, method: str, path: str, body: bytes | None = None, *,
            session: str | None = None, timeout: float = REQUEST_SECONDS,
            sent: threading.Event | None = None) -> tuple[int, bytes, Message]:
    """One request to a Chronicle in the cloud, with the token in a header when there is one. Returns the status,
    the body and the headers, whatever the status. Raises Unreachable when nothing answers. *sent*, when given, is
    set once the whole request is out, before the answer is waited for (quick.py)."""
    headers = {"Accept": "application/json", "User-Agent": "parsica-chronicle"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    if session:
        headers["Mcp-Session-Id"] = session
    data: Any = body
    if body is not None and sent is not None:
        data = _Telling(body, sent)
        headers["Content-Length"] = str(len(body))      # its length, as for the bytes themselves; never in chunks
    ask = urllib.request.Request(address + path, data=data, method=method, headers=headers)
    try:
        with _OPENER.open(ask, timeout=timeout) as reply:
            return reply.status, reply.read(), reply.headers
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read(), exc.headers
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
        raise Unreachable(why(exc)) from None


def post_local(port: int, token: str, path: str, body: bytes, *, session: str | None = None,
               timeout: float = REQUEST_SECONDS, sent: threading.Event | None = None) -> tuple[int, bytes, str | None]:
    """One POST to the service on this computer. Returns the status, the body and the Mcp-Session-Id it gave, when
    it gave one. Raises Down when nothing answers. It never goes through a proxy: the address is this computer's
    own. *sent* is set once the whole request is out, before the answer is waited for."""
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
               "Accept": "application/json"}
    if session:
        headers["Mcp-Session-Id"] = session
    conn = http.client.HTTPConnection(ADDRESS, port, timeout=timeout)
    try:
        conn.request("POST", path, body=body, headers=headers)
        if sent is not None:
            sent.set()
        reply = conn.getresponse()
        return reply.status, reply.read(), reply.getheader("Mcp-Session-Id")
    except (OSError, http.client.HTTPException) as exc:
        raise Down(type(exc).__name__) from None
    finally:
        conn.close()
