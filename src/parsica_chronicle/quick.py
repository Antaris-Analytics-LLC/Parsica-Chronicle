"""Codex's Interrupt and SessionEnd hooks, inside the 3 seconds Codex gives them, the program's own start among them.

python -m parsica_chronicle hook comes here first (__main__.py), with nothing else of the program loaded. For one of
these two events it reads where the store folder sends (place.py) and keeps the event in the outbox (outbox.py)
before anything heavy loads, the code that sends it among them; then it sends it (web.py). Its time is counted from
its own start, so that Codex's 3 seconds keep room for the launch, PowerShell's and Python's on Windows: the request
has until QUICK_HOOK_SECONDS to go out; once all of it is out, the hook waits QUICK_ANSWER_SECONDS for the answer it
never prints, and ends, within the two of them from its start whatever happens. When the service took the event, it is
taken out of the outbox; when not, it
waits there for the next hook that has time, so that none is ever lost, late at worst. An event whose session has an
older one still waiting is not sent now, so that it never lands ahead of it, and neither is one kept before that waits
after a refusal. An event that cannot be kept is never silent: with no copy to send again, the hook waits for the
answer as long as it can, says on stderr what happened, and ends with NOT_KEPT. Nor is one it could not send because
the token could not be read just then: kept, it waits for a later hook that can read it, and the hook says so and ends
with status 0. The keychain's answer and a start of the service each have only the time the hook has left. Every
other hook goes on to bridge.py, as chronicle hook always did.

Settings that cannot be read are read again for a quarter of a second (place.settled): another command replaces the
file in milliseconds. When they still cannot be read, no one can tell which Chronicle the event is for, nor whether
Chronicle was removed here: the event is kept aside (outbox.ASIDE), the hook says so, and ends with status 0. The
next hook that can read the settings moves what was kept aside to the folder of the Chronicle they name then, and
says which.
"""

from __future__ import annotations

import argparse
import importlib
import io
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import events, outbox, place

QUICK_CODEX_EVENTS = ("Interrupt", "SessionEnd")
QUICK_HOOK_SECONDS = 1.0        # from the hook's start, how long its request has to go out
QUICK_ANSWER_SECONDS = 0.25     # once it is out, how long the hook waits for the answer: it ends within the two
QUICK_START_SECONDS = 0.5       # the time a service on this computer that is down needs left, to be started here
HOOK_MISTAKE = 1                # a hook command written wrong: said, with a status no client stops a session for
NOT_KEPT = 1                    # an event the hook could not keep: said, with a status no client stops a session for
HOOK_STOPPED = 1                # a hook stopped by Ctrl+C: said, with a status no client stops a session for
STOPPED = "stopped by Ctrl+C"   # what a command stopped so says, in place of Python's traceback (__main__.main)


def quick_event(surface: str, body: bytes) -> dict[str, Any] | None:
    """Codex's hook JSON when it is an Interrupt or a SessionEnd; None for anything else."""
    if surface != "codex" or not body.strip():
        return None
    try:
        raw = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return raw if isinstance(raw, dict) and raw.get("hook_event_name") in QUICK_CODEX_EVENTS else None


def handle(store: Path, route: str, raw: dict[str, Any]) -> tuple[str, bool] | None:
    """Keep one Codex Interrupt or SessionEnd, then send it (the module's docstring). Prints nothing, and never
    raises: a hook never fails a session, and the {} Codex reads is printed by the caller. Returns what the hook has
    to say on stderr and whether it ends the hook with NOT_KEPT, which it does when the event could not be kept;
    or None, with nothing to say."""
    began = time.monotonic()                # the hook's time is counted from here (QUICK_HOOK_SECONDS)
    state: dict[str, str] = {}
    said: tuple[str, bool] | None = None
    try:
        said = _handle(Path(store), route, raw, state, began)
    except Exception:  # noqa: BLE001 - whatever went wrong, the session goes on, and an event not kept is said
        if "not_kept" in state:
            said = not_kept_message(str(raw.get("hook_event_name")), state["not_kept"], False), True
    if "filed" in state:                    # which Chronicle the events kept aside went to, whatever came after
        said = (state["filed"] + "\n" + said[0], said[1]) if said else (state["filed"], False)
    return said


def not_kept_message(name: str, why: str, took: bool) -> str:
    """What a hook says on stderr when it could not keep a Codex event: why, and whether the service took it."""
    end = "the service took it." if took else "the service did not say it took it, so it may be lost."
    return f"chronicle: this Codex {name} could not be kept in the outbox ({why}); {end}"


def unread_message(name: str, why: str, not_kept: str | None = None) -> str:
    """What a hook says on stderr when the token could not be read just now, so a Codex event was not sent: it waits
    in the outbox for a later hook that can read it, or, with no copy kept either (*not_kept*, why), may be lost."""
    said = f"chronicle: this Codex {name} was not sent, since the token could not be read just now ({why})"
    if not_kept is None:
        return said + "; it waits in the outbox for a later hook."
    return said + f", and it could not be kept in the outbox ({not_kept}), so it may be lost."


def aside_message(name: str, why: str, not_kept: str | None = None) -> str:
    """What a hook says on stderr when the store folder's settings could not be read just now, so that no one could
    tell which Chronicle a Codex event was for: it is kept aside, and goes to the one the settings name once a later
    hook can read them; or, with no copy kept (*not_kept*, why), may be lost."""
    said = (f"chronicle: this Codex {name} was not sent, since the store folder's settings could not be read just "
            f"now ({why})")
    if not_kept is None:
        return said + ("; it is kept aside in the outbox, and goes to the Chronicle the settings name once a later "
                       "hook can read them.")
    return said + f", and it could not be kept in the outbox ({not_kept}), so it may be lost."


def filed_message(count: int, service: str) -> str:
    """What a hook says on stderr when it moved events kept aside to a Chronicle's own folder: how many, and which
    Chronicle, the one the settings name now."""
    which = "the Chronicle on this computer" if service == outbox.THIS_COMPUTER else f"the Chronicle at {service}"
    if count == 1:
        return (f"chronicle: 1 Codex event kept aside while the settings could not be read is now filed for {which}, "
                "and goes to it in its session's order.")
    return (f"chronicle: {count} Codex events kept aside while the settings could not be read are now filed for "
            f"{which}, and go to it in their sessions' order.")


def _in_time(call: Callable[[], Any], by: float) -> tuple[bool, Any, BaseException | None]:
    """Run *call* on a thread of its own and wait for it until *by*, on time.monotonic's clock. Returns whether it
    ended by then, what it gave, and what it raised. One that has not ended is left to finish on its own, and ends
    with the hook command: a keychain that does not answer, or a system slow to start a service, never holds a hook
    past its time."""
    done: list[tuple[Any, BaseException | None]] = []

    def run() -> None:
        try:
            done.append((call(), None))
        except Exception as exc:  # noqa: BLE001 - said by the caller, in its own words
            done.append((None, exc))
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(max(0.0, by - time.monotonic()))
    return (True, *done[0]) if done else (False, None, None)


def _handle(store: Path, route: str, raw: dict[str, Any], state: dict[str, str],
            began: float) -> tuple[str, bool] | None:
    chosen, why = place.settled(lambda: place.read_choices(store))      # read again, a quarter second at most
    name = str(raw.get("hook_event_name"))
    path = f"/hooks/{route}?surface=codex"
    if chosen is None:                      # which Chronicle this is for cannot be told: kept aside, and said
        try:
            outbox.keep(store, outbox.ASIDE, path, events.codex_event(raw))
        except outbox.NotKept as not_kept:
            return aside_message(name, str(why), str(not_kept)), True
        return aside_message(name, str(why)), False
    if chosen.get("removed") is True:
        return None                         # Chronicle removed here: nothing is sent, and what is kept stays
    kept_in = chosen.get("token")
    if kept_in not in place.LOCAL_TOKEN_STORES:
        return None                         # not set up: no token, and nothing to send with
    token: str | None = None
    unread: str | None = None               # why the token cannot be read just now: the event is kept all the same
    if kept_in == "file":
        try:
            token = place.read_file_token(store)
        except OSError as exc:
            unread = f"{Path(store) / place.TOKEN_FILE} cannot be read: {type(exc).__name__}"
        if token is None and unread is None:
            return None                     # no token file: not set up, and nothing to send with
    address = chosen.get("cloud")
    service = outbox.service_of(address)
    filed = outbox.file_aside(store, service, by=began + QUICK_HOOK_SECONDS / 2)    # what was kept aside is this
    if filed:                                                                       # Chronicle's now, and said
        state["filed"] = filed_message(filed, service)
    event = events.codex_event(raw)
    try:
        kept: Path | None = outbox.keep(store, service, path, event)         # before anything heavy loads
    except outbox.NotKept as not_kept:
        kept, state["not_kept"] = None, str(not_kept)
    if kept is not None and (outbox.waits_behind(kept) or not outbox.ready(kept)
                             or outbox.session(kept) in outbox.aside_sessions(store)):
        return None                                             # an older event of its session goes first, one
                                                                # still kept aside among them, or it was kept before
                                                                # and refused, and waits (outbox.wait)
    if token is None and unread is None:                        # in the keychain: read now, the event kept, and
        keychain = importlib.import_module(".keychain", __package__)        # only as long as the request may wait
        by = began + QUICK_HOOK_SECONDS + (0.0 if kept is not None else QUICK_ANSWER_SECONDS)
        ended, token, failed = _in_time(lambda: keychain.get(place.token_name(store)), by)
        if not ended:
            unread = "the keychain did not answer in time"
        elif failed is not None:
            unread = str(failed) if isinstance(failed, (keychain.KeychainError, place.NoHome)) else \
                f"the keychain cannot be read: {type(failed).__name__}"
        elif token is None:
            if kept is not None:
                outbox.drop(kept)                               # no token here: as before, nothing is kept
            return None
    if unread is not None:                  # kept, it waits for a hook that can read the token; else it may be lost
        return unread_message(name, unread, state.get("not_kept")), kept is None
    web = importlib.import_module(".web", __package__)
    body = json.dumps(event, ensure_ascii=False).encode("utf-8")
    seconds = QUICK_HOOK_SECONDS + QUICK_ANSWER_SECONDS
    whole = kept is None                                        # no copy to send again: wait for the answer
    if address is not None:
        got, _error = send_then_go(lambda out: web.request(address, token, "POST", path, body, timeout=seconds,
                                                           sent=out), began, whole=whole)
    else:
        port = int(chosen.get("port") or place.DEFAULT_PORT)
        got, error = send_then_go(lambda out: web.post_local(port, token, path, body, timeout=seconds, sent=out),
                                  began, whole=whole)
        left = began + seconds - time.monotonic()
        if isinstance(error, web.Down) and left >= QUICK_START_SECONDS:     # started for the hooks that follow, as
            local = importlib.import_module(".local", __package__)          # for a turn, when there is time for it
            if local.ask(port, token, timeout=max(0.1, began + seconds - time.monotonic()))[0] != "other":
                _in_time(lambda: local._start_service(store, local._login_entry()), began + seconds)  # no longer
    took = got is not None and outbox.taken(got[0])
    if took and kept is not None:
        outbox.drop(kept)
    return (not_kept_message(name, state["not_kept"], took), True) if "not_kept" in state else None


def send_then_go(send: Callable[[threading.Event], Any], began: float,
                 whole: bool = False) -> tuple[Any, BaseException | None]:
    """Run *send* on a thread of its own and wait: until QUICK_HOOK_SECONDS after *began*, the hook's start, for its
    whole request to go out, which it says by setting the event it is given, then up to QUICK_ANSWER_SECONDS for the
    answer. With *whole*, for an event with no copy kept, it waits for both until QUICK_HOOK_SECONDS and
    QUICK_ANSWER_SECONDS have passed in all, the time the hook has. Either way it is done within the two from *began*.
    Returns what it gave and None, None and what it raised, or (None, None) when it had done neither in that time.
    The thread is left to finish on its own, and ends with the hook command."""
    deadline = began + QUICK_HOOK_SECONDS + QUICK_ANSWER_SECONDS
    out = threading.Event()
    done: list[tuple[Any, BaseException | None]] = []

    def run() -> None:
        try:
            done.append((send(out), None))
        except Exception as exc:  # noqa: BLE001 - whatever it was, the event waits in the outbox
            done.append((None, exc))
        finally:
            out.set()                       # an end of any kind ends the wait for the request to go out
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    out_by = deadline if whole else began + QUICK_HOOK_SECONDS
    if out.wait(max(0.0, out_by - time.monotonic())):
        answer_by = deadline if whole else time.monotonic() + QUICK_ANSWER_SECONDS     # by the deadline either way
        worker.join(max(0.0, answer_by - time.monotonic()))
    return done[0] if done else (None, None)


def main(argv: list[str]) -> int:
    """chronicle hook, as python -m parsica_chronicle hook runs it (__main__.py). A Codex Interrupt or SessionEnd is
    kept and sent here, with nothing else of the program loaded, and {} printed; one that could not be kept is said
    on stderr, and ends with NOT_KEPT. Any other hook goes on to bridge.hook with the JSON it was given. A command
    written wrong says so and ends with HOOK_MISTAKE, as main does, and one stopped by Ctrl+C, wherever it comes,
    says so in one line and ends with HOOK_STOPPED."""
    began = time.monotonic()                # a session start's time is counted from here (bridge.START_SECONDS)
    try:
        return _hook(argv, began)
    except KeyboardInterrupt:
        print(f"chronicle: {STOPPED}", file=sys.stderr)
        return HOOK_STOPPED


def _hook(argv: list[str], began: float) -> int:
    parser = argparse.ArgumentParser(prog="chronicle hook", description=(
        "Reads a hook's JSON on standard input and hands it to this computer's Chronicle service. It prints the "
        "journal a session start is answered with, and nothing else (for Codex, {}), and it never fails a session."))
    parser.add_argument("route", choices=("start", "turn", "end"),
                        help="start for SessionStart, turn for UserPromptSubmit and Stop (and Codex's Interrupt), end "
                             "for SessionEnd")
    parser.add_argument("--surface", choices=("code", "codex"), default="code", help="the client: Claude Code or Codex")
    parser.add_argument("--store", help=f"the store folder; default CHRONICLE_STORE_PATH, else {place.FOLDER} in your "
                                        "home folder")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        if stop.code not in (0, None):
            return HOOK_MISTAKE
        raise
    try:
        store = Path(args.store).expanduser() if args.store else place.default_store()
    except RuntimeError:            # no home folder to be found: for the usual folder (NoHome), or for a ~ named
        print(f"chronicle: {place.NO_HOME_STORE}", file=sys.stderr)
        return HOOK_MISTAKE
    if not store.is_absolute():
        print(f"chronicle: the store folder must be an absolute path, got {str(store)!r}", file=sys.stderr)
        return HOOK_MISTAKE
    body = sys.stdin.buffer.read()
    raw = quick_event(args.surface, body)
    if raw is not None:
        said = handle(store, args.route, raw)
        sys.stdout.buffer.write(b"{}\n")
        sys.stdout.buffer.flush()
        if said:
            text, ends = said
            print(text, file=sys.stderr)
            return NOT_KEPT if ends else 0
        return 0
    bridge = importlib.import_module(".bridge", __package__)
    return bridge.hook(store, args.route, args.surface, io.BytesIO(body), sys.stdout.buffer, began=began)
