"""The HTTP service: one token, two doors, nine tools, and the worker that enriches what they write when the
background work is on (CHRONICLE_PROVIDER). With it off the worker never starts, the hooks queue nothing, and the
tools ask each session to describe its own writes.

Routes:
    POST /mcp                   MCP over Streamable HTTP, token in the Authorization or X-Auth-Token header
    POST /t/{token}/mcp         the same, token in the path (for a connector dialog without headers); left out on a
                                person's own computer and in the cloud form, where the token is never in an address
    GET  /health                counts, the refs metric, the worker, its backlog and ingest, the failed jobs and the
                                failures still open; token required the same ways
    GET  /mcp                   405: this server does not open server-to-client streams
    DELETE /mcp                 ends the transport session named in Mcp-Session-Id; the store keeps it, marked ended
    POST /hooks/start|turn|end  the Claude Code hooks (hooks.py), also under /t/{token}/
    /.well-known/..., /oauth/... the OAuth door for the ChatGPT connector (oauth.py): discovery,
                                registration, the approval page, tokens, revocation. An access token it issued opens
                                /mcp and /health as a Bearer header; a 401 from /mcp names the discovery document
    GET  /                      the front page (render.front_page_html, or render.front_page as plain text): the
                                board's posted items, the pins under their projects, the newest handoffs and notes;
                                read only, behind the journal page's login
    GET  /journal.md            the journal to read in a browser (render.journal_page_html, a page that runs and
                                loads nothing; render.journal_page as plain text for anything that does not ask
                                for HTML), ?subject=, ?surface=, ?tag= (item:t-3, or posted for the entries filed under
                                items on the board), ?limit= and ?before= (older pages); the token as the password
                                of the browser's login prompt (HTTP Basic) or in either header, never in the path,
                                so it stays out of the address and the browser's history
    GET  /store, /store/project, /store/entry/{id}, /store/search
                                the store viewer (viewer.py): read-only pages to browse and search the store, behind
                                the journal page's login, and like it never in the path
    GET  /static/fonts/<name>, /static/brand/<name>
                                the pages' fonts and brand art (look.py), to anyone and with no token: the sign-in
                                pages show them before anyone signs in, and they hold nothing private. Only the
                                files the package carries, at their exact addresses; any other address under
                                /static gets 404, never a redirect
    GET  /backup                a fresh, checked copy of the whole store, as one file (backup.py). The token in the
                                Authorization or X-Auth-Token header and nowhere else: never in the path, never the
                                browser's login, never a token the OAuth door issued. Each one is written down, with
                                when and how big. Not on a person's own computer, where the copies are on its own disk

Any request without a valid token gets 401 and no body; on /journal.md and the viewer the 401 also asks the browser to
prompt.

Before the service opens its store, a copy a person asked to have put back is put back, and a copy is made when
newer code is about to change the store's layout (backup.prepare). A service that is not a local one also makes a
copy a day by itself when CHRONICLE_BACKUPS says so.

On a person's own computer (local.py gives create_app a LocalMode) four things differ. The service answers only
requests addressed to this computer by name, 127.0.0.1 or localhost, and any other Host gets 403 and no body. The
token-in-the-path door is left out, since nothing on one computer needs it. Three routes are added:
    POST /local/stop            stops the service cleanly; the token in a header, as for the hooks
    POST /local/sign-in         makes a sign-in link for a browser (signin.py): ?page=journal, board or store; the token
                                in a header. The answer holds the link's path, which works once and for a minute
    GET  /local/enter?code=     what the link points to: uses the code up, gives the browser its cookie and goes
                                on to the page. A code that was used, ran out or never was gets 403
And the journal page and the store viewer also open for the cookie a sign-in link gave a browser. Nothing else
does: the cookie is never looked at on a route that writes.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import functools
import hmac
import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Mapping

from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route

from . import __version__, backup, look, oauth, signin
from .access_log import AccessLogMiddleware, mask_path
from .config import Config
from .engine.ranker import RankerEngine
from .enrich import PROMPT_VERSION
from .hooks import HookError, hook_end, hook_start, hook_turn
from .llm import Transport
from .mcp_http import (PARSE_ERROR, INVALID_REQUEST, Connection, McpServer, TransportSession, TransportSessions,
                       surface_from_client)
from .mirror import ingest_stats
from .render import (FRONT_CSP, JOURNAL_CSP, JOURNAL_PAGE_LIMIT, JOURNAL_PAGE_MAX, SURFACE_WORD, PageError,
                     front_page, front_page_html, journal_page, journal_page_html)
from .store import SCHEMA_VERSION, Store, tag_filter, visible
from .tools import TOOL_SPECS, ToolContext, call_tool, instructions, tool_specs
from .viewer import (VIEWER_CSP, ViewerError, entry_page, overview_page, pins_page, project_page, search_page,
                     tag_page, tags_page)
from .worker import THINKING_CUTS, Worker

log = logging.getLogger("parsica_chronicle.app")

# What makes a browser show its login prompt for the journal page.
BASIC_CHALLENGE = 'Basic realm="Chronicle", charset="UTF-8"'
# The journal page is private: never kept in a cache, never read as anything but what it says it is.
PAGE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
# For a browser it is a web page that may run no script and load nothing beyond its own inline style,
# sends no address on when a link is followed, and cannot be framed; the answer depends on what the request asks for.
HTML_PAGE_HEADERS = {**PAGE_HEADERS, "Content-Security-Policy": JOURNAL_CSP, "Referrer-Policy": "no-referrer",
                     "Vary": "Accept"}
# The front page: the same, with the hash of its own style.
FRONT_PAGE_HEADERS = {**HTML_PAGE_HEADERS, "Content-Security-Policy": FRONT_CSP}
# The store viewer's pages: the same, with their own style, and a search form that may send only back here.
VIEWER_PAGE_HEADERS = {**PAGE_HEADERS, "Content-Security-Policy": VIEWER_CSP, "Referrer-Policy": "no-referrer"}
# A copy of the store on its way to a caller: a file to save, never kept in a cache, never read as anything else.
DOWNLOAD_HEADERS = {"Content-Type": "application/vnd.sqlite3", "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff"}
DOWNLOAD_CHUNK = 1 << 16
# Where a browser says that it is loading a page ahead of time, before the person has asked for it.
AHEAD_OF_TIME_HEADERS = ("sec-purpose", "purpose", "x-purpose", "x-moz")
# The surface an OAuth client's name gives a request's tool calls, when its MCP client name gave none.
OAUTH_SURFACE: contextvars.ContextVar[str | None] = contextvars.ContextVar("parsica_chronicle.oauth_surface", default=None)


@dataclass(frozen=True)
class LocalMode:
    """What a service on a person's own computer is given (local.py): the names it answers to, how to stop,
    and its port."""
    hosts: tuple[str, ...]              # the names a request may be addressed to, without a port
    stop: Callable[[], None]            # asks the server to stop serving, cleanly
    port: int                           # the port it listens on, which names the cookie a browser is given


class LocalHostMiddleware:
    """Answers only requests addressed to this computer by one of *hosts*. A page elsewhere that points a name
    of its own at 127.0.0.1 still sends that name as the request's Host, and gets 403 and no body, before the
    token is even looked at."""

    def __init__(self, app: Callable[..., Awaitable[Any]], hosts: tuple[str, ...]):
        self.app = app
        self.hosts = tuple(host.lower() for host in hosts)

    async def __call__(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        if scope.get("type") == "http":
            raw = next((value for name, value in scope.get("headers") or () if name == b"host"), b"")
            host = raw.decode("latin-1").strip().lower()
            name = host.rpartition(":")[0] if ":" in host and not host.endswith("]") else host
            if name not in self.hosts:
                await Response(status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _token_ok(config: Config, presented: str | None) -> bool:
    # compare_digest raises on text that is not ASCII, which a browser's login prompt sends as readily as any
    # header; `chronicle token` makes ASCII tokens, so such a value is simply not one.
    if not presented or not presented.isascii():
        return False
    return any(hmac.compare_digest(presented, token) for token in config.tokens)


def _basic_password(value: str) -> str | None:
    """The password in an HTTP Basic credential (base64 of name:password), or None when it is not one."""
    try:
        decoded = base64.b64decode(value, validate=True).decode("utf-8")
    except ValueError:      # not base64, or not UTF-8 (binascii.Error and UnicodeDecodeError are both ValueErrors)
        return None
    _name, colon, password = decoded.partition(":")
    return password if colon else None


def _authorized(config: Config, request: Request, *, basic: bool = False) -> bool:
    """Three doors, one token: the path prefix, the Authorization bearer header,
    or the X-Auth-Token header (the one name the claude.ai connector dialog offers).

    With basic, the browser's login prompt too (HTTP Basic, any name, the token as the password), for the
    journal page alone: a browser sends the credential it remembers with requests other sites trigger, so a
    route that writes never takes it."""
    path_token = request.path_params.get("token")
    if path_token is not None:
        return _token_ok(config, path_token)
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and _token_ok(config, value.strip()):
        return True
    if basic and scheme.lower() == "basic" and _token_ok(config, _basic_password(value.strip())):
        return True
    return _token_ok(config, request.headers.get("x-auth-token", "").strip())


async def _allowed(config: Config, request: Request, store: Store) -> bool:
    """The static tokens, then the OAuth door: a Bearer value that is a live access token the server issued opens
    /mcp and /health too. The client behind it is left on the request for the surface hint."""
    if _authorized(config, request):
        return True
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        return False
    client = await run_in_threadpool(oauth.client_for_token, store, value.strip(), config.oauth_idle_days)
    if client is None:
        # A key this service issued whose grant has ended: what to tell its connector, left for _unauthorized.
        request.state.key_ended = await run_in_threadpool(oauth.ended_key, store, value.strip())
        return False
    request.state.oauth_client = client
    return True


def _unauthorized(config: Config, request: Request) -> Response:
    """401 with no body; on the Bearer door, the header that tells an OAuth client where the door is. A key this
    service issued whose grant has ended is told when it ended and why, in that header and in a small body, as
    RFC 6750 has it (oauth.ended_key). Any other value gets the bare 401: nothing says whether it was ever a key."""
    if request.path_params.get("token") is not None:
        return Response(status_code=401)
    ended = getattr(request.state, "key_ended", None)
    if ended:
        return JSONResponse({"error": "invalid_token", "error_description": ended}, status_code=401,
                            headers={"WWW-Authenticate": oauth.challenge_header(config, ended),
                                     "Cache-Control": "no-store"})
    return Response(status_code=401, headers={"WWW-Authenticate": oauth.challenge_header(config)})


def _page_limit(raw: str | None) -> int | None:
    """?limit= on the journal page: the default when absent, kept within 1 to JOURNAL_PAGE_MAX, None when it is
    not a whole number."""
    if raw is None or not raw.strip():
        return JOURNAL_PAGE_LIMIT
    try:
        return min(max(int(raw.strip()), 1), JOURNAL_PAGE_MAX)
    except ValueError:
        return None


def _jsonrpc_error(status: int, msg_id: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}},
                        status_code=status)


def create_app(config: Config, store: Store | None = None, transport: Transport | None = None, *,
               local: LocalMode | None = None, token_in_address: bool = True) -> Starlette:
    if store is None:
        # Before the store is opened: a copy a person asked to have put back, then the copy that goes before a
        # layout change. A caller that hands a store in has opened it already, so neither is this function's to do.
        try:
            backup.prepare(config.store_path, SCHEMA_VERSION, copy_first=config.copy_before_update)
        except backup.BackupError as exc:
            raise backup.BackupError(
                f"this version changes the store's layout, and the copy that is made first could not be made: {exc}. "
                "The store was left unopened and unchanged. Make room and start again, or set "
                "CHRONICLE_COPY_BEFORE_UPDATE=off to go ahead without the copy") from None
        store = Store(config.db_path)
    store.use_secrets(config.tokens)     # the server's own tokens, masked by value in every mirrored turn
    engine = RankerEngine(store)       # word counts built in the lifespan, before the first search
    worker = Worker(store, config, transport, engine=engine)   # started and stopped with the service (lifespan below)
    # On a person's own computer: the sign-in links and the browsers signed in, in memory only (signin.py).
    sign_ins = signin.SignIns() if local is not None else None
    cookie = signin.cookie_name(local.port) if local is not None else ""
    # A service that is not a local one keeps its own backups when it was told to (CHRONICLE_BACKUPS). A local
    # service keeps them as the person chose at setup, from local.py, and hands out no copy over the network.
    keeper = backup.Keeper(config.store_path, config.backups) if local is None else None
    one_copy = threading.Lock()         # one copy to download is made at a time, so two cannot fill the disk together

    def page_allowed(request: Request) -> bool:
        """The journal page and the store viewer: the token in a header, the browser's login prompt, or, on a
        person's own computer, the cookie a sign-in link gave this browser. Only these pages take the cookie."""
        if _authorized(config, request, basic=True):
            return True
        return sign_ins is not None and sign_ins.signed_in(request.cookies.get(cookie))

    def tool_caller(name: str, arguments: Mapping[str, Any] | None, connection: Connection):
        ctx = ToolContext(store=store, engine=engine, config=config,
                          surface_hint=connection.surface or OAUTH_SURFACE.get(), connection=connection)
        return call_tool(name, arguments, ctx)

    server = McpServer(name="chronicle", version=__version__, instructions=instructions(config.background),
                       tool_specs=tool_specs(config.background, config.conversation_copies), call_tool=tool_caller,
                       transports=TransportSessions(store))

    async def mcp_post(request: Request) -> Response:
        if not await _allowed(config, request, store):
            return _unauthorized(config, request)
        client = getattr(request.state, "oauth_client", None)
        OAUTH_SURFACE.set(surface_from_client(client.get("name")) if client else None)
        raw = await request.body()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            return _jsonrpc_error(400, None, PARSE_ERROR, "the body is not valid JSON")
        if payload is None:
            return _jsonrpc_error(400, None, INVALID_REQUEST, "the body is empty")
        connection = await run_in_threadpool(server.transports.connection, request.headers.get("mcp-session-id"))
        batch = isinstance(payload, list)
        messages = payload if batch else [payload]
        if not messages:
            return _jsonrpc_error(400, None, INVALID_REQUEST, "an empty batch")

        responses: list[dict[str, Any]] = []
        new_transport: TransportSession | None = None
        for message in messages:
            handled = await run_in_threadpool(server.handle, message, connection)
            if handled.new_transport is not None:
                new_transport = handled.new_transport
                connection = Connection(new_transport, True)
            if handled.response is not None:
                responses.append(handled.response)

        if not responses:
            return Response(status_code=202)
        body: Any = responses if batch else responses[0]
        response = JSONResponse(body)
        if new_transport is not None:
            response.headers["Mcp-Session-Id"] = new_transport.id
        return response

    async def mcp_get(request: Request) -> Response:
        if not await _allowed(config, request, store):
            return _unauthorized(config, request)
        return Response(status_code=405, headers={"Allow": "POST, DELETE"})

    async def mcp_delete(request: Request) -> Response:
        if not await _allowed(config, request, store):
            return _unauthorized(config, request)
        await run_in_threadpool(server.transports.drop, request.headers.get("mcp-session-id"))
        return Response(status_code=204)

    async def mcp_route(request: Request) -> Response:
        if request.method == "POST":
            return await mcp_post(request)
        if request.method == "DELETE":
            return await mcp_delete(request)
        return await mcp_get(request)

    async def health(request: Request) -> Response:
        if not await _allowed(config, request, store):
            return _unauthorized(config, request)
        stats = await run_in_threadpool(store.stats)
        worker_status = await run_in_threadpool(_worker_health)
        oauth_counts = {**await run_in_threadpool(oauth.counts, store), "idle_days": config.oauth_idle_days}
        # On a person's own computer the answer also names the process, for a person looking at what runs there.
        process = {"pid": os.getpid(), "sign_ins": sign_ins.counts()} if sign_ins is not None else {}
        copies = await run_in_threadpool(_copies_health)
        return JSONResponse({"ok": True, "service": "chronicle", "version": __version__, "local": local is not None,
                             **process,
                             "host": config.host, "tools": len(TOOL_SPECS), "stats": stats,
                             "conversation_copies": config.conversation_copies, **worker_status,
                             "oauth": oauth_counts, **copies})

    def _copies_health() -> dict[str, Any]:
        """The copies of the store, how full its disk is and where restores stand; and, where the service hands
        copies out, how many it has handed out and the last one."""
        out: dict[str, Any] = {"backups": backup.health(config.store_path, config.backups if keeper else None, keeper)}
        if local is None:
            out["downloads"] = backup.downloads(config.store_path)
        return out

    def _copy_to_hand_out() -> tuple[Any, int, Any]:
        with one_copy:
            return backup.open_download(config.store_path)

    async def backup_download(request: Request) -> Response:
        """A fresh, checked copy of the whole store, as one file to save. The token in a header and nowhere else:
        _authorized takes the Authorization and X-Auth-Token headers, and this route has no token in its path, no
        browser login and no token the OAuth door issued. Each copy is written down, with when and how big, before
        the first byte goes out; a copy that cannot be written down is not handed out."""
        if not _authorized(config, request):
            return Response(status_code=401)
        try:
            handle, size, working = await run_in_threadpool(_copy_to_hand_out)
        except backup.BackupError as exc:
            log.error("a copy to download could not be made: %s", exc)
            return PlainTextResponse(f"The copy could not be made: {exc}\n", status_code=507,
                                     headers={"Cache-Control": "no-store"})
        try:
            await run_in_threadpool(backup.note_download, config.store_path, size)
        except OSError as exc:
            backup.close_download(handle, working)
            log.error("a copy to download was made and could not be written down, so it was not handed out: %s",
                      type(exc).__name__)
            return PlainTextResponse("The copy could not be written down in the store folder, so it was not handed "
                                     "out.\n", status_code=507, headers={"Cache-Control": "no-store"})
        finish = functools.partial(backup.close_download, handle, working)

        async def chunks():
            try:
                while True:
                    chunk = await run_in_threadpool(handle.read, DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    yield chunk
            finally:
                finish()

        name = f"chronicle-{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H%M%SZ')}.db"
        # The copy is closed when the last byte is sent, and again after the answer, however it ended: safe twice.
        return StreamingResponse(chunks(), background=BackgroundTask(finish),
                                 headers={**DOWNLOAD_HEADERS, "Content-Length": str(size),
                                          "Content-Disposition": f'attachment; filename="{name}"'})

    def _worker_health() -> dict[str, Any]:
        """The worker, the enrichment backlog, the stretches ingested and split, the replies of any job that were
        cut at their limit by the model's thinking, the jobs by kind, the failed list
        with its clear marks, the failures still open, and a week of usage."""
        return {
            "worker": worker.status(),
            "enrichment": store.enrichment_backlog(config.model, PROMPT_VERSION),
            "ingest": ingest_stats(store),
            "readings_due": store.readings_due(),
            "thinking_cuts": int(store.meta_get(THINKING_CUTS, "0") or 0),
            "jobs_by_kind": store.job_counts(),
            "failed_jobs": store.failed_jobs(20),
            "failed_open": store.failed_open(),
            "usage": store.usage_by_day(7),
        }

    async def _hook_payload(request: Request) -> tuple[dict[str, Any] | None, Response | None]:
        raw = await request.body()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            return None, JSONResponse({"error": "the body is not valid JSON"}, status_code=400)
        if not isinstance(payload, dict):
            return None, JSONResponse({"error": "the body must be the hook's JSON object"}, status_code=400)
        return payload, None

    def hook_route(handler, empty_reply: bool, older: bool = False):
        """A hook's route. *older*: the route reads older=1, the mark the hook puts on a Codex end that is older than
        a start or resume of its session that the service already took (bridge.py)."""
        async def endpoint(request: Request) -> Response:
            if not _authorized(config, request):
                return Response(status_code=401)
            surface = request.query_params.get("surface", "code")
            if surface not in ("code", "codex"):
                return JSONResponse({"error": "invalid surface"}, status_code=400)
            payload, error = await _hook_payload(request)
            if error is not None:
                return error
            marks = {"older": request.query_params.get("older") == "1"} if older else {}
            try:
                result = await run_in_threadpool(handler, store, payload, surface=surface, **marks)
            except HookError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            except Exception as exc:  # noqa: BLE001 - a hook failure is logged, never a crash
                if surface == "codex":
                    log.error("Codex hook failed (%s)", type(exc).__name__)
                    return JSONResponse({"error": "hook could not be completed"}, status_code=500)
                # The path as the access log writes it: the one the service routed, the token masked, then made
                # visible, one line. Not request.url's, which Starlette builds from the Host header too: before
                # Starlette 1.0.1 a Host with a slash in it moved the path off /t/, and the mask left the token.
                log.exception("hook %s failed", visible(mask_path(request.scope.get("path", ""))))
                return JSONResponse({"error": f"{type(exc).__name__}: {exc}"}, status_code=500)
            if empty_reply and surface != "codex":
                return Response(status_code=204)
            return JSONResponse(result)
        return endpoint

    start_endpoint = hook_route(hook_start, empty_reply=False)
    turn_endpoint = hook_route(functools.partial(hook_turn, background=config.background,
                                                 copies=config.conversation_copies,
                                                 stretch_chars=config.stretch_chars), empty_reply=True)
    end_endpoint = hook_route(functools.partial(hook_end, background=config.background,
                                                stretch_chars=config.stretch_chars), empty_reply=True, older=True)

    async def journal_md(request: Request) -> Response:
        if not page_allowed(request):
            return Response(status_code=401, headers={"WWW-Authenticate": BASIC_CHALLENGE})
        limit = _page_limit(request.query_params.get("limit"))
        if limit is None:
            return PlainTextResponse(f"limit must be a whole number from 1 to {JOURNAL_PAGE_MAX}\n", status_code=400,
                                     headers=PAGE_HEADERS)
        subject = (request.query_params.get("subject") or "").strip().lower() or None
        surface = (request.query_params.get("surface") or "").strip().lower() or None
        if surface and not SURFACE_WORD.fullmatch(surface):
            return PlainTextResponse("surface must be letters, digits and dashes, 20 at most\n", status_code=400,
                                     headers=PAGE_HEADERS)
        try:                                   # any tag a session can write can be asked for (store.tag_filter)
            tag = tag_filter(request.query_params.get("tag"))
        except ValueError as exc:
            return PlainTextResponse(f"{exc}\n", status_code=400, headers=PAGE_HEADERS)
        browser = "text/html" in request.headers.get("accept", "").lower()
        # Links are written whole: from CHRONICLE_HOST when it is set, else from the address this request came to.
        base = f"https://{config.host}" if config.host else str(request.base_url).rstrip("/")
        zone = {"zone": config.timezone} if browser else {}     # the plain-text page stays in UTC
        try:
            text = await run_in_threadpool(journal_page_html if browser else journal_page, store, subject, limit,
                                           request.query_params.get("before"), surface=surface, base=base, tag=tag,
                                           **zone)
        except PageError as exc:
            return PlainTextResponse(f"{exc}\n", status_code=400, headers=PAGE_HEADERS)
        if browser:
            return HTMLResponse(text, headers=HTML_PAGE_HEADERS)
        return PlainTextResponse(text, headers={**PAGE_HEADERS, "Vary": "Accept"})

    async def front(request: Request) -> Response:
        """The front page: read only, behind the journal page's login, HTML for a browser and words for the rest."""
        if not page_allowed(request):
            return Response(status_code=401, headers={"WWW-Authenticate": BASIC_CHALLENGE})
        browser = "text/html" in request.headers.get("accept", "").lower()
        base = f"https://{config.host}" if config.host else str(request.base_url).rstrip("/")
        if browser:
            page = await run_in_threadpool(front_page_html, store, None, base, config.timezone)
            return HTMLResponse(page, headers=FRONT_PAGE_HEADERS)
        text = await run_in_threadpool(front_page, store, None, base)
        return PlainTextResponse(text, headers={**PAGE_HEADERS, "Vary": "Accept"})

    async def static_route(request: Request) -> Response:
        """A font or a piece of brand art the pages show (look.py), to anyone, since the sign-in pages show them
        before anyone signs in and they hold nothing private. Only the files in look.STATIC_FILES, at their exact
        addresses. This route takes every address that begins /static, so any other one gets its 404 here: the
        router never sends it on to the same address with a slash added or taken away. Every file's address is plain
        letters, so one with anything encoded in it, a slash or a letter, as it came to the server (raw_path), is no
        file's either: the server decodes an address before the route reads it, and /static/fonts%2fjost-latin.woff2
        answered with that font (refused here first)."""
        rest = request.path_params["rest"]
        encoded = b"%" in (request.scope.get("raw_path") or b"").partition(b"?")[0]
        kind, _slash, name = rest.removeprefix("/").partition("/")
        found = look.static_file(kind, name) if rest.startswith("/") and not encoded else None
        if found is None:
            return Response(status_code=404)
        body, media = found
        return Response(body, media_type=media, headers=look.STATIC_HEADERS)

    def viewer_route(build):
        """A store viewer page: the journal page's login, then *build*(request, base) in a worker thread. A page
        that is not there is a 404; an address the viewer cannot answer is a 400 that says why."""
        async def endpoint(request: Request) -> Response:
            if not page_allowed(request):
                return Response(status_code=401, headers={"WWW-Authenticate": BASIC_CHALLENGE})
            base = f"https://{config.host}" if config.host else str(request.base_url).rstrip("/")
            try:
                page = await run_in_threadpool(build, request, base)
            except ViewerError as exc:
                return PlainTextResponse(f"{exc}\n", status_code=400, headers=PAGE_HEADERS)
            if page is None:
                return PlainTextResponse("No such entry in the store.\n", status_code=404, headers=PAGE_HEADERS)
            return HTMLResponse(page, headers=VIEWER_PAGE_HEADERS)
        return endpoint

    def _params(request: Request) -> dict[str, list[str]]:
        return {name: request.query_params.getlist(name) for name in request.query_params.keys()}

    store_overview = viewer_route(lambda request, base: overview_page(store, base=base))
    store_project = viewer_route(lambda request, base: project_page(store, _params(request), base=base))
    store_entry = viewer_route(lambda request, base: entry_page(store, request.path_params["entry_id"], base=base))
    store_search = viewer_route(lambda request, base: search_page(store, engine, _params(request), base=base))
    store_pins = viewer_route(lambda request, base: pins_page(store, _params(request), base=base))
    store_tag = viewer_route(lambda request, base: tag_page(store, _params(request), base=base))
    store_tags = viewer_route(lambda request, base: tags_page(store, _params(request), base=base))

    async def local_stop(request: Request) -> Response:
        """Local mode only: stop serving, cleanly, once this answer has gone out. The token in a header, as for
        the hooks; never the browser's login, which a page elsewhere could make a browser send."""
        if not _authorized(config, request):
            return Response(status_code=401)
        log.info("stopping: chronicle local stop asked for it")
        return JSONResponse({"stopping": True}, status_code=202, background=BackgroundTask(local.stop))

    async def local_sign_in(request: Request) -> Response:
        """Local mode only: make a sign-in link for a browser. The token in a header, as for the hooks, so that
        only what can already read the token can make one."""
        if not _authorized(config, request):
            return Response(status_code=401)
        page = request.query_params.get("page", "journal")
        if page not in signin.PAGES:
            return JSONResponse({"error": f"page must be one of: {', '.join(signin.PAGES)}"}, status_code=400)
        return JSONResponse({"path": f"/local/enter?code={sign_ins.link(page)}", "seconds": signin.LINK_SECONDS},
                            headers={"Cache-Control": "no-store"})

    async def local_enter(request: Request) -> Response:
        """Local mode only: what a sign-in link points to. The code is what opens it, once. A request a browser
        makes ahead of time, before the person asked for the page, is turned away and leaves the code unused."""
        if request.method != "GET":
            return Response(status_code=405, headers={"Allow": "GET"})
        ahead = " ".join(request.headers.get(name, "") for name in AHEAD_OF_TIME_HEADERS).lower()
        if "prefetch" in ahead or "preview" in ahead:
            return Response(status_code=503, headers={"Cache-Control": "no-store"})
        entered = sign_ins.enter(request.query_params.get("code", ""))
        if entered is None:
            return HTMLResponse(signin.refused_page(), status_code=403, headers=signin.PAGE_HEADERS)
        value, path = entered
        log.info("a browser was signed in with a one-time link")
        response = HTMLResponse(signin.entered_page(path), headers=signin.PAGE_HEADERS)
        response.set_cookie(cookie, value, max_age=signin.SESSION_SECONDS, path="/", httponly=True,
                            samesite="strict")
        return response

    # The token in the address is for a connector dialog that can send no header. Nothing on one computer needs
    # it, so local mode leaves that door out. So does the cloud form (cloud.py, token_in_address=False): there
    # Claude and ChatGPT sign in and every other client sends a header, so the token is never in an address.
    path_door = [] if local is not None or not token_in_address else [
        Route("/t/{token}/mcp", mcp_route, methods=["GET", "POST", "DELETE"]),
        Route("/t/{token}/health", health, methods=["GET"]),
        Route("/t/{token}/hooks/start", start_endpoint, methods=["POST"]),
        Route("/t/{token}/hooks/turn", turn_endpoint, methods=["POST"]),
        Route("/t/{token}/hooks/end", end_endpoint, methods=["POST"]),
    ]
    routes = [
        Route("/mcp", mcp_route, methods=["GET", "POST", "DELETE"]),
        Route("/health", health, methods=["GET"]),
        # A copy of the store to save. Header only, so there is no /t/{token}/ form of it, and none on a person's
        # own computer.
        *([Route("/backup", backup_download, methods=["GET"])] if local is None else []),
        Route("/hooks/start", start_endpoint, methods=["POST"]),
        Route("/hooks/turn", turn_endpoint, methods=["POST"]),
        Route("/hooks/end", end_endpoint, methods=["POST"]),
        *path_door,
        *([Route("/local/stop", local_stop, methods=["POST"]),
           Route("/local/sign-in", local_sign_in, methods=["POST"]),
           Route("/local/enter", local_enter, methods=["GET"])] if local is not None else []),
        Route("/", front, methods=["GET"]),                      # the front page: the journal page's login and rule
        Route("/journal.md", journal_md, methods=["GET"]),       # no /t/{token}/ form: the token stays out of the address
        Route("/store", store_overview, methods=["GET"]),        # the store viewer: the same login, the same rule
        Route("/store/project", store_project, methods=["GET"]),
        Route("/store/entry/{entry_id}", store_entry, methods=["GET"]),
        Route("/store/search", store_search, methods=["GET"]),
        Route("/store/pins", store_pins, methods=["GET"]),       # everything pinned, the pin log, every tag
        Route("/store/tag", store_tag, methods=["GET"]),
        Route("/store/tags", store_tags, methods=["GET"]),
        Route("/static{rest:path}", static_route, methods=["GET"]),        # the pages' fonts and brand art, to anyone
        *oauth.routes(config, store, lambda presented: _token_ok(config, presented)),
    ]
    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette):
        for line in config.skipped:                          # a setting from another version, safe to skip
            log.warning("settings: %s", line)
        # Before anyone is answered: a static token that is gone or changed ends the grants approved before it,
        # and a grant that went its days with no call ends as idle.
        await run_in_threadpool(oauth.end_grants_of_a_token_gone, store, config.tokens)
        await run_in_threadpool(oauth.end_idle_grants, store, config.oauth_idle_days)
        await run_in_threadpool(engine.warm)
        worker.start()
        if keeper is not None:
            keeper.start()
        idle_looks = asyncio.create_task(_idle_looks()) if config.oauth_idle_days else None
        try:
            yield
        finally:
            if idle_looks is not None:
                idle_looks.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await idle_looks
            if keeper is not None:
                await run_in_threadpool(keeper.stop)
            await run_in_threadpool(worker.stop)

    async def _idle_looks() -> None:
        """While the service runs: a look, every so often, for grants that went their days with no call, so that
        chronicle oauth list shows one as ended without a restart. A look that fails is logged and tried again."""
        while True:
            await asyncio.sleep(oauth.IDLE_LOOK_SECONDS)
            try:
                await run_in_threadpool(oauth.end_idle_grants, store, config.oauth_idle_days)
            except Exception as exc:  # noqa: BLE001 - a look never takes the service down
                log.error("oauth: the look for idle grants failed: %s", type(exc).__name__)

    app = Starlette(routes=routes, lifespan=lifespan)
    if local is not None:
        app.add_middleware(LocalHostMiddleware, hosts=local.hosts)   # inside the access log, so a refusal is logged
    app.add_middleware(AccessLogMiddleware)
    app.state.config = config
    app.state.store = store
    app.state.engine = engine
    app.state.mcp = server
    app.state.worker = worker
    app.state.sign_ins = sign_ins
    app.state.keeper = keeper
    return app
