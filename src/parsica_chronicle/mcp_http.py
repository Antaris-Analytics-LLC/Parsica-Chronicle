"""MCP over Streamable HTTP, by hand: JSON-RPC 2.0 in, JSON out.

The whole surface a tool server needs is small: initialize, ping, tools/list,
tools/call, and the empty answers for resources and prompts. Every response is
a plain JSON body (the spec allows a server to answer a POST with
application/json instead of a stream); GET is 405; a notification is 202.

Transport sessions are advisory. The initialize response carries an
Mcp-Session-Id so a client that echoes it tells us which client it is (that is
where the surface hint comes from). Each one is kept in the store with the
name the client gave (store layout 26), made visible as one line, so a restart
or an update forgets none. A request without one, or with one the server never
gave or one ended (DELETE), is served all the same; nothing here turns an id
into a 404, and nothing about an id fails a call. The tool line in the log
says which: the client the id names, "unknown id" or "no id".
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

from .store import as_given, visible

log = logging.getLogger("parsica_chronicle.mcp")

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL = PROTOCOL_VERSIONS[0]

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class JsonRpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def surface_from_client(name: str | None) -> str | None:
    """A best-effort attribution hint, not an authentication boundary."""
    if not name:
        return None
    lowered = name.lower()
    if "codex" in lowered:
        return "codex"
    if "chatgpt" in lowered or "openai" in lowered:     # the ChatGPT connector, by its MCP client or its OAuth client
        return "chatgpt"
    if "claude-code" in lowered or "claude code" in lowered or "claudecode" in lowered:
        return "code"
    if "claude" in lowered:
        return "chat"
    return None


@dataclass(frozen=True)
class TransportSession:
    """One transport session as the store keeps it: the name and version are what passed the credential gate."""
    id: str
    client_name: str | None
    client_version: str | None
    protocol_version: str
    created_at: str
    last_seen: str

    @property
    def surface(self) -> str | None:
        """The surface the client's name gives, read from the name as the client gave it (store.as_given): the
        kept name holds an escape for each character a person cannot see, and an escape's own letters and digits
        are no part of a client's word."""
        return surface_from_client(as_given(self.client_name) if self.client_name else None)

    @classmethod
    def of(cls, row: Mapping[str, Any]) -> "TransportSession":
        return cls(row["id"], row["client_name"], row["client_version"], row["protocol"], row["created_at"],
                   row["last_seen"])


NO_ID = "no id"                 # a request that came with no Mcp-Session-Id
UNKNOWN_ID = "unknown id"       # one that came with an id the server never gave, or one ended


@dataclass(frozen=True)
class Connection:
    """What a request's Mcp-Session-Id gives its calls: the transport session it names, when the server knows it,
    and when it does not, whether the request came with an id at all. The tool line in the log says which, and so
    does a pin refused because the server cannot place its call."""
    transport: TransportSession | None
    id_sent: bool

    @property
    def surface(self) -> str | None:
        return self.transport.surface if self.transport is not None else None

    @property
    def said(self) -> str:
        """As the tool line says it: the client the id names, or which of the two ways it names none."""
        if self.transport is not None:
            return f"client {self.transport.client_name}" if self.transport.client_name else "unnamed client"
        return UNKNOWN_ID if self.id_sent else NO_ID


class TransportKeeper(Protocol):
    """Where the transport sessions are kept: the store (Store.open_transport, transport, end_transport)."""

    def open_transport(self, client_name: str | None, client_version: str | None, protocol: str
                       ) -> Mapping[str, Any]: ...

    def transport(self, transport_id: str) -> Mapping[str, Any] | None: ...

    def end_transport(self, transport_id: str) -> None: ...


class TransportSessions:
    """Kept in the store (layout 26): a restart or an update forgets none, nothing runs out, and an ended one stays
    on record. Losing one would cost the surface hint, which the pin rule needs. While another writer holds the
    store, one given or ended waits in memory for the next call that finds it free (Store.open_transport).

    Advisory: nothing here ever fails a call. When the store cannot keep or give back a transport session at all,
    initialize is answered without an id, a call is served as one with an id the server does not know, DELETE is
    answered all the same, and the log says what went wrong."""

    def __init__(self, keeper: TransportKeeper):
        self._keeper = keeper

    def create(self, client_name: str | None, client_version: str | None, protocol_version: str
               ) -> TransportSession | None:
        try:
            return TransportSession.of(self._keeper.open_transport(client_name, client_version, protocol_version))
        except Exception:  # noqa: BLE001 - the id is advisory: initialize is answered without one
            log.exception("a transport session could not be kept; initialize is answered without an id")
            return None

    def get(self, session_id: str | None) -> TransportSession | None:
        if not session_id:
            return None
        try:
            row = self._keeper.transport(session_id)
        except Exception:  # noqa: BLE001 - the id is advisory: the call is served without what it names
            log.exception("a transport session could not be read; the call is served as one with an unknown id")
            return None
        return TransportSession.of(row) if row is not None else None

    def connection(self, session_id: str | None) -> Connection:
        """The connection a request's Mcp-Session-Id names; an empty one is none."""
        return Connection(self.get(session_id), bool(session_id))

    def drop(self, session_id: str | None) -> None:
        """DELETE /mcp: the transport session is marked ended, and kept."""
        if not session_id:
            return
        try:
            self._keeper.end_transport(session_id)
        except Exception:  # noqa: BLE001 - the id is advisory: DELETE is answered all the same
            log.exception("a transport session could not be marked ended; DELETE is answered all the same")


@dataclass
class Handled:
    """What the HTTP layer needs after one JSON-RPC message."""
    response: dict[str, Any] | None
    new_transport: TransportSession | None = None


ToolCaller = Callable[[str, Mapping[str, Any] | None, Connection], tuple[str, bool]]


class McpServer:
    def __init__(self, *, name: str, version: str, instructions: str, tool_specs: list[dict[str, Any]],
                 call_tool: ToolCaller, transports: TransportSessions):
        self.name = name
        self.version = version
        self.instructions = instructions
        self.tool_specs = tool_specs
        self._call_tool = call_tool
        self.transports = transports

    # ------------------------------------------------------------------ dispatch

    def handle(self, message: Any, connection: Connection) -> Handled:
        """Handle one JSON-RPC message. Notifications and client responses yield no response."""
        if not isinstance(message, dict):
            return Handled(_error(None, INVALID_REQUEST, "a JSON-RPC message must be an object"))
        msg_id = message.get("id")
        method = message.get("method")
        if method is None:
            return Handled(None)  # a response from the client; nothing to do with it
        if not isinstance(method, str):
            return Handled(_error(msg_id, INVALID_REQUEST, "method must be a string") if msg_id is not None else None)
        params = message.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        if msg_id is None:
            self._notification(method, params, connection)
            return Handled(None)
        try:
            result, new_transport = self._request(method, params, connection)
        except JsonRpcError as exc:
            return Handled(_error(msg_id, exc.code, exc.message, exc.data))
        except Exception as exc:  # noqa: BLE001 - a throw is an error reply, never a crash
            log.exception("method %s failed", method)
            return Handled(_error(msg_id, INTERNAL_ERROR, f"{type(exc).__name__}: {exc}"))
        return Handled({"jsonrpc": "2.0", "id": msg_id, "result": result}, new_transport)

    def _notification(self, method: str, params: dict[str, Any], connection: Connection) -> None:
        if method == "notifications/initialized":
            transport = connection.transport
            log.info("client initialized (%s)", transport.client_name if transport else "no transport session")
        elif method == "notifications/cancelled":
            log.info("client cancelled request %s", visible(str(params.get("requestId"))))
        # Anything else (progress, roots changed) is acknowledged by the 202 and ignored.

    def _request(self, method: str, params: dict[str, Any], connection: Connection
                 ) -> tuple[dict[str, Any], TransportSession | None]:
        if method == "initialize":
            return self._initialize(params)
        if method == "ping":
            return {}, None
        if method == "tools/list":
            return {"tools": self.tool_specs}, None
        if method == "tools/call":
            return self._tools_call(params, connection), None
        if method == "resources/list":
            return {"resources": []}, None
        if method == "resources/templates/list":
            return {"resourceTemplates": []}, None
        if method == "prompts/list":
            return {"prompts": []}, None
        if method == "logging/setLevel":
            return {}, None
        raise JsonRpcError(METHOD_NOT_FOUND, f"method not found: {method}")

    def _initialize(self, params: dict[str, Any]) -> tuple[dict[str, Any], TransportSession | None]:
        requested = str(params.get("protocolVersion") or LATEST_PROTOCOL)
        protocol = requested if requested in PROTOCOL_VERSIONS else LATEST_PROTOCOL
        client = params.get("clientInfo") or {}
        client_name = str(client.get("name")) if isinstance(client, dict) and client.get("name") else None
        client_version = str(client.get("version")) if isinstance(client, dict) and client.get("version") else None
        transport = self.transports.create(client_name, client_version, protocol)
        if transport is None:       # the store could not keep it, and create() has said why: answered all the same
            log.info("initialize answered without a transport session (protocol %s)", protocol)
        else:
            # What the store kept, so a name or a version the credential gate left out is not written here either, and
            # one kept is written as the store keeps it: visible, one line. The version the client asked for is its own
            # text, made visible here. No version, given or kept, leaves no space for one.
            who = transport.client_name or "unnamed client"
            if transport.client_version:
                who += " " + transport.client_version
            log.info("initialize from %s (protocol %s -> %s, transport %s)", who, visible(requested), protocol,
                     transport.id)
        result = {
            "protocolVersion": protocol,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": self.name, "version": self.version},
            "instructions": self.instructions,
        }
        return result, transport

    def _tools_call(self, params: dict[str, Any], connection: Connection) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise JsonRpcError(INVALID_PARAMS, "tools/call needs a tool name")
        arguments = params.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            raise JsonRpcError(INVALID_PARAMS, "arguments must be an object")
        started = time.monotonic()
        text, is_error = self._call_tool(name, arguments, connection)
        session = visible(str((arguments or {}).get("session", "-")))      # the client's own text, made visible
        log.info("tool %s session=%s %s in %d ms (%s)", visible(name), session, "error" if is_error else "ok",
                 int((time.monotonic() - started) * 1000), connection.said)
        return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}


def _error(msg_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": error}
