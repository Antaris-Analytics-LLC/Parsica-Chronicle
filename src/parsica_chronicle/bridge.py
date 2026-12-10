"""The bridge and the hook commands: how a client on this computer reaches the local service (local.py) without
ever holding its token.

    chronicle mcp                 a local MCP server over stdio, which a client starts for itself. It passes each
                                  message to the local service over HTTP, with the token, and passes the answer back.
    chronicle hook start|turn|end one Claude Code or Codex hook: it reads the hook's JSON and hands it to the service.

Why a bridge, when the service speaks MCP over HTTP already: a client that calls the service directly has to keep
the token in its own settings file. The bridge reads the token where setup put it (a file only its owner can
read, or the keychain), so no client's settings ever hold it. It also starts the service when it is not running.

    the client  --stdio, one JSON message a line-->  chronicle mcp  --HTTP on 127.0.0.1, with the token-->  the service

When this computer connects to a Chronicle in the cloud instead (remote.py), the bridge and the hooks send to its
web address, over HTTPS with the certificate checked, and never start anything on this computer.

Both use only Python's standard library, so they start quickly and work on a basic install.

A hook must never get in a session's way. Whatever goes wrong, a hook command prints nothing and ends with status
0; only a session start that worked prints anything, and that is the journal the service answered with. Codex reads
one JSON object from every hook, so for Codex it prints {} where it would print nothing.

Codex's own hook JSON is not what the service takes for a Codex event (hooks.py). The hook command makes it so: it
keeps the fields the service reads, adds the session's subject (its folder's name, as for Claude Code) and an event
id that is the digest of the rest, so that an event sent twice is stored once.

Codex gives an Interrupt or a SessionEnd hook 3 seconds, the program's own start among them: quick.py keeps and
sends those two, before anything heavy loads. So that none is ever lost, an event the service did not take waits in
the outbox (outbox.py), a Codex session's start among them, and every other hook sends what waits there for its own
service before its own request, oldest first: late at worst, and in each session's order. The service keeps an
event once by its id, so an event sent twice does no harm.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, BinaryIO

from . import __version__, local, outbox, place, quick, remote, web
# A Codex event as the service takes one, and the quick events, as the hook command makes and keeps them (events.py,
# quick.py); the bridge hands these names on as its own.
from .events import CODEX_SUBJECT, CODEX_TEXT, codex_event, codex_subject  # noqa: F401
from .extras import program
from .quick import HOOK_MISTAKE, HOOK_STOPPED, QUICK_CODEX_EVENTS, STOPPED  # noqa: F401
from .web import Down

SERVER_ERROR = -32000           # JSON-RPC's range for a server's own errors
PARSE_ERROR = -32700
REQUEST_SECONDS = 60.0
HOOK_SECONDS = 5.0              # a hook waits this long for the service's answer, and no longer
HOOK_START_SECONDS = 10.0       # how long a session start waits for a Chronicle in the cloud to answer
# The longest a session start's hook runs on this computer, counted from the hook command's own start (quick.main).
# The start of a service found down, the wait for it to answer and the wait for the journal are all cut to it, so the
# hook ends by itself inside the 30 seconds Claude Code and Codex give it (hooks/hooks.json, claudecode.TIMEOUTS,
# codex.TIMEOUTS), with the journal or without it. The 5 seconds left over are for Python's own start, before the
# hook's clock runs, and Git Bash's: a check on Windows took 22 seconds from cold, and its 15 then
# cut it off.
START_SECONDS = 25.0
FLUSH_SECONDS = 1.0             # how long a hook with time spends on what the outbox keeps for its service
FLUSH_MOST = 20                 # and how many of that service's events it sends at most; the rest wait
# Set by the Claude Code plugin's hook launcher (hooks/chronicle-hook.sh): the plugin's own version.
PLUGIN_VERSION = "CHRONICLE_PLUGIN_VERSION"
# After chronicle local remove, until setup is run again (local.is_removed): what a session start is told, and what
# a tool answers. Nothing is sent to the service and nothing starts it.
REMOVED_NOTE = ("Parsica Chronicle was removed from this computer, so this session has no shared journal. If the "
                "person wants it back, they can ask to set up Chronicle.")


def removed_tools() -> str:
    return ("Chronicle was removed from this computer, so its tools do nothing. To use it again, set it up "
            f"again: {program()} local setup")


def removed_cloud_tools() -> str:
    return ("Chronicle in the cloud was switched off on this computer, so its tools do nothing here. To use it "
            f"again, run this in your own terminal: {program()} cloud setup")


def not_set_up() -> str:
    return (f"Chronicle is not set up on this computer yet. Run: {program()} local setup, or {program()} cloud "
            "setup to connect to your Chronicle in the cloud")


# One POST to the service on this computer (web.py); the bridge's own name for it, so a test can stand in for it.
_post = web.post_local


def _one_line(body: bytes) -> bytes:
    """A JSON body as one line, as the stdio transport wants it: no line break outside a string, and none
    inside one that is not escaped."""
    return json.dumps(json.loads(body.decode("utf-8")), separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def version_note(plugin: str) -> str:
    """What a session is told when the plugin that ran its hook is not the version of the program set up here:
    one of the two was updated and the other was not."""
    return (f"Parsica Chronicle: the Claude Code plugin is version {plugin}, and the Chronicle program set up on this "
            f"computer is version {__version__}. To bring the program in line with the plugin, the person can ask to "
            "set up Chronicle again. That keeps the store, the token and every choice.")


def _with_version_note(answer: bytes) -> bytes:
    """A session start's answer, with the version note added to what the session reads when the plugin's version
    is not this program's. Anything else, the answer as it came."""
    plugin = os.environ.get(PLUGIN_VERSION, "").strip()
    if not plugin or plugin == __version__:
        return answer
    try:
        reply = json.loads(answer.decode("utf-8"))
        output = reply["hookSpecificOutput"]
        context = output.get("additionalContext") or ""
    except (ValueError, KeyError, TypeError, AttributeError):
        return answer
    output["additionalContext"] = (context + "\n\n" if context else "") + version_note(plugin)
    return json.dumps(reply).encode("utf-8")


def _error(message_id: Any, code: int, text: str) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": text}},
                      separators=(",", ":")).encode("utf-8")


class Bridge:
    """One client's line to the local service. It keeps the transport session the service gave at initialize,
    and the initialize message itself, so that a service that was restarted can be told again who the client is."""

    def __init__(self, store: Path):
        self.store = store
        self.session: str | None = None
        self.initialize: bytes | None = None

    def _send(self, body: bytes) -> tuple[int, bytes]:
        """Send one message, starting the service first when it is down. Raises local.LocalError with what a
        person should be told when it cannot be reached at all."""
        token = local.read_token(self.store) if self.store.is_dir() else None
        if token is None:
            raise local.LocalError(not_set_up())
        address = local.cloud_address(self.store)
        if local.is_removed(self.store):
            raise local.LocalError(removed_tools() if address is None else removed_cloud_tools())
        if address is not None:
            return self._send_to_the_cloud(address, token, body)
        port = local.port_of(self.store)
        try:
            status, answer, session = _post(port, token, "/mcp", body, session=self.session)
        except Down:
            if local.ask(port, token)[0] == "other":
                raise local.LocalError(f"something else answers on port {port} of this computer, where Chronicle's "
                                       f"local service should be. Run: {program()} local status") from None
            if not local._bring_up(self.store, local._login_entry()):
                raise local.LocalError("Chronicle's local service is not running and did not start. Its log is "
                                       f"{self.store / local.LOG_FILE}") from None
            self.session = None
            if self.initialize is not None and body != self.initialize:      # tell the new service who this is
                _status, _answer, self.session = _post(port, token, "/mcp", self.initialize)
            try:
                status, answer, session = _post(port, token, "/mcp", body, session=self.session)
            except Down:
                raise local.LocalError("Chronicle's local service stopped answering. Its log is "
                                       f"{self.store / local.LOG_FILE}") from None
        if status == 401:
            raise local.LocalError("Chronicle's local service did not take this computer's token. Run: "
                                   f"{program()} local status")
        if session:
            self.session = session
        return status, answer

    def _send_to_the_cloud(self, address: str, token: str, body: bytes) -> tuple[int, bytes]:
        """Send one message to the Chronicle in the cloud this computer connects to. Nothing is started here: when it
        does not answer, the client is told so."""
        try:
            status, answer, headers = remote.request(address, token, "POST", "/mcp", body, session=self.session)
        except remote.Unreachable as exc:
            raise local.LocalError(f"your Chronicle in the cloud does not answer at {address}: {exc}. Run: "
                                   f"{program()} cloud status") from None
        if status == 401:
            raise local.LocalError("your Chronicle in the cloud did not take this computer's token. Run this in your "
                                   f"own terminal: {program()} cloud setup --new-token")
        session = headers.get("Mcp-Session-Id")
        if session:
            self.session = session
        return status, answer

    def handle(self, line: bytes) -> bytes | None:
        """One message from the client. Returns the line to answer with, or None when there is none to give: a
        notification, or a client's own answer."""
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return _error(None, PARSE_ERROR, "the message is not valid JSON")
        asks = isinstance(message, dict) and message.get("id") is not None and "method" in message
        batch = isinstance(message, list)
        if isinstance(message, dict) and message.get("method") == "initialize":
            self.initialize = line
        try:
            status, answer = self._send(line)
        except (local.LocalError, Down) as exc:
            # Only a request is owed an answer. A notification that could not be passed on is dropped.
            return _error(message.get("id"), SERVER_ERROR, str(exc)) if asks else None
        if status == 202:
            return None
        try:
            parsed = json.loads(answer.decode("utf-8")) if answer else None
        except (UnicodeDecodeError, ValueError):
            parsed = None
        if isinstance(parsed, list) or (isinstance(parsed, dict) and parsed.get("jsonrpc") == "2.0"):
            return json.dumps(parsed, separators=(",", ":"), ensure_ascii=False).encode("utf-8")    # one line
        # Anything else is not a message a client can read. A request is still owed an answer.
        if asks or batch:
            whose = "your Chronicle in the cloud" if local.cloud_address(self.store) else "Chronicle's local service"
            return _error(message.get("id") if asks else None, SERVER_ERROR,
                          f"{whose} answered with status {status} and no message")
        return None


def serve(store: Path, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> int:
    """Run the bridge until the client closes its end. Only messages go to stdout; anything else would break
    the client's reading of it."""
    stdin = stdin if stdin is not None else sys.stdin.buffer
    stdout = stdout if stdout is not None else sys.stdout.buffer
    bridge = Bridge(store)
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        answer = bridge.handle(line)
        if answer is not None:
            stdout.write(answer + b"\n")
            stdout.flush()
    return 0


def hook(store: Path, route: str, surface: str = "code", stdin: BinaryIO | None = None,
         stdout: BinaryIO | None = None, began: float | None = None) -> int:
    """Hand one hook's JSON to the local service. It prints only what a session is meant to read. For Claude Code:
    the journal a session start is answered with, and nothing else. For Codex: one JSON object every time, the
    journal on a session start and {} otherwise, as Codex reads a hook. After chronicle local remove, until setup is
    run again, nothing goes to the service, and a session start is told why it has no journal. It ends with status
    0, but for a Codex event it could not keep in the outbox and the service did not take: that one is said on
    stderr and ends with quick.NOT_KEPT, a status no client stops a session for. Never silent: a start not kept, an
    end that could not be marked older, and an event not sent because the token or the settings could not be read
    just then (a Codex one kept for a later hook), are said on stderr too, and so are events kept aside that this hook
    filed for the Chronicle the settings name. A session start on this computer ends within START_SECONDS of *began*,
    the hook command's own start on time.monotonic's clock: now, when it is not given."""
    began = time.monotonic() if began is None else began
    stdin = stdin if stdin is not None else sys.stdin.buffer
    stdout = stdout if stdout is not None else sys.stdout.buffer
    said: list[tuple[str, bool]] = []       # what to say on stderr, and whether it ends the hook with NOT_KEPT
    try:
        printed = _hook(store, route, surface, stdin.read(), said, began)
    except Exception:  # noqa: BLE001 - a hook never fails a session, whatever went wrong
        printed = b""
    if surface == "codex" and not printed:
        printed = b"{}"
    if printed:
        stdout.write(printed + b"\n")
        stdout.flush()
    for text, _ends in said:
        print(text, file=sys.stderr)
    return quick.NOT_KEPT if any(ends for _text, ends in said) else 0


def _hook(store: Path, route: str, surface: str, body: bytes, said: list[tuple[str, bool]], began: float) -> bytes:
    """What hook does, short of printing: the one line a session reads, or nothing. What it has to say on stderr
    goes in *said*."""
    raw = quick.quick_event(surface, body)
    if raw is not None:                     # a Codex Interrupt or SessionEnd: kept, then sent (quick.py)
        quick_said = quick.handle(store, route, raw)
        if quick_said:
            said.append(quick_said)
        return b""
    if not store.is_dir() or not body.strip():
        return b""
    chosen, why = place.settled(lambda: _chosen(store))        # read once, and again for a quarter second at most
    if chosen is None:
        _settings_unread(store, route, surface, body, str(why), said)
        return b""
    unread: str | None = None               # why the token cannot be read just now
    try:
        token = local.token_kept(store, chosen.get("token"))
    except local.LocalError as exc:
        token, unread = None, str(exc)
    if token is None and unread is None:
        return b""
    if chosen.get("removed") is True:
        # Nothing is sent and nothing is started. A session start is told why it has no journal, the way it is told
        # the journal, which Claude Code and Codex both read.
        if route != "start":
            return b""
        return _one_line(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                             "additionalContext": REMOVED_NOTE}}).encode("utf-8"))
    event: dict[str, Any] | None = None
    if surface == "codex":
        raw = json.loads(body.decode("utf-8"))
        if not isinstance(raw, dict):
            return b""
        event = codex_event(raw)
        body = json.dumps(event, ensure_ascii=False).encode("utf-8")
    path = f"/hooks/{route}" + ("?surface=codex" if surface == "codex" else "")
    address = chosen.get("cloud") or None
    service = outbox.service_of(address)
    filed = outbox.file_aside(store, service, by=time.monotonic() + FLUSH_SECONDS)     # what was kept aside while
    if filed:                                                   # the settings could not be read is this Chronicle's
        said.append((quick.filed_message(filed, service), False))
    if unread is not None:
        _not_sent(store, service, path, event, unread, said)
        return b""
    if address is not None:                 # a Chronicle in the cloud: sent there, and nothing started here
        _flush(store, token, address, None)                 # what waits for it goes first, oldest first
        kept, not_kept = _keep_start(store, service, path, event)
        seconds = HOOK_START_SECONDS if route == "start" else HOOK_SECONDS
        sent = _within(seconds, lambda: remote.request(address, token, "POST", path, body, timeout=seconds))
        _after_start(store, service, event, kept, not_kept, sent[0] if sent is not None else None, said)
        if sent is None:
            return b""
        status, answer, _headers = sent
        return _start_answer(status, answer, route, surface)
    port = int(chosen.get("port") or local.DEFAULT_PORT)
    _flush(store, token, None, port)
    kept, not_kept = _keep_start(store, service, path, event)
    status: int | None = None
    try:
        try:
            status, answer, _session = _post(port, token, path, body, timeout=HOOK_SECONDS)
        except Down:
            if local.ask(port, token)[0] == "other":
                return b""
            if route != "start":
                # A turn does not wait for a service that is down. It is started for the turns that follow.
                local._start_service(store, local._login_entry())
                return b""
            # A session start waits for the service it starts, and then for the journal, within START_SECONDS of the
            # hook's own start, and ends by itself inside its client's limit.
            by = began + START_SECONDS
            if not _comes_up(store, port, token, by - HOOK_SECONDS):
                return b""
            status, answer, _session = _post(port, token, path, body,
                                             timeout=max(0.1, min(HOOK_SECONDS, by - time.monotonic())))
    finally:
        _after_start(store, service, event, kept, not_kept, status, said)
    return _start_answer(status, answer, route, surface)


def _comes_up(store: Path, port: int, token: str, by: float) -> bool:
    """Start the service on this computer for a session start, and whether it answers by *by*, on time.monotonic's
    clock. The start and each look at the service are cut to the time left. The wait ends as soon as the process
    started for the service has ended, so a service that cannot start holds no session up; a start that failed, or
    was still going when the time ran out, ends it too."""
    started = _within(max(0.0, by - time.monotonic()), lambda: [local._start_service(store, local._login_entry())])
    if started is None:
        return False
    [child] = started                       # the process started here, or None when the system that keeps it up did
    while True:
        if local.ask(port, token, timeout=max(0.1, min(2.0, by - time.monotonic())))[0] == "up":
            return True
        if (child is not None and child.poll() is not None) or time.monotonic() + 0.2 >= by:
            return False
        time.sleep(0.2)


def _chosen(store: Path) -> tuple[dict[str, Any] | None, str | None]:
    """What local mode saved in the store folder's settings, and None; or None and why they cannot be read."""
    try:
        return local.chosen(store), None
    except local.LocalError as exc:
        return None, str(exc)


def _settings_unread(store: Path, route: str, surface: str, body: bytes, why: str,
                     said: list[tuple[str, bool]]) -> None:
    """A hook that cannot read the store folder's settings, a quarter second on (place.settled), cannot tell which
    Chronicle its event is for, nor whether Chronicle was removed here: it sends nothing, and says so on stderr. A
    Codex session's start is kept aside in the outbox (outbox.ASIDE) and goes, in its session's order, to the
    Chronicle the settings name once a later hook can read them; one that could not be kept either ends the hook
    with quick.NOT_KEPT. Any other event is not kept, as when the service is down, and the hook ends with status 0."""
    event: dict[str, Any] | None = None
    if surface == "codex":
        try:
            raw = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raw = None
        if isinstance(raw, dict):
            event = codex_event(raw)
    kept, not_kept = _keep_start(store, outbox.ASIDE, f"/hooks/{route}?surface=codex", event)
    if kept is not None or not_kept is not None:                # a Codex start
        said.append((quick.aside_message("SessionStart", why, not_kept), kept is None))
    else:
        said.append(("chronicle: this hook's event was not sent, since the store folder's settings could not be read "
                     f"just now ({why}).", False))


def _not_sent(store: Path, service: str, path: str, event: dict[str, Any] | None, why: str,
              said: list[tuple[str, bool]]) -> None:
    """A hook whose token could not be read just now sends nothing, and says so on stderr. A Codex session's start is
    kept in the outbox, so that it goes, in its session's order, with a later hook that can read the token; one that
    could not be kept either ends the hook with quick.NOT_KEPT. Any other event is not kept, as when the service is
    down, and the hook ends with status 0."""
    kept, not_kept = _keep_start(store, service, path, event)
    if kept is not None or not_kept is not None:                # a Codex start
        said.append((quick.unread_message("SessionStart", why, not_kept), kept is None))
    else:
        said.append((f"chronicle: this hook's event was not sent, since the token could not be read just now ({why}).",
                     False))


def _keep_start(store: Path, service: str, path: str,
                event: dict[str, Any] | None) -> tuple[Path | None, str | None]:
    """A Codex session's start is kept in the outbox too, until its service takes it. A service that does not know a
    session refuses its Interrupt and its SessionEnd, so a start that did not get through goes ahead of them, from
    there, in its session's order. Returns its file and None, or None and why it could not be kept."""
    if event is None or event.get("hook_event_name") != "SessionStart":
        return None, None
    try:
        return outbox.keep(store, service, path, event), None
    except outbox.NotKept as why:
        return None, str(why)


UNMARKED = ("chronicle: an end of this Codex session waiting in the outbox could not be marked older than this "
            "start; when it reaches the service, it will close the session.")


def _after_start(store: Path, service: str, event: dict[str, Any] | None, kept: Path | None, not_kept: str | None,
                 status: int | None, said: list[tuple[str, bool]]) -> None:
    """After a hook's own request, for a Codex session's start or resume. One the service took leaves the outbox,
    and every end of the same session still waiting there is older than it (outbox.mark_older), since Codex runs a
    session's hooks one after another. Never silent: a start that could not be kept is said, ending the hook with
    quick.NOT_KEPT when the service did not take it either, and an end that could not be marked is said. Never
    raises: the session's journal is printed all the same."""
    if event is None or event.get("hook_event_name") != "SessionStart":
        return
    took = status is not None and outbox.taken(status)
    if not_kept is not None:
        said.append((quick.not_kept_message("SessionStart", not_kept, took), not took))
    if not took:
        return
    try:
        mine = outbox.session_of(event.get("session_id"))
        for where in outbox.kept(store, service) + outbox.aside(store):     # one still kept aside is older too
            if outbox.session(where) != mine or outbox.older(where) or where == kept:
                continue
            entry = outbox.read(where)
            if (entry is not None and entry["path"].startswith("/hooks/end") and outbox.mark_older(where) is None
                    and where.exists()):
                said.append((UNMARKED, False))
        if kept is not None:
            outbox.drop(kept)
    except Exception:  # noqa: BLE001 - an end left unmarked closes the session when it lands, as it did before
        pass


def _flush(store: Path, token: str, address: str | None, port: int | None) -> None:
    """Send what the outbox keeps for this service, the oldest first, by a hook that has time, before its own request:
    FLUSH_MOST events at most, within FLUSH_SECONDS. Each one the service took is taken out; the rest wait for the
    next hook, and one it refused waits a while longer (outbox.wait). An event that waits holds its session's later
    events behind it, but for an end marked older, and is not counted among the FLUSH_MOST. Never raises: what waits
    never keeps a hook from its own request."""
    try:
        _send_kept(store, token, address, port)
    except Exception:  # noqa: BLE001 - whatever went wrong, the events stay kept for the next hook
        pass


def _send_kept(store: Path, token: str, address: str | None, port: int | None) -> None:
    service = outbox.service_of(address)
    ends = time.monotonic() + FLUSH_SECONDS
    # Sessions with an event that waits: their later events wait behind it. One still kept aside, which this hook
    # could not move here (outbox.file_aside), waits too.
    held: set[str] = outbox.aside_sessions(store)
    sent = 0
    for where in outbox.kept(store, service):
        left = ends - time.monotonic()
        if sent >= FLUSH_MOST or left <= 0:
            return
        session = outbox.session(where)
        if session in held:
            continue
        if not outbox.ready(where):
            if not outbox.older(where):
                held.add(session)
            continue
        entry = outbox.read(where)
        if entry is None or entry["for"] not in (service, outbox.ASIDE):
            continue                        # never sent: a file that cannot be read, or one for another service.
                                            # One kept aside and moved here is this service's (outbox.file_aside).
        path, body = entry["path"], json.dumps(entry["body"], ensure_ascii=False).encode("utf-8")
        if outbox.older(where) and path.startswith("/hooks/end"):
            path += "&older=1"              # older than a start of its session the service took: closes nothing
        sent += 1
        if address is not None:
            got = _within(left, lambda path=path, body=body, left=left:
                          remote.request(address, token, "POST", path, body, timeout=left))
        else:
            try:
                got = _post(port, token, path, body, timeout=left)
            except Down:
                return
        if got is not None and outbox.taken(got[0]):
            outbox.drop(where)
            continue
        if got is not None and outbox.refused(got[0]):
            outbox.wait(where)
        if not outbox.older(where):         # an end marked older closes nothing: it holds nothing of its session back
            held.add(session)


def _within(seconds: float, call: Any) -> Any:
    """What *call* gives, or None when it has not given it within *seconds* or did not give it at all. A deadline
    for the whole of it, not each step: a service that answers a byte at a time cannot hold a hook past it. The call
    is left to finish on its own, and ends with the hook command. The deadline is time.monotonic()'s: a timed wait
    can end a little before its time by that clock, as one counted in the system's timer ticks does on Windows, so
    the wait goes on until the clock has passed it. After an empty answer, the time given is spent by the clock that
    _send_kept reads, and no sliver of it is left for another event."""
    done: list[Any] = []

    def run() -> None:
        try:
            done.append(call())
        except Exception:  # noqa: BLE001 - unreachable or worse, it is the same to a hook: nothing to show
            pass
    deadline = time.monotonic() + seconds
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    while worker.is_alive():
        left = deadline - time.monotonic()
        if left <= 0:
            break
        worker.join(left)
    return done[0] if done else None


def _start_answer(status: int, answer: bytes, route: str, surface: str) -> bytes:
    """What a session reads from the service's answer to a hook: the journal, for a session start that worked, and
    nothing for anything else. An empty opening, the answer to a second set of hooks for a start whose session read
    the journal a moment ago (hooks.ONE_OPENING_SECONDS), is nothing to read either, unless a version note is due."""
    if status != 200 or not answer or route != "start":
        return b""
    answer = _with_version_note(answer)
    try:
        output = json.loads(answer.decode("utf-8")).get("hookSpecificOutput")
        if isinstance(output, dict) and output.get("additionalContext") == "":
            return b""
    except (ValueError, AttributeError):
        pass
    if surface == "codex":                  # the journal, and none of the receipt's other fields
        reply = json.loads(answer.decode("utf-8"))
        return _one_line(json.dumps({"hookSpecificOutput": reply["hookSpecificOutput"]}).encode("utf-8"))
    return _one_line(answer)


def cmd_mcp(args: argparse.Namespace) -> int:
    return serve(local.store_folder(args))


def cmd_hook(args: argparse.Namespace) -> int:
    try:
        store = local.store_folder(args)
    except local.LocalError as exc:
        print(f"chronicle: {exc}", file=sys.stderr)
        return HOOK_MISTAKE
    return hook(store, args.route, args.surface)


def add_parsers(sub: Any) -> None:
    """chronicle mcp and chronicle hook, on the command line's subparsers."""
    where = f"the store folder; default CHRONICLE_STORE_PATH, else {local.FOLDER} in your home folder"
    p = sub.add_parser("mcp", help="the bridge: a local MCP server a client on this computer starts for itself",
                       description="A local MCP server over stdio. It passes each message to this computer's "
                                   "Chronicle service, with the token, and starts the service when it is down.")
    p.add_argument("--store", help=where)
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("hook", help="hand one Claude Code or Codex hook to this computer's Chronicle service",
                       description="Reads a hook's JSON on standard input and hands it to this computer's Chronicle "
                                   "service. It prints the journal a session start is answered with, and nothing "
                                   "else (for Codex, {}), and it never fails a session.")
    p.add_argument("route", choices=("start", "turn", "end"),
                   help="start for SessionStart, turn for UserPromptSubmit and Stop (and Codex's Interrupt), end for "
                        "SessionEnd")
    p.add_argument("--surface", choices=("code", "codex"), default="code", help="the client: Claude Code or Codex")
    p.add_argument("--store", help=where)
    p.set_defaults(func=cmd_hook)
