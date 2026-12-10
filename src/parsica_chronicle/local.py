"""Local mode: one Chronicle service for one computer, reached only from that computer.

    chronicle local setup     make the store folder and the token, write the login entry, start the service
    chronicle local start     start the service now
    chronicle local stop      stop it, until the next start or the next login
    chronicle local status    whether it runs, where, and how it is set up
    chronicle local remove    stop it, take the login entry away, and switch its hooks and tools off until the next
                              setup; the store is never touched
    chronicle local open      open the journal page, the board or the store pages in a browser, signed in
    chronicle local run       the service itself, in the foreground: what the login entry runs

It is the same service as `chronicle serve`, with what a person's own computer needs settled for them:

- The store is the .chronicle folder in the home folder, unless CHRONICLE_STORE_PATH or --store names another.
  Only its owner can read it.
- It listens on 127.0.0.1 and answers only requests addressed to 127.0.0.1 or localhost (app.LocalMode).
- Its one token is made by setup and kept where the person chose: a file only they can read, which is what
  setup offers first, or the computer's keychain. It is never shown, never written into the login entry and
  never into the settings file, which records only which of the two places holds it.
- It backs its store up as the person chose (backup.py): a copy a day with the older ones thinned out, which
  is what setup offers first; a copy a day with every one kept; or only when asked.
- What local mode chose (the port, the token's place, the backups) is saved in the store folder's settings.json.
- A browser is signed in with a link that works once and for a minute (signin.py), so the token never reaches
  the browser, the clipboard or an address. On a Mac and on Windows the link is handed over in a file only its
  owner can read; elsewhere it is handed over as the address to open.

Nothing here deletes a store. remove takes the login entry away and leaves a mark in the store folder's settings:
until setup is run again, Chronicle's hooks and tools do nothing and never start the service (bridge.py), so a
plugin or a client that is still connected keeps nothing. start and open still run the service, to look at it.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import autostart, backup, keychain, private, settings, signin
from .config import ConfigError, load
from .extras import program, program_words, quoted, typed
# Where a store folder is, and its token's place and name, as a hook reads them too (place.py).
from .place import (ADDRESS, DEFAULT_PORT, FOLDER, NO_HOME_STORE, TOKEN_FILE, TOKEN_NAME, NoHome, default_store,
                    token_name)

HOSTS = ("127.0.0.1", "localhost")      # the names the service answers to
TOKEN_STORES = settings.LOCAL_TOKEN_STORES
DEFAULT_TOKEN_STORE = "file"            # what setup offers first, and uses when no one is there to ask
LOG_FILE = "local.log"
SIGN_IN_FILE = "sign-in.html"           # in the store folder: what hands a sign-in link to the browser
START_SECONDS = 20.0                    # how long start waits for the service to answer
STOP_SECONDS = 15.0


log = logging.getLogger("parsica_chronicle.local")


class LocalError(Exception):
    """A local command that cannot go on. The message says why and never holds the token."""


# ---------------------------------------------------------------------- the store folder

def store_folder(args: argparse.Namespace) -> Path:
    named = getattr(args, "store", None)
    try:
        path = Path(named).expanduser() if named else default_store()
    except RuntimeError:            # no home folder to be found: for the usual folder (NoHome), or for a ~ named
        raise LocalError(NO_HOME_STORE) from None
    if not path.is_absolute():
        raise LocalError(f"the store folder must be an absolute path, got {str(path)!r}")
    return path


def prepare_folder(path: Path) -> list[str]:
    """Make the store folder when it is not there, and make sure only its owner can read it. Returns what a
    person should be told. On Windows a folder made here is made private as Python makes it (3.12.4 and later), and
    one there already keeps its place's protection: see the point on who can read the store, under "On your own
    computer" in docs/local-details.md."""
    notes: list[str] = []
    try:
        if not path.exists():
            path.mkdir(mode=0o700, parents=True)
        elif not path.is_dir():
            raise LocalError(f"{path} is not a folder")
        if os.name == "posix":
            mode = path.stat().st_mode & 0o777
            if mode & 0o077:
                os.chmod(path, 0o700)
                notes.append(f"{path} could be read by other accounts on this computer; now only you can read it.")
    except OSError as exc:
        raise LocalError(f"{path} cannot be used as the store folder: {type(exc).__name__}") from None
    return notes


# ---------------------------------------------------------------------- what was chosen

def chosen(store: Path) -> dict[str, Any]:
    """What local mode saved in this store folder: the port and the token's place, each only when chosen."""
    try:
        return settings.local(settings.read(store))
    except settings.SettingsError as exc:
        raise LocalError(str(exc)) from None


def save_choices(store: Path, **changes: Any) -> None:
    try:
        saved = settings.read(store)
        settings.write(store, {**saved, settings.LOCAL: {**settings.local(saved), **changes}})
    except settings.SettingsError as exc:
        raise LocalError(str(exc)) from None


def is_removed(store: Path) -> bool:
    """Whether chronicle local remove was run here, and setup not since. While it was, Chronicle's hooks and tools
    do nothing and never start the service (bridge.py)."""
    return chosen(store).get("removed") is True


def _mark_removed(store: Path, removed: bool) -> None:
    """Set the mark remove leaves, or take it away, keeping every other choice as it is."""
    try:
        saved = settings.read(store)
        mine = {key: value for key, value in settings.local(saved).items() if key != "removed"}
        if removed:
            mine["removed"] = True
        settings.write(store, {**saved, settings.LOCAL: mine})
    except settings.SettingsError as exc:
        raise LocalError(str(exc)) from None


def port_of(store: Path) -> int:
    return int(chosen(store).get("port") or DEFAULT_PORT)


def backups_of(store: Path) -> str:
    """How this store is backed up. A store set up before backups were asked about is backed up only when asked,
    until setup is run again: nothing starts copying, or removing copies, that a person did not choose."""
    return str(chosen(store).get("backups") or "manual")


def cloud_address(store: Path) -> str | None:
    """The web address of the Chronicle in the cloud this computer connects to (remote.py), or None when this
    store folder is a local service's, or nothing yet. One folder is one or the other."""
    found = chosen(store).get("cloud") if store.is_dir() else None
    return found if isinstance(found, str) and found else None


def _forget(store: Path, *names: str) -> None:
    """Take choices out of the settings, keeping every other one as it is."""
    try:
        saved = settings.read(store)
        mine = {key: value for key, value in settings.local(saved).items() if key not in names}
        settings.write(store, {**saved, settings.LOCAL: mine})
    except settings.SettingsError as exc:
        raise LocalError(str(exc)) from None


def _no_cloud_here(store: Path, instead: str) -> None:
    """Local mode's commands do not run in a store folder that connects to a Chronicle in the cloud: there is no
    service on this computer to start, stop, open or ask (remote.py)."""
    address = cloud_address(store)
    if address is not None:
        raise LocalError(f"this computer connects to Chronicle in the cloud, at {address}, and runs no Chronicle of "
                         f"its own. {instead}")


# ---------------------------------------------------------------------- the token

def _token_path(store: Path) -> Path:
    return store / TOKEN_FILE


def _read_file_token(store: Path) -> str | None:
    try:
        return _token_path(store).read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LocalError(f"{_token_path(store)} cannot be read: {type(exc).__name__}") from None


def _write_private(where: Path, text: str) -> None:
    """Write *where* whole, through a file beside it that only its owner can read from the moment it exists, on
    every system (private.replace)."""
    try:
        private.replace(where, text.encode("utf-8"))
    except OSError as exc:
        raise LocalError(f"{where} cannot be written: {type(exc).__name__}") from None


def _write_file_token(store: Path, token: str) -> None:
    _write_private(_token_path(store), token + "\n")


def _keychain(doing: Callable[[], Any]) -> Any:
    try:
        return doing()
    except (keychain.KeychainError, NoHome) as exc:
        raise LocalError(str(exc)) from None


def ready_keychain() -> None:
    """Before a token is kept in this computer's keychain. Where this Chronicle lacks the keyring package, which
    reaches the keychain, it is installed first, the way chronicle key installs it (commands.have_keyring). Then the
    keychain itself is tried, so that what cannot work is said before anything is made or moved."""
    from .commands import have_keyring          # commands asks this module who is there to ask, so not at the top

    if not have_keyring():
        raise LocalError("the token was not put in this computer's keychain: the keyring package, which reaches "
                         "it, could not be installed. To keep the token in a file instead, run this again with "
                         "--token-store file")
    _keychain(keychain.ready)


def read_token(store: Path) -> str | None:
    """The service's token, from the place setup recorded, or None when there is none yet."""
    return token_kept(store, chosen(store).get("token"))


def token_kept(store: Path, where: Any) -> str | None:
    """The token from *where*, the place the settings record for it, for a caller that has read them already: a
    hook reads its settings once (bridge.py). None when no place is recorded, or nothing is there."""
    if where == "keychain":
        return _keychain(lambda: keychain.get(token_name(store)))
    if where == "file":
        return _read_file_token(store)
    return None


def keep_token(store: Path, where: str, given: str | None = None) -> str:
    """Make sure there is a token, kept in *where*: file or keychain. A token already here is kept, and moved when
    the place changes, so nothing set up before stops working; with none, one is made. *given* is a token from
    elsewhere, a Chronicle in the cloud's (remote.py), kept in place of any before it. Returns what was done, in
    words; never the token."""
    if where not in TOKEN_STORES:
        raise LocalError(f"the token can be kept in one of: {', '.join(TOKEN_STORES)}")
    if where == "keychain":
        ready_keychain()                        # said before anything is moved, not after
    before = chosen(store).get("token")
    token = read_token(store)
    changed = given is not None and token is not None and token != given
    made = token is None and given is None
    if given is not None:
        token = given
    elif made:
        token = secrets.token_urlsafe(36)
    if where == "keychain":
        _keychain(lambda: keychain.put(token_name(store), token))
        _token_path(store).unlink(missing_ok=True)
    else:
        _write_file_token(store, token)
        if before == "keychain":
            _keychain(lambda: keychain.remove(token_name(store)))
    save_choices(store, token=where)
    place = "this computer's keychain" if where == "keychain" else "a file only you can read"
    if made:
        return f"made, and kept in {place}"
    if changed:
        return f"changed, and kept in {place}"
    return f"kept as it was, in {place}" if before == where else f"moved to {place}"


def forget_token(store: Path) -> None:
    """Take this computer's copy of the token away, from the file or the keychain, and the record of where it was.
    Only for a token that is a copy of one kept elsewhere: a Chronicle in the cloud's, when local mode takes this
    folder over."""
    if chosen(store).get("token") == "keychain":
        _keychain(lambda: keychain.remove(token_name(store)))
    _token_path(store).unlink(missing_ok=True)
    _forget(store, "token")


# ---------------------------------------------------------------------- asking the service

def ask(port: int, token: str | None, path: str = "/health", *, post: bool = False,
        timeout: float = 2.0) -> tuple[str, dict[str, Any]]:
    """One request to the local service. Returns what was found and the JSON it answered with:

        up      a Chronicle that takes this token
        other   something answers on the port and it is not that: another program, or a Chronicle with another token
        down    nothing answers
    """
    import urllib.error             # here and not at the top: a hook command starts faster without them
    import urllib.request

    request = urllib.request.Request(f"http://{ADDRESS}:{port}{path}", method="POST" if post else "GET",
                                     data=b"" if post else None,
                                     headers={"Authorization": f"Bearer {token}"} if token else {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # never through a proxy
    try:
        with opener.open(request, timeout=timeout) as reply:
            body = json.loads(reply.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError:
        return "other", {}
    except (OSError, ValueError):
        return "down", {}
    if post or (isinstance(body, dict) and body.get("service") == "chronicle"):
        return "up", body if isinstance(body, dict) else {}
    return "other", {}


def _wait(until: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if until():
            return True
        time.sleep(0.2)
    return until()


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        return probe.connect_ex((ADDRESS, port)) != 0


# ---------------------------------------------------------------------- running it

def service_command(store: Path) -> list[str]:
    """The command that runs the service, as the login entry holds it. On Windows the windowless Python is used
    when it is there, so no console window stays open."""
    python = Path(sys.executable)
    if os.name == "nt" and (python.with_name("pythonw.exe")).exists():
        python = python.with_name("pythonw.exe")
    return [str(python), "-m", "parsica_chronicle", "local", "run", "--store", str(store)]


def command_line(store: Path, *words: str) -> str:
    """A chronicle command as a person types it: the program by the bare word where this computer's PATH finds it
    and by its full path where it does not (extras.program_words), the store folder named when it is not the usual
    one, and every word quoted for this computer's shell where it needs it, so a folder with spaces in its name
    stays whole."""
    return typed([*program_words(), *words] + ([] if Path(store) == Path.home() / FOLDER else ["--store", str(store)]))


def bridge_command(store: Path) -> str:
    """The command a client is given to start the bridge (bridge.py), written out so that it works whatever is
    on the PATH: this Python, by its full path. The store folder is named only when it is not the usual one. It is
    the end of a line a person types, so each word is quoted as that line's shell needs it (extras.quoted)."""
    words = [sys.executable, "-m", "parsica_chronicle", "mcp"]
    if store != Path.home() / FOLDER:
        words += ["--store", str(store)]
    return quoted(words)


def spawn(store: Path) -> subprocess.Popen:
    """Start the service as a process of its own, which stays up when this command ends."""
    options: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                               "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        options["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0)
                                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        options["start_new_session"] = True
    try:
        return subprocess.Popen(service_command(store), **options)
    except OSError as exc:
        raise LocalError(f"the service could not be started: {type(exc).__name__}") from None


def private_log(path: Path, most: int = 2_000_000) -> logging.Handler:
    """A log kept to *most* bytes and two before it, whose file is its owner's alone from its first moment on every
    system (private.create): the first one, and each new one a rollover starts."""
    from logging.handlers import RotatingFileHandler

    class PrivateLog(RotatingFileHandler):
        def _open(self):  # noqa: ANN202 - logging's own
            try:
                os.close(private.create(Path(self.baseFilename)))
            except FileExistsError:
                pass                                        # there already: added to as it is
            return super()._open()

    return PrivateLog(path, maxBytes=most, backupCount=2, encoding="utf-8")


def _log_to(store: Path) -> None:
    """The service's log: local.log in the store folder, readable only by its owner, kept to a few megabytes."""
    handlers: list[logging.Handler] = [private_log(store / LOG_FILE)]
    if sys.stderr is not None:                  # the windowless Python on Windows has none
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s",
                        handlers=handlers, force=True)


def run(store: Path) -> int:
    """The service, in the foreground. It ends with status 0 when it was asked to stop, and when it finds this
    store's service already running; the system that keeps it up starts it again only after any other end."""
    prepare_folder(store)
    token = read_token(store)
    if token is None:
        raise LocalError(f"this computer is not set up yet: run {program()} local setup")
    port = port_of(store)
    if ask(port, token)[0] == "up":
        print(f"Chronicle is already running on this computer, at http://{ADDRESS}:{port}.")
        return 0
    # A sign-in link left in its file was made by a service that has ended, so it opens nothing any more.
    (store / SIGN_IN_FILE).unlink(missing_ok=True)
    # From here on the service writes its log. A service started at login, or as a process of its own, has
    # no screen to say anything on, so whatever stops it from starting has to be in the log.
    _log_to(store)
    try:
        return _serve(store, token, port)
    except (ConfigError, LocalError) as exc:
        log.error("the service could not start: %s", exc)
        raise
    except Exception:
        log.exception("the service could not start")
        raise


def _serve(store: Path, token: str, port: int) -> int:
    # The same settings as the service anywhere, with the three things one computer settles for itself: the
    # store folder, the one token, and no public hostname.
    env = {name: value for name, value in os.environ.items() if name not in ("CHRONICLE_TOKENS", "CHRONICLE_HOST")}
    env["CHRONICLE_STORE_PATH"] = str(store)
    env["CHRONICLE_TOKENS"] = token
    import uvicorn

    from .app import LocalMode, create_app

    holder: dict[str, Any] = {}
    app = create_app(load(env), local=LocalMode(hosts=HOSTS, port=port,
                                               stop=lambda: setattr(holder["server"], "should_exit", True)))
    holder["server"] = uvicorn.Server(uvicorn.Config(app, host=ADDRESS, port=port, log_level="info",
                                                     access_log=False, log_config=None))
    keeper = backup.Keeper(store, backups_of(store))    # the store's own backups, when the person chose them
    keeper.start()
    try:
        holder["server"].run()
    finally:
        keeper.stop()
    return 0


def last_log_line(store: Path) -> str:
    """The last line the service wrote to its log, for a person told that it did not start. Empty when there is
    none. The token is never in the log; it is taken out here all the same."""
    try:
        with open(store / LOG_FILE, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 4000))
            lines = [line.strip() for line in handle.read().decode("utf-8", "replace").splitlines() if line.strip()]
    except OSError:
        return ""
    if not lines:
        return ""
    token = read_token(store)
    return (lines[-1].replace(token, "[the token]") if token else lines[-1])[:400]


# ---------------------------------------------------------------------- the commands

def _row(label: str, value: str) -> None:
    print(f"  {label:<21}{value}")


def _holds(counts: dict[str, Any]) -> str:
    """What a store holds, as status says it: its records and its journal entries, a count of one in the singular
    ("1 record and 2 journal entries")."""
    records, journal = counts.get("records", 0), counts.get("journal", 0)
    return (f"{records} {'record' if records == 1 else 'records'} and "
            f"{journal} {'journal entry' if journal == 1 else 'journal entries'}")


def _a_console_on_windows() -> bool:
    """Whether standard input is a real console on Windows. There the null device also says it is a terminal,
    so a command run with no one at it would be asked a question nobody can answer. A real console has a
    console mode, and nothing else does. Whatever cannot be told is taken as no one being there."""
    try:
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        mode = ctypes.c_ulong()
        return bool(ctypes.windll.kernel32.GetConsoleMode(ctypes.c_void_p(handle), ctypes.byref(mode)))
    except Exception:  # noqa: BLE001
        return False


def someone_to_ask() -> bool:
    """Whether a person is at a terminal to answer a question."""
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    return _a_console_on_windows() if os.name == "nt" else True


def _answer(prompt: str) -> str | None:
    """What a person typed, or None when no one answered: the input ended before a line came."""
    try:
        return input(prompt).strip().lower()
    except EOFError:
        print()
        return None


def token_store_known(given: str | None, before: Any) -> str | None:
    """Where the token is kept, where that is known with nobody asked: what the command line names, else what was
    chosen before. None where a person would be asked. Setup readies the keychain on this, before it asks, stops
    or forgets anything (ready_keychain)."""
    return given or (before if before in TOKEN_STORES else None)


def _choose_token_store(given: str | None, before: str | None) -> str:
    """Where the token is kept: what the command line names; else what was chosen before; else what a person
    answers when one is there to ask; else the first choice."""
    known = token_store_known(given, before)
    if known:
        return known
    if not someone_to_ask():
        return DEFAULT_TOKEN_STORE
    print("Where should Chronicle keep its token on this computer?")
    print("  1. In a file only you can read, in the store folder (press Enter for this)")
    print("  2. In this computer's keychain")
    while True:
        answer = _answer("Your choice [1]: ")
        if answer is None:                      # no one answered after all: the first choice
            return DEFAULT_TOKEN_STORE
        if answer in ("", "1", "file"):
            return "file"
        if answer in ("2", "keychain"):
            return "keychain"
        print("Type 1 or 2, or press Enter for 1.")


def _choose_backups(given: str | None, before: str | None) -> str:
    """How the store is backed up: what the command line names; else what was chosen before; else what a person
    answers when one is there to ask; else the first choice."""
    if given:
        return given
    if before in backup.POLICIES:
        return before
    if not someone_to_ask():
        return backup.DEFAULT_POLICY
    print("How should Chronicle back up its store on this computer?")
    print(f"  1. A copy a day; the {backup.DAYS_KEPT} newest are kept, and one a week for the {backup.WEEKS_KEPT} "
          "weeks before them (press Enter for this)")
    print("  2. A copy a day; every copy is kept")
    print(f"  3. Only when you ask: {program()} backup")
    while True:
        answer = _answer("Your choice [1]: ")
        if answer is None:                      # no one answered after all: the first choice
            return backup.DEFAULT_POLICY
        if answer in ("", "1", "rolling"):
            return "rolling"
        if answer in ("2", "all"):
            return "all"
        if answer in ("3", "manual"):
            return "manual"
        print("Type 1, 2 or 3, or press Enter for 1.")


def _login_entry() -> Any:
    return autostart.entry()


def _start_service(store: Path, entry: Any) -> Any:
    """Start it by the system that keeps it up, where one does, and as a process of its own elsewhere. Returns
    that process when it started one here, so that a caller can tell when it has already ended."""
    if entry is not None and entry.keeps_it_up and entry.installed() and entry.start():
        return None
    return spawn(store)


def _bring_up(store: Path, entry: Any) -> bool:
    """Start the service and wait for it to answer. False when it did not answer in time, or when the process
    started for it has already ended: there is then nothing to wait for."""
    port = port_of(store)
    token = read_token(store)
    child = _start_service(store, entry) if ask(port, token)[0] != "up" else None

    def settled() -> bool:
        return ask(port, token)[0] == "up" or (child is not None and child.poll() is not None)

    _wait(settled, START_SECONDS)
    return ask(port, token)[0] == "up"


def cmd_setup(args: argparse.Namespace) -> int:
    store = store_folder(args)
    notes = prepare_folder(store)
    address = cloud_address(store)
    if address is not None and not is_removed(store):
        raise LocalError(f"this computer connects to Chronicle in the cloud, at {address}. One store folder is one or "
                         f"the other. To run Chronicle on this computer instead, first run {program()} cloud remove: "
                         "it keeps everything here, and the Chronicle in the cloud is untouched.")
    if args.port is not None and not 1024 <= args.port <= 65535:        # said before anything is installed
        raise LocalError("the port must be a number from 1024 to 65535")
    # A token that goes in the keychain: what reaches it is installed and tried first, before anything here is
    # forgotten, stopped or asked. A removed connection's own place for its token goes with it, so it does not count.
    if token_store_known(args.token_store, None if address is not None else chosen(store).get("token")) == "keychain":
        ready_keychain()
    if address is not None:                             # removed: this folder becomes a local service's
        forget_token(store)                             # the cloud's token stays in the cloud account
        _forget(store, "cloud")
        notes.append(f"This computer no longer connects to the Chronicle in the cloud at {address}. That Chronicle, "
                     "and everything in it, is untouched.")
    before = chosen(store)
    port = args.port if args.port is not None else int(before.get("port") or DEFAULT_PORT)
    if not 1024 <= port <= 65535:
        raise LocalError("the port must be a number from 1024 to 65535")
    old_port, old_token = int(before.get("port") or DEFAULT_PORT), read_token(store)
    running = old_token is not None and ask(old_port, old_token)[0] == "up"
    if running and old_port != port:                    # it has to come up again on the new port
        _stop(store)
        running = False
    if not running and not port_is_free(port):
        raise LocalError(f"port {port} on this computer is in use by something else. Pick another with: "
                         f"{program()} local setup --port NUMBER")
    where = _choose_token_store(args.token_store, before.get("token"))
    if where == "keychain":
        ready_keychain()                                # the answer just given: said before the next question
    backups = _choose_backups(args.backups, before.get("backups"))
    token_note = keep_token(store, where)
    save_choices(store, port=port, backups=backups)
    _mark_removed(store, False)                         # set up again: what remove switched off is on again
    if running and backups != before.get("backups"):    # a running service reads how to back up when it starts
        _stop(store)

    entry = _login_entry()
    login = "no: you asked for none"
    if args.no_login_start:
        if entry is not None and entry.installed():
            login = f"yes: {entry.kind} from an earlier setup was left as it is"
    elif entry is None:
        login = "no: Chronicle does not know how on this kind of computer"
    else:
        why_not = entry.unavailable()
        if why_not:
            login = f"no: {why_not}"
        else:
            try:
                entry.install(service_command(store))
                login = f"yes: {entry.kind}"
            except autostart.AutostartError as exc:
                login = f"no: {exc}"
    up = _bring_up(store, None if args.no_login_start else entry)

    print("Chronicle is set up on this computer." if up else "Chronicle is set up on this computer, but the "
          "service did not answer yet.")
    _row("Store folder", f"{store} (only you can read it)")
    _row("Token", token_note)
    _row("Address", f"http://{ADDRESS}:{port} (this computer only)")
    _row("Starts at login", login)
    _row("Backups", backup.policy_in_words(backups))
    _row("Running", "yes" if up else f"no; its log is {store / LOG_FILE}")
    if not up and last_log_line(store):
        _row("", f"The log ends: {last_log_line(store)}")
    for note in notes:
        print(note)
    if login.startswith("no"):
        print("Without a login entry the service starts when you ask, and when a tool connected to it needs it: "
              f"{program()} local start.")
    print("\nNext, connect a tool to it. For Claude Code:")
    print(f"  claude mcp add --scope user chronicle -- {bridge_command(store)}")
    print("Chronicle's docs/connect.md has the hooks, and Codex, under \"Connect Claude Code and Codex\".")
    return 0 if up else 1


def cmd_start(args: argparse.Namespace) -> int:
    store = store_folder(args)
    _no_cloud_here(store, f"To see how it is: {program()} cloud status")
    token = read_token(store) if store.is_dir() else None
    if token is None:
        raise LocalError(f"this computer is not set up yet: run {program()} local setup")
    port = port_of(store)
    found = ask(port, token)[0]
    if found == "up":
        print(f"Chronicle is already running, at http://{ADDRESS}:{port}.")
        return 0
    if found == "other":
        raise LocalError(f"something else answers on port {port} of this computer. Pick another port with: "
                         f"{program()} local setup --port NUMBER")
    if not _bring_up(store, _login_entry()):
        said = last_log_line(store)
        raise LocalError(f"the service was started and did not answer within {START_SECONDS:.0f} seconds. "
                         f"Its log is {store / LOG_FILE}" + (f". The log ends: {said}" if said else ""))
    print(f"Chronicle is running, at http://{ADDRESS}:{port}.")
    return 0


def _stop(store: Path) -> bool:
    """Ask the running service to stop, and wait for it. True when it was running and has stopped."""
    port, token = port_of(store), read_token(store)
    if token is None or ask(port, token)[0] != "up":
        return False
    ask(port, token, "/local/stop", post=True)
    if not _wait(lambda: ask(port, token)[0] == "down", STOP_SECONDS):
        raise LocalError(f"the service was asked to stop and still answers after {STOP_SECONDS:.0f} seconds")
    return True


def cmd_stop(args: argparse.Namespace) -> int:
    store = store_folder(args)
    if not store.is_dir():
        print("Chronicle is not set up on this computer, so nothing is running.")
        return 0
    if _stop(store):
        entry = _login_entry()
        again = "at your next login, or with" if entry is not None and entry.installed() else "with"
        print(f"Chronicle has stopped. It starts again {again}: {program()} local start.")
    else:
        print("Chronicle was not running.")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    store = store_folder(args)
    _no_cloud_here(store, f"To see how it is: {program()} cloud status")
    token = read_token(store) if store.is_dir() else None
    if token is None:
        print(f"Chronicle is not set up on this computer (store folder: {store}). To set it up: "
              f"{program()} local setup")
        return 1
    saved = chosen(store)
    port = port_of(store)
    found, health = ask(port, token)
    entry = _login_entry()
    place = "this computer's keychain" if saved.get("token") == "keychain" else "a file only you can read"
    if found == "up":
        running = f"yes (process {health['pid']})" if health.get("pid") else "yes"
    elif found == "other":
        running = f"no: something else answers on port {port}"
    else:
        running = "no"
    _row("Running", running)
    _row("Address", f"http://{ADDRESS}:{port} (this computer only)")
    _row("Store folder", str(store))
    _row("Token", f"kept in {place}")
    _row("Starts at login", f"yes: {entry.kind}" if entry is not None and entry.installed() else "no")
    if saved.get("removed"):
        _row("Removed", "yes: its hooks and tools do nothing until it is set up again")
    _row("Backups", backup.in_words(store, backups_of(store)))
    if found == "up":
        counts = (health.get("stats") or {}).get("counts") or {}
        _row("Holds", _holds(counts))
        _row("Conversation copies", "on" if health.get("conversation_copies", True) else "off")
        browsers = (health.get("sign_ins") or {}).get("browsers", 0)
        _row("Browsers signed in", f"{browsers} ({program()} local stop signs them out)" if browsers else "none")
        worker = health.get("worker") or {}
        _row("Background work", str(worker.get("state", "off"))
             + (f": {worker['reason']}" if worker.get("reason") and worker.get("provider") != "none" else ""))
    return 0 if found == "up" else 1


def cmd_remove(args: argparse.Namespace) -> int:
    store = store_folder(args)
    _no_cloud_here(store, f"To switch it off on this computer: {program()} cloud remove")
    token = read_token(store) if store.is_dir() else None
    if token is not None:
        # The mark first: from here on no hook and no tool starts the service again, whatever is still connected.
        _mark_removed(store, True)
    was_up = token is not None and ask(port_of(store), token)[0] == "up"
    entry = _login_entry()
    try:                                        # the entry next, so nothing starts the service again at login
        removed = entry.remove() if entry is not None else False
    except autostart.AutostartError as exc:
        raise LocalError(str(exc)) from None
    if was_up:
        _stop(store)                            # a no-op when taking the entry away already stopped it
    print("The login entry was removed." if removed else "There was no login entry to remove.")
    print("The service was stopped." if was_up else "The service was not running.")
    if token is not None:
        print(f"Chronicle is switched off on this computer until it is set up again ({program()} local setup): its "
              "hooks and tools do nothing and never start it, even where they are still connected. The mark that "
              f"says so is in the store folder's settings. {program()} local start and {program()} local open still "
              "run it, to look at the journal.")
    if store.is_dir():
        print(f"Your store was not touched: {store} still holds the journal, the records, the token and the "
              "settings. Chronicle never deletes a store.")
    return 0


PAGES = signin.PAGES


def _kind_of_computer() -> str:
    """mac, windows or other: which way a sign-in link is handed to the browser."""
    if sys.platform == "darwin":
        return "mac"
    return "windows" if os.name == "nt" else "other"


def _write_sign_in_file(store: Path, link: str) -> Path:
    """A page in the store folder that takes the browser to *link*, readable by its owner alone from the start,
    and written whole in place of the one before it. The link is in the file and nowhere else on the way."""
    where = store / SIGN_IN_FILE
    _write_private(where, signin.file_page(link))       # in the look every sign-in page has
    return where


# What asks a Mac which program opens web addresses. It prints that program's path.
_MAC_BROWSER_SCRIPT = ('ObjC.import("AppKit"); $.NSWorkspace.sharedWorkspace.URLForApplicationToOpenURL('
                       '$.NSURL.URLWithString("http://127.0.0.1/")).path.js')


def _mac_browser() -> str | None:
    """The program that opens web addresses on this Mac, or None when it cannot be told."""
    try:
        done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _MAC_BROWSER_SCRIPT],
                              capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = done.stdout.strip()
    return found if done.returncode == 0 and found.startswith("/") and found.endswith(".app") else None


def _windows_browser() -> str | None:
    """The program that opens web addresses on this Windows computer, or None when it cannot be told."""
    try:
        import ctypes

        size = ctypes.c_ulong(2048)
        found = ctypes.create_unicode_buffer(size.value)
        # AssocQueryStringW(no flags, ASSOCSTR_EXECUTABLE = 2, what opens "http", ...): 0 when it found one.
        failed = ctypes.windll.shlwapi.AssocQueryStringW(0, 2, "http", "open", found, ctypes.byref(size))
    except Exception:  # noqa: BLE001 - whatever cannot be told is left to the system
        return None
    return found.value if failed == 0 and found.value.lower().endswith(".exe") else None


def _open_file_in_browser(page: Path) -> bool:
    """Open *page*, a file, in this computer's browser. The browser is named where it can be told: a file like
    this one may be set to open in an editor, and a web address never is. Only the file's place is ever on a
    command line, never what the file holds."""
    try:
        if _kind_of_computer() == "mac":
            browser = _mac_browser()
            ways = ([["/usr/bin/open", "-a", browser, str(page)]] if browser else []) + [["/usr/bin/open", str(page)]]
            return any(subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      timeout=30).returncode == 0 for argv in ways)
        browser = _windows_browser()
        if browser:
            try:
                subprocess.Popen([browser, page.as_uri()], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, close_fds=True)
                return True
            except OSError:
                pass                            # a browser that cannot be started this way: the system's own way
        os.startfile(str(page))                 # the program this computer opens such a file with
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


def _in_browser(link: str, store: Path) -> bool:
    """Hand a sign-in link to this computer's browser. True when a browser was asked to open it.

    On a Mac and on Windows the link goes into a file only its owner can read, and the browser is asked to open
    the file: the link itself is then on no command line, where another account on the computer could see it.
    Elsewhere the link is the address the browser is asked to open, since a browser installed as a snap or a
    flatpak, as on Ubuntu, cannot read such a file."""
    if _kind_of_computer() != "other":
        page = _write_sign_in_file(store, link)
        if _open_file_in_browser(page):
            return True
        page.unlink(missing_ok=True)            # nothing opened it, so it is not left behind
        return False
    import webbrowser

    try:
        return bool(webbrowser.open(link))
    except Exception:  # noqa: BLE001 - a computer with no browser is given the link to paste instead
        return False


# What local open uses to reach the browser. Tests put a stand-in here, so none opens one.
BROWSER: Callable[[str, Path], bool] = _in_browser


def cmd_open(args: argparse.Namespace) -> int:
    """Open the journal page, the board or the store pages in a browser, signed in. The service makes a link that works
    once and for a minute, and the browser that follows it stays signed in for the pages that only read. The
    token is not in the link, and is never shown, copied or put in an address."""
    store = store_folder(args)
    address = cloud_address(store)
    _no_cloud_here(store, f"Its journal is at {address}/journal.md: any name, and the token as the password.")
    token = read_token(store) if store.is_dir() else None
    if token is None:
        raise LocalError(f"this computer is not set up yet: run {program()} local setup")
    port = port_of(store)
    if ask(port, token)[0] == "other":
        raise LocalError(f"something else answers on port {port} of this computer. Run: {program()} local status")
    if not _bring_up(store, _login_entry()):
        raise LocalError(f"the service is not running and did not start. Its log is {store / LOG_FILE}")
    found, made = ask(port, token, f"/local/sign-in?page={args.page}", post=True)
    path = made.get("path") if found == "up" else None
    if not isinstance(path, str) or not path.startswith("/local/enter?code="):
        raise LocalError("the running service made no sign-in link. It was most likely started by an older "
                         f"Chronicle than this one. Run {program()} local stop, then {program()} local start, and try "
                         "again")
    link = f"http://{ADDRESS}:{port}{path}"
    what = {"journal": "the journal", "board": "the board", "front": "the board"}.get(args.page, "the store pages")
    hours = signin.SESSION_SECONDS // 3600
    if not args.no_browser and BROWSER(link, store):
        print(f"Opening {what} in your browser, signed in: http://{ADDRESS}:{port}{PAGES[args.page]}")
        print(f"That browser stays signed in for {hours} hours, or until the service stops, and only for the "
              "pages that read: the journal and the store. It was never given the token.")
        return 0
    if not args.no_browser:
        print("No browser could be opened from here.")
    print(f"To open {what} signed in, open this link in a browser on this computer. It works once, and for "
          f"{signin.LINK_SECONDS} seconds:")
    print(link)
    print(f"That browser then stays signed in for {hours} hours, or until the service stops, and only for the "
          "pages that read. The token is not in the link.")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    store = store_folder(args)
    _no_cloud_here(store, f"To see how it is: {program()} cloud status")
    try:
        return run(store)
    except ConfigError as exc:
        raise LocalError(str(exc)) from None


def add_parsers(sub: Any) -> None:
    """The local mode commands, on the command line's subparsers: chronicle local ACTION."""
    local = sub.add_parser("local", help="run Chronicle on this computer: setup, start, stop, status, remove",
                           description="Run Chronicle on this computer, for this computer only.")
    actions = local.add_subparsers(dest="action", required=True)

    def action(name: str, summary: str, func: Callable[[argparse.Namespace], int]) -> argparse.ArgumentParser:
        p = actions.add_parser(name, help=summary, description=summary)
        p.add_argument("--store", help=f"the store folder; default CHRONICLE_STORE_PATH, else {FOLDER} in your "
                                       "home folder")
        p.set_defaults(func=func)
        return p

    p = action("setup", "set Chronicle up on this computer and start it", cmd_setup)
    p.add_argument("--port", type=int, help=f"the port on this computer (default {DEFAULT_PORT})")
    p.add_argument("--token-store", choices=TOKEN_STORES,
                   help="where the token is kept; asked when left out, with file offered first")
    p.add_argument("--backups", choices=backup.POLICIES,
                   help="how the store is backed up; asked when left out, with rolling offered first: a copy a day, "
                        "the older ones thinned out. all keeps every daily copy; manual makes none unless asked")
    p.add_argument("--no-login-start", action="store_true", help="do not start Chronicle when you log in")
    action("start", "start Chronicle on this computer now", cmd_start)
    action("stop", "stop it, until the next start or the next login", cmd_stop)
    action("status", "show whether it runs and how it is set up", cmd_status)
    action("remove", "stop it, remove the login entry, and switch its hooks and tools off until the next setup; the "
                     "store is never touched", cmd_remove)
    p = action("open", "open the journal page, the board or the store pages in a browser, signed in", cmd_open)
    p.add_argument("page", nargs="?", choices=tuple(PAGES), default="journal", metavar="{journal,board,store}",
                   help="journal for the journal page (the default), board for the bulletin board, store for the "
                        "pages that browse the store")
    p.add_argument("--no-browser", action="store_true",
                   help="open nothing; show the sign-in link, to paste into a browser on this computer")
    action("run", "the service itself, in the foreground (what the login entry runs)", cmd_run)
