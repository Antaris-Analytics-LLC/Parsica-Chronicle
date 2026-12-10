"""This computer's side of a Chronicle in a person's own cloud account (cloud.py runs the service there).

    chronicle cloud setup     the guided command. At Fly.io it makes and deploys the service itself, with Fly.io's
                              own tool (fly.py). At Render: the hosting service's steps, the service's web address,
                              and its token at a hidden prompt, both checked. Either way the address and the token
                              are then kept on this computer for Claude Code and Codex, and the steps for Claude
                              chat and ChatGPT given with the address filled in
    chronicle cloud status    whether it answers, whether it takes this computer's token, and what it holds
    chronicle cloud backup    a checked copy of the whole store, saved on this computer
    chronicle cloud remove    Chronicle's tools and hooks switched off on this computer; everything kept

Claude Code and Codex reach the service through the bridge (bridge.py), as they reach a local one: the bridge reads
the token where setup put it, the keychain or a file only its owner can read, and sends it in a header, so no
client's settings ever hold it. With a cloud address in the store folder's settings (local.cloud_address), the
bridge and the hooks send to that address and nowhere else. They never start a service on this computer. One store
folder is one or the other: a local service's, or a Chronicle in the cloud's.

Every request goes over HTTPS, the certificate checked against this computer's own trust store, through the proxy
this computer is set to use when it has one. A redirect is never followed, so the token goes to the address setup
checked and to no other. Plain http is taken only for this computer's own address, for a container run here.

The token is pasted once, at a hidden prompt in the person's own terminal: never on a command line, in a settings
file, a log or a conversation. A Claude Code session cannot type at a hidden prompt, so setup refuses to run where
nothing hides what is typed, and the setup skill hands the person the one line to run themselves.
"""

from __future__ import annotations

import argparse
import getpass
import http.client
import importlib.metadata
import json
import os
import re
import sqlite3
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import warnings
import webbrowser
from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from . import backup, fly, keychain, local, private
from .extras import program
# The requests themselves, on the standard library alone, as a hook sends them too (web.py).
from .web import _OPENER, Unreachable, request
from .web import why as _why

REQUEST_SECONDS = 60.0          # a tool call: what a client waits for its answer
CHECK_SECONDS = 20.0            # setup's and status's checks
DOWNLOAD_SECONDS = 120.0        # the longest wait for the next piece of a copy
LOOPBACK = ("127.0.0.1", "localhost")
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
TOKEN_MOST = 512                # a pasted token longer than this is not a token
RENDER_DEPLOY = "https://render.com/deploy?repo="
HOSTS = ("fly", "render")       # where a Chronicle in the cloud runs, as --host takes it: Fly.io first, as in the menu
COPY_SUFFIX = "-cloud.db"       # a copy of the cloud's store, in the backups folder of this computer's store folder
SIDE_FILES = ("-wal", "-shm", "-journal")     # what SQLite may keep beside a database file it opened


class RemoteError(local.LocalError):
    """What a person is told when the Chronicle in the cloud cannot be set up, reached or used. Never a secret."""


# ---------------------------------------------------------------------- the address and the requests

def web_address(text: str) -> str:
    """The service's own web address, as setup keeps it: https and a name, or plain http on this computer's own
    address, for a container run here. A /mcp at the end, as a connector's address has it, is taken off. A path, a
    query, or a name and password in it are refused, and an address on the internet must be https, so the token
    never travels in the clear."""
    text = (text or "").strip().rstrip("/")
    text = text[:-4].rstrip("/") if text.endswith("/mcp") else text
    such = "such as https://chronicle-abcd.onrender.com, with nothing after it"
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port
    except ValueError:
        raise RemoteError(f"that is not a web address Chronicle can use. Give the service's address, {such}") from None
    host = (parts.hostname or "").lower()
    if (parts.scheme not in ("https", "http") or not _HOST.fullmatch(host) or parts.path or parts.query
            or parts.fragment or parts.username is not None or parts.password is not None):
        raise RemoteError(f"that is not the service's web address. Give its address, {such}")
    if parts.scheme == "http" and host not in LOOPBACK:
        raise RemoteError("an address on the internet has to start with https://, so the token never travels in "
                          "the clear")
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


def ask_health(address: str, token: str | None) -> tuple[int, dict[str, Any]]:
    """GET /health: its status, and what it said when it said it as Chronicle does."""
    status, body, _headers = request(address, token, "GET", "/health", timeout=CHECK_SECONDS)
    try:
        said = json.loads(body.decode("utf-8")) if body else {}
    except (UnicodeDecodeError, ValueError):
        said = {}
    return status, said if isinstance(said, dict) else {}


def check(address: str, token: str) -> dict[str, Any]:
    """That a Chronicle in the cloud answers at *address* and takes *token*: what its /health said. Raises
    RemoteError, with what to do, when it does not."""
    try:
        status, health = ask_health(address, token)
    except Unreachable as exc:
        raise RemoteError(f"nothing answers at {address}: {exc}. A new service at Render takes a few minutes, and "
                          "its page says Live when it is ready.") from None
    if status == 401:
        raise RemoteError(f"the Chronicle at {address} did not take that token. At Render, the token is "
                          "CHRONICLE_TOKENS, on the service's Environment page.")
    if status != 200 or health.get("service") != "chronicle":
        raise RemoteError(f"{address} answered, but not as Chronicle does (status {status}). Check the address: it "
                          "is at the top of the service's page at Render.")
    if health.get("local"):
        raise RemoteError(f"{address} is a Chronicle that serves only the computer it runs on. A Chronicle in the "
                          "cloud is set up at a hosting service, as \"In your own cloud account\" in docs/cloud.md "
                          "says.")
    return health


def chronicles_challenge(address: str, said: str | None) -> bool:
    """Whether a 401's WWW-Authenticate is the one a Chronicle at *address* gives (oauth.challenge_header): Bearer,
    pointing to its own resource metadata at https and its own name. A 401 with no challenge, a Basic one, a bare
    Bearer or one that points elsewhere is not."""
    scheme, _space, rest = (said or "").strip().partition(" ")
    if scheme.lower() != "bearer":
        return False
    found = re.fullmatch(r'\s*resource_metadata="([^"]+)"\s*', rest)
    name = urllib.parse.urlsplit(address).netloc
    return bool(found) and found.group(1) == f"https://{name}/.well-known/oauth-protected-resource"


# ---------------------------------------------------------------------- asking the person

def ask_token(store: Path) -> str:
    """The token, pasted at a hidden prompt. Refused where no one is at a terminal to paste it, or where the terminal
    cannot hide what is typed, since nothing there could hide it."""
    again = local.command_line(store, "cloud", "setup")
    if not local.someone_to_ask():
        raise RemoteError("the token is pasted at a hidden prompt, and nothing here can hide what is typed. Run this "
                          f"in your own terminal, not in a Claude Code session: {again}")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)      # never a visible read in its place
            token = getpass.getpass("Paste the token. It does not show as you paste; press Enter after it: ").strip()
    except getpass.GetPassWarning:
        raise RemoteError("this terminal cannot hide what is typed, so the token was not asked for. Run this in a "
                          f"terminal of your own: {again}") from None
    except (EOFError, KeyboardInterrupt):
        print()
        raise RemoteError("no token was given, so nothing was changed") from None
    if not token:
        raise RemoteError("no token was given, so nothing was changed")
    if len(token) > TOKEN_MOST or any(ch.isspace() for ch in token):
        raise RemoteError("that is not a token: it has spaces in it, or it is far too long. Copy it again with the "
                          "copy button beside CHRONICLE_TOKENS on the service's Environment page")
    return token


def _yes(question: str, default: bool) -> bool:
    """A yes or no from the person, or *default* when no one answers."""
    if not local.someone_to_ask():
        return default
    hint = "Y/n" if default else "y/N"
    while True:
        answer = local._answer(f"{question} [{hint}]: ")
        if answer is None or answer == "":
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Type y or n, or press Enter for the first choice.")


def release_repository() -> str | None:
    """The repository Chronicle is released from, as the installed package names it, or None when it cannot be told:
    the code is run from a checkout, not installed."""
    try:
        urls = importlib.metadata.metadata("parsica-chronicle").get_all("Project-URL") or []
    except importlib.metadata.PackageNotFoundError:
        return None
    for entry in urls:
        label, _comma, url = entry.partition(",")
        if label.strip().lower() == "repository" and url.strip().startswith("https://"):
            return url.strip()
    return None


def _host_steps() -> None:
    """Render's steps, for a person whose Chronicle is not running yet, and its page opened when they want it."""
    print("To make one at Render, as \"Set it up on Render\" in docs/testers-render.md walks through:")
    print("  1. The Deploy to Render button. Render shows one service and its disk; click Deploy Blueprint.")
    print("  2. Wait until the service's page says Live, a few minutes.")
    print("  3. Its address is at the top of that page. Its token is CHRONICLE_TOKENS, under Environment.")
    print("  4. In Render, under Blueprints, set the Blueprint's Auto Sync to No.")
    repository = release_repository()
    if repository and _yes("Open Render's page for it in your browser now?", True):
        webbrowser.open(RENDER_DEPLOY + repository)
    print("Come back here when the service's page says Live.")


def _ask_address(before: str | None, not_made: Callable[[], None] | None = None) -> str:
    """The service's web address, typed by the person; the one kept before when they press Enter. With *not_made*,
    where the person said it runs at Render (--host render), Enter alone says it is not made yet: *not_made* gives
    the steps that make one, once, and the address is asked for again."""
    if not local.someone_to_ask():
        raise RemoteError("give the service's address with --address, or run this in your own terminal: "
                          f"{program()} cloud setup")
    while True:
        hint = f" [{before}]" if before else " (press Enter if it is not made yet)" if not_made else ""
        answer = local._answer(f"The service's web address{hint}: ")
        if answer is None:
            raise RemoteError("no address was given, so nothing was changed")
        if not answer and before:
            return before
        if not answer and not_made:
            not_made()
            not_made = None                                 # said once: Enter after that is no address
            continue
        try:
            return web_address(answer)
        except RemoteError as exc:
            print(str(exc)[0].upper() + str(exc)[1:] + ".")


# ---------------------------------------------------------------------- the commands

def _local_here(store: Path) -> bool:
    """Whether this folder is a local service's, set up and not removed: told by the folder's own settings, the port
    and the backups only local setup chooses, never by whether a token file happens to be there."""
    saved = local.chosen(store)
    return (local.cloud_address(store) is None and not saved.get("removed")
            and (saved.get("port") is not None or saved.get("backups") is not None))


def _place(store: Path) -> str:
    return "this computer's keychain" if local.chosen(store).get("token") == "keychain" else "a file only you can read"


def _token_to_copy(store: Path, where: str) -> str:
    """Where to copy a token made on this computer from (fly.py), for the page that asks for it: nobody has seen it,
    and Fly.io never shows a secret again. Where it is, never what it is."""
    if where == "keychain":
        kept = f"this computer's keychain, the password saved for {keychain.SERVICE} as {local.token_name(store)}"
    else:
        kept = f"{local._token_path(store)}, a file only you can read"
    return (f"The token was made on this computer and is shown nowhere. To paste it, copy it from {kept}, in your "
            "own terminal or editor. docs/cloud.md, under \"Copying the token\", gives every way to copy it.")


def _which_host() -> str:
    """Where a person's new Chronicle should run, asked: Fly.io, or Render. Fly.io is the first choice and takes
    Enter, and taking it makes nothing yet: its road asks for a name and a region, and has no region of its own to
    fall back on (fly.ask_region). An input that ends before an answer is no choice, and stops here: Fly.io's road
    would open the browser to sign in."""
    print("Where should it run?")
    print("  1. Fly.io: made for you from this terminal, by Fly.io's own tool, fly (press Enter for this)")
    print("  2. Render: all in your browser, with the Deploy to Render button")
    while True:
        answer = local._answer("Your choice [1]: ")
        if answer is None:
            raise RemoteError("no choice was made, so nothing was made")
        if answer in ("", "1", "fly", "fly.io"):
            return "fly"
        if answer in ("2", "render"):
            return "render"
        print("Type 1 or 2, or press Enter for the first choice.")


def _on_fly(args: argparse.Namespace, before: dict[str, Any], saved: str | None) -> bool:
    """Whether this setup is the Fly.io road: asked for, or taken up again, the app made before and this folder's
    Chronicle in the cloud that app's or none yet."""
    if args.host == "fly":
        return True
    if args.host == "render" or args.address:
        return False
    made = before.get("fly")
    return isinstance(made, dict) and bool(made.get("app")) and saved in (None, f"https://{made['app']}.fly.dev")


def _fly_road(store: Path, args: argparse.Namespace, before: dict[str, Any], notes: list[str]) -> int:
    fly.confirm_new(store, before, args.token_store)    # the first question of all, where a new one would be made
    where = local._choose_token_store(args.token_store, before.get("token"))
    address, token, health, token_note = fly.setup(store, args, before, where)
    return _connected(store, address, token, health, where, notes, before, local.cloud_address(store), token_note,
                      made_here=True)


def cmd_setup(args: argparse.Namespace) -> int:
    store = local.store_folder(args)
    if store.is_dir() and _local_here(store):
        raise RemoteError("Chronicle runs on this computer, as a local service. One store folder is one or the other. "
                          "To connect this computer to a Chronicle in the cloud instead, first run "
                          + local.command_line(store, "local", "remove") + ": it keeps the store and everything in it.")
    notes = local.prepare_folder(store)
    before = local.chosen(store)
    saved = local.cloud_address(store)
    if _on_fly(args, before, saved):
        return _fly_road(store, args, before, notes)
    address = web_address(args.address) if args.address else None
    token = local.read_token(store) if saved and not args.new_token else None
    if token is not None and address not in (None, saved):
        token = None                                    # another service: its own token
    if token is None and not local.someone_to_ask():
        raise RemoteError("the token is pasted at a hidden prompt, and nothing here can hide what is typed. Run this "
                          "in your own terminal, not in a Claude Code session: "
                          + local.command_line(store, "cloud", "setup"))
    # A token that goes in the keychain: what reaches it is installed and tried first, before an address or the
    # token is asked for, and before a connection kept here is touched.
    if local.token_store_known(args.token_store, before.get("token")) == "keychain":
        local.ready_keychain()
    if token is None:
        if address is None and saved is not None:
            address = saved                             # the one kept before; --address gives another
        if address is None and args.host == "render":
            # The person said it runs at Render, so whether it runs already is not asked: the address is, at once.
            address = _ask_address(None, not_made=_host_steps)
        elif address is None:
            if not _yes("Is your Chronicle already running?", False):
                if _which_host() == "fly":
                    return _fly_road(store, args, before, notes)
                _host_steps()
            address = _ask_address(None)
        try:                                            # a first look, before anyone pastes anything
            status, _body, headers = request(address, None, "GET", "/health", timeout=CHECK_SECONDS)
        except Unreachable as exc:
            raise RemoteError(f"nothing answers at {address}: {exc}. A new service at Render takes a few minutes, "
                              "and its page says Live when it is ready.") from None
        if status != 401 or not chronicles_challenge(address, headers.get("WWW-Authenticate")):
            raise RemoteError(f"{address} answered, but not with Chronicle's own sign-in challenge (status {status}), "
                              "so no token was asked for. Check the address: it is at the top of the service's page "
                              "at Render, and a Chronicle elsewhere names it in CHRONICLE_HOST.")
        token = ask_token(store)
    address = address or saved
    health = check(address, token)
    where = local._choose_token_store(args.token_store, before.get("token"))
    if where == "keychain":
        local.ready_keychain()                          # the answer just given: before a connection here is touched
    return _connected(store, address, token, health, where, notes, before, saved)


def _connected(store: Path, address: str, token: str, health: dict[str, Any], where: str, notes: list[str],
               before: dict[str, Any], saved: str | None, token_note: str | None = None,
               made_here: bool = False) -> int:
    """Keep the address and the token on this computer, and say what is connected and what comes next: the same
    for every hosting service. *token_note*, when the token was made here this time (fly.py), says so in place of the
    usual; *made_here*, a token made here at any time, which nobody has seen, says where to copy it from."""
    if before.get("port") is not None or before.get("backups") is not None:
        local._forget(store, "port", "backups")         # a local service's, removed: this folder is the cloud's now
    if address != saved:
        # Another address: never beside another token, even for a moment. The token that was here goes, the
        # address is kept with no token beside it, and only then the token for that address.
        local.forget_token(store)
        local.save_choices(store, cloud=address)
    kept = local.keep_token(store, where, given=token)
    token_note = token_note or kept
    local._mark_removed(store, False)                   # set up again: what remove switched off is on again

    counts = (health.get("stats") or {}).get("counts") or {}
    print("This computer is connected to your Chronicle in the cloud.")
    local._row("Address", address)
    local._row("Chronicle", f"version {health.get('version', 'unknown')}, answering")
    local._row("Holds", local._holds(counts))
    local._row("Token", token_note)
    local._row("Store folder", f"{store} (only you can read it)")
    for note in notes:
        print(note)
    print("\nNext, connect your tools to it. Claude Code and Codex go through this computer, and never hold the "
          "token:")
    print(f"  Claude Code:  claude mcp add --scope user chronicle -- {local.bridge_command(store)}")
    print(f"  Codex:        {local.command_line(store, 'codex', 'connect')}")
    print("The setup skill of Chronicle's Claude Code plugin does both for you, and keeps the hooks in step.")
    print("\nClaude on the web, the desktop app and the phone, added once at claude.ai:")
    print("  Customize, Connectors, Add, Add custom connector. Name it Chronicle, and give the server's address:")
    print(f"    {address}/mcp")
    print("  Then Connect: your Chronicle's own page asks for the token once. Paste it, then click Allow.")
    print("ChatGPT: Settings, Connectors, Create, with the same address and OAuth. The same page asks for the token.")
    if made_here:
        print(_token_to_copy(store, where))
    print("\nChronicle's docs/cloud.md has every step, and its \"Copies in the cloud\" the copies: "
          f"{local.command_line(store, 'cloud', 'backup')} saves one on this computer.")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    store = local.store_folder(args)
    address = local.cloud_address(store)
    if address is None:
        print("This computer is not connected to a Chronicle in the cloud. To connect it: "
              + local.command_line(store, "cloud", "setup"))
        return 1
    token = local.read_token(store)
    local._row("Address", address)
    local._row("Token", f"kept in {_place(store)}" if token
               else "none on this computer: run " + local.command_line(store, "cloud", "setup"))
    if local.is_removed(store):
        local._row("Removed", "yes: Chronicle's tools and hooks do nothing on this computer until setup is run again")
    try:
        status, health = ask_health(address, token)
    except Unreachable as exc:
        local._row("Answering", f"no: {exc}")
        return 1
    if status == 401:
        local._row("Answering", "yes, and it does not take this computer's token: run "
                   + local.command_line(store, "cloud", "setup", "--new-token"))
        return 1
    if status != 200 or health.get("service") != "chronicle":
        local._row("Answering", f"something answers, and not as Chronicle does (status {status})")
        return 1
    counts = (health.get("stats") or {}).get("counts") or {}
    local._row("Answering", f"yes, Chronicle {health.get('version', 'unknown')}, and it takes this computer's token")
    local._row("Holds", local._holds(counts))
    local._row("Conversation copies", "on" if health.get("conversation_copies", True) else "off")
    copies = health.get("backups") if isinstance(health.get("backups"), dict) else {}
    if copies:
        # Every kind the newest can be is counted: a copy made before a layout change too. A
        # service from before that count was sent names the two it sent.
        kinds = f"{copies.get('daily', 0)} daily and {copies.get('asked', 0)} asked for"
        if "before_layout_change" in copies:
            kinds = (f"{copies.get('daily', 0)} daily, {copies.get('asked', 0)} asked for and "
                     f"{copies['before_layout_change']} made before a layout change")
        local._row("Copies in the cloud", kinds + (f"; the newest {copies['newest']}" if copies.get("newest") else ""))
        disk = copies.get("disk") or {}
        if disk.get("percent_used") is not None:
            local._row("Its disk", f"{disk['percent_used']}% used")
    worker = health.get("worker") or {}
    local._row("Background work", str(worker.get("state", "off")))
    return 0


def _claim_name(folder: Path) -> Path:
    """A name for a new copy, taken now: an empty file is made under it, its owner's alone (private.py), and only
    where no file is. The time it was made, and -2, -3 and on in the same second. Two commands at once never share a
    name, and a copy never takes another's place."""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    for n in range(1, 1000):
        name = folder / (f"chronicle-{stamp}" + (f"-{n}" if n > 1 else "") + COPY_SUFFIX)
        try:
            os.close(private.create(name))
        except FileExistsError:
            continue
        return name
    raise RemoteError(f"{folder} holds too many copies made in this second")


def _quick_check(path: Path) -> str:
    """SQLite's own check of a file, and that it is Chronicle's own store, with the tables every layout of it has
    held: 'ok', or what is wrong. The file is read alone, as one no program writes (SQLite's immutable), so no -wal
    or -shm file is made beside it, whatever its format. Every handle on the file is closed before this returns, so
    it can be renamed on Windows."""
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)) as db:
            said = db.execute("PRAGMA quick_check").fetchone()
        if not said or said[0] != "ok":
            return "it does not pass SQLite's own check"
    except sqlite3.Error as exc:
        return f"it cannot be read as a database ({type(exc).__name__})"
    try:
        if backup.layout_of(path, immutable=True) is None or not backup._holds_store_tables(path, immutable=True):
            return "it is not a Chronicle store"
    except backup.BackupError:
        return "it cannot be read as a Chronicle store"
    return "ok"


def _remove(path: Path | None) -> None:
    """Take a file of this command's away, if it is there; one that cannot be taken away is left, and said nothing
    of: the command is ending anyway."""
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def cmd_backup(args: argparse.Namespace) -> int:
    store = local.store_folder(args)
    address = local.cloud_address(store)
    if address is None:
        raise RemoteError("this computer is not connected to a Chronicle in the cloud. To connect it: "
                          + local.command_line(store, "cloud", "setup") + ". For a local Chronicle's copy: "
                          + local.command_line(store, "backup"))
    token = local.read_token(store)
    if token is None:
        raise RemoteError("there is no token on this computer: run " + local.command_line(store, "cloud", "setup"))
    folder = Path(args.to).expanduser() if args.to else backup.folder(store)
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise RemoteError(f"{folder} cannot be made: {type(exc).__name__}") from None
    ask = urllib.request.Request(address + "/backup", method="GET",
                                 headers={"Authorization": f"Bearer {token}", "User-Agent": "parsica-chronicle",
                                          "Accept": "application/octet-stream"})
    working: Path | None = None
    claimed: Path | None = None
    named: Path | None = None                               # the working file's name, kept for what is beside it
    try:
        try:
            reply = _OPENER.open(ask, timeout=DOWNLOAD_SECONDS)
        except urllib.error.HTTPError as exc:
            with exc:
                said = exc.read(2000).decode("utf-8", "replace").strip()
            if exc.code == 401:
                raise RemoteError(f"the Chronicle at {address} did not take this computer's token: run "
                                  + local.command_line(store, "cloud", "setup", "--new-token")) from None
            raise RemoteError(f"the Chronicle at {address} did not hand a copy out (status {exc.code})"
                              + (f": {said}" if said and exc.code != 404 else "")) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
            raise RemoteError(f"nothing answers at {address}: {_why(exc)}") from None
        with reply:
            expected = (reply.headers.get("Content-Length") or "").strip()
            if not expected.isdigit():
                raise RemoteError("the service did not say how long the copy is, so it was not kept")
            while working is None:                          # the working file, its owner's from its first moment
                candidate = folder / f".cloud-copy-{secrets.token_hex(6)}.part"
                try:
                    fd = private.create(candidate)
                except FileExistsError:
                    continue
                working = named = candidate
            with os.fdopen(fd, "wb") as out:
                while True:
                    chunk = reply.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
        size = working.stat().st_size
        if int(expected) != size:
            raise RemoteError(f"the copy did not come through whole ({size} of {int(expected)} bytes), so it was not "
                              "kept")
        why = _quick_check(working)
        if why != "ok":
            raise RemoteError(f"the copy that came was not kept: {why}")
        claimed = _claim_name(folder)
        os.replace(working, claimed)
        made, working, claimed = claimed, None, None
    except (OSError, http.client.HTTPException) as exc:
        raise RemoteError(f"the copy could not be saved: {type(exc).__name__}") from None
    finally:                                                # however the command ends
        _remove(working)
        _remove(claimed)
        if named is not None:                               # anything SQLite kept beside the working file
            for end in SIDE_FILES:
                _remove(named.with_name(named.name + end))
    print(f"A copy of your Chronicle in the cloud was saved: {made} ({backup._size(size)}).")
    print("It passed SQLite's own check. It is yours to keep: Chronicle never removes a copy you asked for.")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    store = local.store_folder(args)
    address = local.cloud_address(store)
    if address is None:
        print("This computer is not connected to a Chronicle in the cloud, so there is nothing to remove.")
        return 0
    local._mark_removed(store, True)
    print("Chronicle in the cloud is switched off on this computer until setup is run again ("
          + local.command_line(store, "cloud", "setup") + "): Claude Code's and Codex's tools and hooks do nothing "
          "here, even where they are still connected.")
    print(f"The Chronicle at {address}, and everything in it, is untouched: Claude chat and ChatGPT still reach it.")
    print(f"This computer keeps its address and its token, in {_place(store)}, so setting it up again asks nothing.")
    return 0


def add_actions(actions: Any) -> None:
    """chronicle cloud setup, status, backup and remove, on the cloud command's own subparsers (cloud.py)."""
    where = f"the store folder; default CHRONICLE_STORE_PATH, else {local.FOLDER} in your home folder"
    p = actions.add_parser("setup", help="connect this computer to your Chronicle in the cloud",
                           description="Connect this computer to your Chronicle in the cloud: its address, and its "
                                       "token at a hidden prompt, both checked, then kept for Claude Code and Codex. "
                                       "Run it in your own terminal.")
    p.add_argument("--address", help="the service's web address, such as https://chronicle-abcd.onrender.com")
    p.add_argument("--host", choices=HOSTS,
                   help="where it runs: fly, made and deployed from here by Fly.io's own tool, or render, set up in "
                        "your browser; asked when left out")
    p.add_argument("--code", help="for Fly.io: the folder of a copy of Chronicle's code to build it from, such as the "
                                  "plugin's own folder; left out for a new Chronicle, the copy this one was "
                                  "installed from")
    p.add_argument("--token-store", choices=local.TOKEN_STORES,
                   help="where this computer keeps the token; asked when left out, with file offered first")
    p.add_argument("--new-token", action="store_true",
                   help="ask for the token again, after it was changed in the cloud account; at Fly.io, make a new "
                        "one and give it to Fly.io")
    p.add_argument("--store", help=where)
    p.set_defaults(func=cmd_setup)
    p = actions.add_parser("status", help="whether your Chronicle in the cloud answers, and what it holds",
                           description="Whether your Chronicle in the cloud answers, whether it takes this "
                                       "computer's token, and what it holds.")
    p.add_argument("--store", help=where)
    p.set_defaults(func=cmd_status)
    p = actions.add_parser("backup", help="save a checked copy of your Chronicle in the cloud on this computer",
                           description="Save a copy of the whole store of your Chronicle in the cloud on this "
                                       "computer, checked by SQLite before it is kept.")
    p.add_argument("--to", help="the folder to save it in; default the backups folder in the store folder")
    p.add_argument("--store", help=where)
    p.set_defaults(func=cmd_backup)
    p = actions.add_parser("remove", help="switch Chronicle's tools and hooks off on this computer; nothing is "
                                          "deleted",
                           description="Switch Chronicle's tools and hooks off on this computer until setup is run "
                                       "again. The Chronicle in the cloud is untouched, and this computer keeps its "
                                       "address and token.")
    p.add_argument("--store", help=where)
    p.set_defaults(func=cmd_remove)
