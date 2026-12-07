"""The service in a person's own cloud account: one container at a hosting service, with a disk of its own.

    chronicle cloud run       the service itself, in the foreground: what the container runs

and, on a person's own computer, the side that connects to it (remote.py): chronicle cloud setup, status, backup
and remove.

It is the same service as `chronicle serve`, with what a container at a hosting service needs settled for it:

- It listens on every address of the container, at the port the hosting service names in PORT (8000 when it names
  none). The hosting service's own front door is what the internet reaches, over https; it passes each request on.
- Its public hostname is the one the hosting service gave it, read from that service's own variable, unless
  CHRONICLE_HOST names another. The sign-in page for ChatGPT and Claude needs it (oauth.py).
- It makes a copy of its store a day and thins the older ones out (CHRONICLE_BACKUPS, rolling here unless it is
  set), since no one sits at a container to ask for one.
- It takes the token in a header and never in an address: the /t/{token}/ door is left out, as on a person's own
  computer. Claude and ChatGPT sign in (oauth.py), and every other client sends a header.
- It does not run as root. A hosting service starts a container as root and hands it a disk only root can write.
  So the container starts as root, gives the store folder to the account named in CHRONICLE_RUN_AS, and becomes
  that account before it reads a setting or opens the store. Every other chronicle command run in the container
  does the same (__main__.py), so a copy a person asks for in the hosting service's shell belongs to the service.

The token is the hosting service's to keep: a secret setting of the person's own account there, handed to the
container as CHRONICLE_TOKENS. Nothing here makes one, prints one or writes one down.

The hosting services this knows, each by the variables it sets by itself:

    Render    RENDER is "true"; the hostname is RENDER_EXTERNAL_HOSTNAME
    Fly.io    FLY_APP_NAME names the app; the hostname is that name at fly.dev

Anywhere else, such as a Docker host of a person's own, CHRONICLE_HOST is theirs to set.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import signal
from pathlib import Path
from typing import Any, Callable, Mapping

from . import remote
from .config import BACKUPS_VAR, ConfigError, load

log = logging.getLogger("parsica_chronicle.cloud")

ADDRESS = "0.0.0.0"                     # every address of the container: its own network is the hosting service's
DEFAULT_PORT = 8000
DEFAULT_BACKUPS = "rolling"             # what a container makes of its store by itself unless it is told otherwise
RUN_AS_VAR = "CHRONICLE_RUN_AS"
_ACCOUNT = re.compile(r"[a-z_][a-z0-9_-]{0,31}")


class CloudError(Exception):
    """The container cannot start as it is set up. The message says why and never holds a secret."""


# ---------------------------------------------------------------------- what the hosting service settled

def hosting_service(env: Mapping[str, str]) -> str | None:
    """Which hosting service this container runs at, told by the variables that service sets by itself. None
    anywhere else."""
    if (env.get("RENDER") or "").strip().lower() == "true":
        return "render"
    if (env.get("FLY_APP_NAME") or "").strip():
        return "fly"
    return None


def hostname(env: Mapping[str, str]) -> str | None:
    """The public hostname the hosting service gave this container, or None when it gave none."""
    if hosting_service(env) == "render":
        return (env.get("RENDER_EXTERNAL_HOSTNAME") or "").strip().lower() or None
    if hosting_service(env) == "fly":
        return (env.get("FLY_APP_NAME") or "").strip().lower() + ".fly.dev"
    return None


def port(env: Mapping[str, str]) -> int:
    """The port to listen on: the one the hosting service names in PORT, else DEFAULT_PORT."""
    raw = (env.get("PORT") or "").strip()
    if not raw:
        return DEFAULT_PORT
    try:
        value = int(raw)
    except ValueError:
        raise CloudError(f"PORT must be a port number, got {raw!r}") from None
    if not 1 <= value <= 65535:
        raise CloudError(f"PORT must be a port number from 1 to 65535, got {value}")
    return value


def settled(env: Mapping[str, str]) -> dict[str, str]:
    """The environment the service is started with: the container's own, with the hostname the hosting service
    gave it and the daily copies added where nothing set them. What a person set always stands."""
    out = dict(env)
    given = hostname(env)
    if given and not (env.get("CHRONICLE_HOST") or "").strip():
        out["CHRONICLE_HOST"] = given
    if not (env.get(BACKUPS_VAR) or "").strip():
        out[BACKUPS_VAR] = DEFAULT_BACKUPS
    return out


# ---------------------------------------------------------------------- not as root

def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _account(name: str) -> tuple[int, int, str]:
    """An account on this machine: its user number, its group number and its home folder."""
    import pwd

    found = pwd.getpwnam(name)
    return found.pw_uid, found.pw_gid, found.pw_dir


def _give(folder: Path, uid: int, gid: int) -> None:
    """Make *folder* and everything in it the account's, when the folder is not the account's yet. A disk a
    hosting service hands a container is root's the first time; after that this finds nothing to do."""
    folder.mkdir(parents=True, exist_ok=True)
    if folder.stat().st_uid == uid:
        return
    os.chown(folder, uid, gid)
    for root, folders, files in os.walk(folder):
        for item in folders + files:
            os.chown(os.path.join(root, item), uid, gid, follow_symlinks=False)


def _become(uid: int, gid: int, home: str) -> None:
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    os.environ["HOME"] = home


# What run_as uses to look at the machine and change who the process is. Tests put stand-ins here, so that none
# needs to be root or changes who it runs as.
IS_ROOT: Callable[[], bool] = _is_root
ACCOUNT: Callable[[str], tuple[int, int, str]] = _account
GIVE: Callable[[Path, int, int], None] = _give
BECOME: Callable[[int, int, str], None] = _become


def run_as(env: Mapping[str, str]) -> str | None:
    """Stop being root, where a container asks for that: when CHRONICLE_RUN_AS names an account and the process
    is root, the store folder is given to that account and the process becomes it. Returns the account's name
    when it did, None when there was nothing to do: no account was named, or the process is not root.

    Called at the start of every chronicle command (__main__.py), before a setting is read or the store is
    touched, so that nothing in the store folder is ever root's."""
    name = (env.get(RUN_AS_VAR) or "").strip()
    if not name or not IS_ROOT():
        return None
    if not _ACCOUNT.fullmatch(name):
        raise CloudError(f"{RUN_AS_VAR} must be an account's name, got {name!r}")
    try:
        uid, gid, home = ACCOUNT(name)
    except KeyError:
        raise CloudError(f"{RUN_AS_VAR} names {name!r}, and this machine has no such account") from None
    if uid == 0:
        raise CloudError(f"{RUN_AS_VAR} names {name!r}, which is root: name an account that is not")
    store = (env.get("CHRONICLE_STORE_PATH") or "").strip()
    try:
        if store and Path(store).is_absolute():
            GIVE(Path(store), uid, gid)
        BECOME(uid, gid, home)
    except OSError as exc:
        raise CloudError(f"this process could not become {name!r}: {type(exc).__name__}") from None
    return name


# ---------------------------------------------------------------------- the service

# How a hosting service asks the container to stop: Fly.io with SIGINT, Render and Docker with SIGTERM.
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)


def _serve(app: Any, listen_port: int) -> None:
    """Serve until the hosting service asks the container to stop, then end: with nothing raised once the server has
    shut down in order, so that the command ends with 0 and no traceback. Tests put a stand-in here.

    uvicorn takes SIGINT and SIGTERM itself, shuts down, then puts back the handlers it found and raises the same
    signal again. Under Python's own handlers that is a KeyboardInterrupt and its traceback, for SIGINT, or an end by
    the signal, for SIGTERM, as a real run on Fly.io showed. The handlers it finds are these: the signal
    raised again ends nothing more, and one that comes before uvicorn has taken the signals stops the server as it
    starts. A stop that was not in order says so, and the command ends with an error: a second SIGINT, which uvicorn
    takes as "stop at once" and which skips the app's own shutdown, or that shutdown failing."""
    import uvicorn

    # proxy_headers off: what the hosting service's front door writes into a request's forwarding headers is not
    # taken for the caller's address. The service's own access log is the one that masks a token in a path.
    server = uvicorn.Server(uvicorn.Config(app, host=ADDRESS, port=listen_port, log_level="info", access_log=False,
                                           proxy_headers=False, log_config=None))
    asked: list[int] = []

    def stop(number: int, _frame: Any) -> None:
        asked.append(number)
        server.should_exit = True

    before = {number: signal.signal(number, stop) for number in STOP_SIGNALS}
    try:
        server.run()
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
    if server.force_exit:
        raise CloudError("it was stopped at once, by a second stop signal, before it had shut down in order")
    if getattr(getattr(server, "lifespan", None), "should_exit", False):     # set by uvicorn when it failed
        raise CloudError("its own shutdown failed, so it did not stop in order: the lines above say why")
    if asked:
        log.info("stopped cleanly, as the hosting service asked (%s)", signal.Signals(asked[0]).name)


SERVE: Callable[[Any, int], None] = _serve


def run(env: Mapping[str, str] | None = None) -> int:
    """The service, in the foreground, as a container runs it."""
    from .app import create_app
    from .backup import BackupError

    env = os.environ if env is None else env
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    listen_port = port(env)
    config = load(settled(env))
    where = hosting_service(env) or "a host this does not know by name"
    log.info("starting in a container at %s: port %d, public hostname %s, backups %s", where, listen_port,
             config.host or "not set (CHRONICLE_HOST), so the sign-in page for ChatGPT and Claude is shut",
             config.backups)
    try:
        app = create_app(config, token_in_address=False)
    except BackupError as exc:
        raise CloudError(str(exc)) from None
    SERVE(app, listen_port)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    try:
        return run()
    except ConfigError as exc:
        raise CloudError(str(exc)) from None


def add_parsers(sub: Any) -> None:
    """The cloud commands, on the command line's subparsers: chronicle cloud ACTION."""
    cloud = sub.add_parser("cloud", help="Chronicle in your own cloud account: connect this computer to it, or run it",
                           description="Chronicle in a container at a hosting service, in your own account there: "
                                       "connect this computer to it (setup, status, backup, remove), or run it (run).")
    actions = cloud.add_subparsers(dest="action", required=True)
    p = actions.add_parser("run", help="the service itself, in the foreground (what the container runs)",
                           description="The service itself, in the foreground: what the container runs. It reads "
                                       "PORT and the hosting service's own variables, and CHRONICLE_* as any "
                                       "service does.")
    p.set_defaults(func=cmd_run)
    remote.add_actions(actions)
