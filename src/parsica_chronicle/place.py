"""Where a store folder's hooks send, read on Python's standard library alone, so that a hook can know at once where
its event goes and keep it before anything heavy loads (quick.py): the folder itself, the token's place and the
token, the port of the service on this computer or the address of a Chronicle in the cloud, and whether Chronicle
was removed. local.py hands these names on as its own, and settings.py checks local mode's choices by the rules
here, so the two never read them differently. The same choices hold the answers setup keeps about Claude Code and
Codex (clients.py), which a hook never needs but must be able to read past.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Mapping, TypeVar

DEFAULT_PORT = 24766
ADDRESS = "127.0.0.1"
FOLDER = ".chronicle"                   # in the home folder
TOKEN_FILE = "local-token"              # in the store folder, when the token is kept in a file
TOKEN_NAME = "CHRONICLE_LOCAL_TOKEN"    # the token's name in the keychain, when it is kept there
SETTINGS_FILE = "settings.json"         # in the store folder (settings.py)
LOCAL = "local"                         # the settings' section for what local mode chose
LOCAL_TOKEN_STORES = ("file", "keychain")
LOCAL_BACKUPS = ("rolling", "all", "manual")    # how a local service backs its store up (backup.py)
LOCAL_CLAUDE = ("yes", "no")            # the answer setup keeps about Claude Code (clients.py)
CODEX_EVERY = "every"                   # the answer about Codex for every session; else one project's folder
PROJECT_LONGEST = 4096                  # characters in a project's folder, as setup keeps it
# How long a hook goes on reading settings it cannot read, and how long it waits between two reads. Another command
# replaces the file in milliseconds, and on Windows a reader can find it held for that moment.
SETTINGS_SECONDS = 0.25
SETTINGS_STEP = 0.05
Read = TypeVar("Read")

# The web address of a Chronicle in the cloud (remote.web_address): https and a name, or http on this computer's own
# address, with an optional port and nothing after it.
class NoHome(RuntimeError):
    """No home folder can be found (Path.home raises RuntimeError): HOME unset and no account entry for it, or on
    Windows no USERPROFILE and no HOMEDRIVE with HOMEPATH. What depends on the home folder says this instead."""


# What a command says when no store folder is named and the usual one, in the home folder, cannot be found; and when
# a ~ in the one named cannot be read, for the same reason.
NO_HOME_STORE = ("no home folder can be found, so the store folder cannot be told: name it in full with --store or "
                 "CHRONICLE_STORE_PATH")


CLOUD_ADDRESS = re.compile(r"https://[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::\d{1,5})?|http://(?:127\.0\.0\.1|localhost)"
                           r"(?::\d{1,5})?")
# What the guided command made at Fly.io (fly.py), so that a run that stopped is taken up again: the app's name, its
# region once its volume is made there, and the steps done. Nothing else, and each in a shape a token cannot take.
FLY_APP = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
FLY_REGION = re.compile(r"[a-z]{3}")
FLY_STEPS = ("app", "volume", "token", "deployed")


def _fly_problem(made: Any) -> bool:
    """Whether the record of the app made at Fly.io is out of shape. Its region is kept with its volume (fly.py): a
    region Fly.io refused is not kept, so the next run asks for one again."""
    if not isinstance(made, dict) or not set(made) <= {"app", "region", "done"}:
        return True
    done = made.get("done", [])
    if not isinstance(done, list) or not all(step in FLY_STEPS for step in done):     # a tuple: nothing hashed
        return True
    if not isinstance(made.get("app"), str) or not FLY_APP.fullmatch(made["app"]):
        return True
    if "region" in made or "volume" in done:
        return not isinstance(made.get("region"), str) or not FLY_REGION.fullmatch(made["region"])
    return False


def default_store(env: Mapping[str, str] | None = None) -> Path:
    """The store folder local mode uses when no one names one: CHRONICLE_STORE_PATH when it is set, and
    otherwise .chronicle in the home folder. With no home folder to be found, which folder that is cannot be told:
    NoHome, saying NO_HOME_STORE."""
    env = os.environ if env is None else env
    named = (env.get("CHRONICLE_STORE_PATH") or "").strip()
    if named:
        return Path(named)
    try:
        return Path.home() / FOLDER
    except RuntimeError:
        raise NoHome(NO_HOME_STORE) from None


def token_name(store: Path) -> str:
    """The token's name in the keychain. The usual store folder, in the home folder, keeps the name it always had,
    so nothing set up there moves; every other folder has a name of its own, so two folders never share one. With no
    home folder to be found, which folder is the usual one cannot be told, nor so the name: NoHome."""
    try:
        usual = Path.home() / FOLDER
    except RuntimeError:
        raise NoHome("no home folder can be found, so the token's name in the keychain cannot be told") from None
    try:
        here, usual = Path(store).resolve(), usual.resolve()
    except OSError:
        here = Path(store)
    if here == usual:
        return TOKEN_NAME
    return f"{TOKEN_NAME}_{hashlib.sha256(str(here).encode('utf-8')).hexdigest()[:12].upper()}"


def read_file_token(store: Path) -> str | None:
    """The token kept in the store folder's file, or None when there is none. Raises OSError when the file is there
    and cannot be read."""
    try:
        return (Path(store) / TOKEN_FILE).read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


def a_project_folder(value: Any) -> bool:
    """Whether a value is a project's folder as setup keeps it: a full path, on one line, of a sensible length. Not
    whether the folder is there: a folder moved away must not make the settings unreadable to a hook."""
    return (isinstance(value, str) and 0 < len(value) <= PROJECT_LONGEST
            and not any(ord(letter) < 32 or ord(letter) == 127 for letter in value) and Path(value).is_absolute())


def local_problem(value: Any) -> str | None:
    """What is wrong with local mode's choices as the settings file holds them, in words, or None when nothing is:
    a port, the place its token is kept, as one of two words, how it backs its store up, as one of three, whether
    it was removed, the web address of a Chronicle in the cloud, what was made for it at Fly.io, and the answers
    setup keeps about Claude Code, yes or no, and Codex, every session or one project's folder. Nothing else, so a
    token can never be written there by mistake (settings.py)."""
    if not isinstance(value, dict) or not set(value) <= {"port", "token", "backups", "removed", "cloud", "fly",
                                                          "claude", "codex"}:
        return f"{LOCAL} may hold only port, token, backups, removed, cloud, fly, claude and codex"
    if value.get("fly") is not None and _fly_problem(value["fly"]):
        return (f"{LOCAL} fly must be the app made at Fly.io: its name, its region by its three letters once its "
                f"volume is made, and the steps done, of {', '.join(FLY_STEPS)}")
    if value.get("claude") is not None and value["claude"] not in LOCAL_CLAUDE:
        return f"{LOCAL} claude must be yes or no"
    codex = value.get("codex")
    if codex is not None and codex != CODEX_EVERY and not a_project_folder(codex):
        return f"{LOCAL} codex must be {CODEX_EVERY}, or the full path of one project's folder"
    cloud = value.get("cloud")
    if cloud is not None and (not isinstance(cloud, str) or not CLOUD_ADDRESS.fullmatch(cloud)):
        return (f"{LOCAL} cloud must be the web address of a Chronicle in the cloud, such as "
                "https://chronicle-abcd.onrender.com, with nothing after it")
    if "removed" in value and not isinstance(value["removed"], bool):
        return f"{LOCAL} removed must be true or false"
    if value.get("backups") is not None and value["backups"] not in LOCAL_BACKUPS:
        return f"{LOCAL} backups must be one of {', '.join(LOCAL_BACKUPS)}"
    port = value.get("port")
    if port is not None and (not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535):
        return f"{LOCAL} port must be a number from 1024 to 65535"
    if value.get("token") is not None and value["token"] not in LOCAL_TOKEN_STORES:
        return (f"{LOCAL} token must be one of {', '.join(LOCAL_TOKEN_STORES)}: where the token is kept, never the "
                "token")
    return None


def read_choices(store: Path) -> tuple[dict[str, Any] | None, str | None]:
    """What local mode saved in the store folder's settings (local.chosen), read by the rules above, and None: an
    empty dict when the folder has no settings yet. When the file cannot be read that way, None and why, in words
    that hold no value from it. The rest of the file is the service's, and settings.py reads and checks it whole; a
    hook needs only these."""
    where = Path(store) / SETTINGS_FILE
    try:
        text = where.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, None
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"{where} cannot be read: {type(exc).__name__}"
    try:
        data = json.loads(text)
    except ValueError:
        return None, f"{where} is not valid JSON"
    if not isinstance(data, dict):
        return None, f"{where} is not a JSON object of settings"
    mine = data.get(LOCAL) or {}
    problem = local_problem(mine)
    return (dict(mine), None) if problem is None else (None, problem)


def choices(store: Path) -> dict[str, Any] | None:
    """read_choices without the reason: None when the file cannot be read that way."""
    return read_choices(store)[0]


def settled(read: Callable[[], tuple[Read | None, str | None]]) -> tuple[Read | None, str | None]:
    """What *read* gives, read again while it gives None, every SETTINGS_STEP for SETTINGS_SECONDS at most: the
    first answer that is not None, or else the last None and its reason. A hook reads its settings so, since a file
    another command is replacing at that moment reads a moment later."""
    ends = time.monotonic() + SETTINGS_SECONDS
    while True:
        found, why = read()
        left = ends - time.monotonic()
        if found is not None or left <= 0:
            return found, why
        time.sleep(min(SETTINGS_STEP, left))
