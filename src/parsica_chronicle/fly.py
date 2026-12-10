"""The guided command's road to Fly.io (chronicle cloud setup --host fly, remote.py): one machine and its volume in the
person's own Fly.io account, made and deployed by Fly.io's own tool, fly, run on their computer for them.

    1. fly is on this computer and signed in to the person's account (fly auth login, in their browser).
    2. The app: a name the person chooses, which is also its address, https://NAME.fly.dev (fly apps create).
    3. Its volume, in the region the person chooses, which is where the store lives (fly volumes create). The region
       is kept with the volume: when Fly.io does not make the volume, the region is not kept, and the next run asks
       for one again, so that a region Fly.io has none of is never tried for good.
    4. The token: made here, at random, and handed to Fly.io as the app's secret CHRONICLE_TOKENS on fly's input,
       never on a command line and never shown (fly secrets import). It is kept on this computer at once, in the
       keychain or a file only the person can read, so that nothing made so far is lost if a later step stops. A
       new token reaches the service only with a deploy, so until one is done, the next run deploys.
    5. The deploy, from the person's copy of Chronicle's code, built by Fly.io (fly deploy): with a copy of the
       repository's fly.toml kept in the store folder, the app's name and region filled in, and the copy's
       Dockerfile named by its full path on fly's command line (--dockerfile), since fly.toml's own setting takes a
       relative path or a web address alone.
    6. A look at the address until the Chronicle there answers and takes the token.

Run again once it is deployed, it connects this computer again, and deploys the copy of the code it is given to
the same app when the person says so: that is how it is updated. Each step done is written down in the store
folder's settings, so nothing is made twice and a step that stopped is taken up again.

Every step runs with the person's own sign-in, on their own computer. The token never leaves it but for their own
Fly.io account, which keeps it and never shows it again. Neither the sign-in nor the token reaches anyone else.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from typing import Any, Callable

from . import codex, extras, local, private
from .place import FLY_APP as _NAME, FLY_REGION as _REGION    # what the settings file takes, and nothing else

CONFIG = "fly.toml"                 # the deploy settings: the repository's, and the person's copy in the store folder
# A few of Fly.io's regions, to choose from without looking them up. fly platform regions lists every one.
REGIONS = (("iad", "Ashburn, Virginia, US"), ("ord", "Chicago, US"), ("sjc", "San Jose, California, US"),
           ("lhr", "London"), ("ams", "Amsterdam"), ("fra", "Frankfurt"), ("nrt", "Tokyo"), ("syd", "Sydney"))
ANSWER_WAITS = (2, 4, 8, 15, 30)    # seconds between looks at a new machine's address: about a minute in all
INSTALL = {"darwin": "brew install flyctl", "win32": 'powershell -Command "iwr https://fly.io/install.ps1 -useb | iex"'}
INSTALL_ELSEWHERE = "curl -L https://fly.io/install.sh | sh"
# Said before anything is made. fly cannot tell whether an account has a card on it (Fly.io's documentation names no
# command for it, December 2026), and without one Fly.io's trial stops every machine 5 minutes after it starts, as
# Fly.io's support says and a real run showed: Chronicle's machine is meant to be always on.
TRIAL = ("Without a card on it, a Fly.io account is on Fly.io's trial: every machine is stopped 5 minutes after it "
         "starts, and the trial ends after 7 days at most. Chronicle's machine is meant to be always on, so it needs "
         "a card there; with one, Fly.io's Free plan gives $5 of use a month.\n"
         "fly cannot tell whether this account has a card: Billing, in Fly.io's dashboard, shows it.")


# Said before --new-token hands a service that had a token its new one: the keys of its connectors end with it.
NEW_TOKEN_ENDS_KEYS = ("This changes the token. Every key that ChatGPT or Claude holds ends when the service takes it, "
                       "and each asks to connect again, with the new token.")
NEW_ONE = ("This is about to make a new Chronicle at Fly.io: a paid machine, with a volume for its store, on your "
           "Fly.io account.")


class FlyError(local.LocalError):
    """What a person is told when the Chronicle at Fly.io cannot be made or deployed. Never a secret."""


def fly_folders() -> list[Path]:
    """The folders Fly.io's own installers put fly in, in the order they are looked in: the bin folder of
    $FLYCTL_INSTALL when it is set, as both installers take it, then their own choice, .fly/bin in the home folder,
    on Windows as elsewhere. A terminal open since the install does not have it on its PATH: on Windows the installer
    adds it to the PATH of new windows only, and elsewhere to the shell's settings, which new terminals read."""
    named = os.environ.get("FLYCTL_INSTALL", "").strip()
    folders = [Path(named).expanduser() / "bin"] if named else []
    home = Path.home() / ".fly" / "bin"
    return folders if home in folders else folders + [home]


def _find() -> str | None:
    """Fly.io's tool on this computer: fly, or flyctl, its other name, on the PATH, or else in a folder Fly.io's own
    installers put it in, so that setup finds it in the window it was installed from. On Windows,
    flyctl.exe is always there, and fly.exe only when the installer could make it."""
    found = shutil.which("fly") or shutil.which("flyctl")
    for folder in fly_folders():
        found = found or shutil.which("fly", path=str(folder)) or shutil.which("flyctl", path=str(folder))
    return found


def _run(argv: list[str], given: str | None = None) -> int:
    """Run fly: what it prints is shown in this terminal as it prints it, and what it asks is answered there. *given*
    goes to it on its input, the one way a secret is handed to it, never on its command line. Its status. What this
    command printed is flushed first, so it shows before what fly prints, where the output is a pipe as in a
    terminal."""
    try:
        sys.stdout.flush()
    except (AttributeError, OSError, ValueError):         # no output to flush, or none open
        pass
    try:
        return subprocess.run(argv, input=None if given is None else given.encode("utf-8"), check=False).returncode
    except OSError:
        return 127


# Tests put stand-ins here: no test runs fly, waits, or reaches Fly.io.
FIND: Callable[[], str | None] = _find
RUN: Callable[..., int] = _run
SLEEP: Callable[[float], None] = time.sleep


def install_line() -> str:
    """How Fly.io's own documentation installs fly on this computer: with Homebrew on a Mac that has Homebrew, with
    PowerShell on Windows, and with Fly.io's install script anywhere else, a Mac without Homebrew among them. The
    setup skill's tool gives the same line (skills/setup/chronicle_setup.py), so that a coding agent can install fly
    before the person runs the guided command."""
    if sys.platform == "darwin" and not shutil.which("brew"):
        return INSTALL_ELSEWHERE
    return INSTALL.get(sys.platform, INSTALL_ELSEWHERE)


# ---------------------------------------------------------------------- the code and its settings

def code_folder(given: str | None, deployed: bool = False) -> Path:
    """The copy of Chronicle's code to deploy: a folder that holds the Dockerfile and fly.toml. The one --code
    names. With none named, the copy this Chronicle was installed from, where the install recorded it and it is
    still there (extras.code_folder), and the folder is said, since it is what goes to Fly.io.

    Not for a Chronicle that is *deployed* already: a deploy there puts the copy in the place of the code that
    runs, which is a person's own act, so the copy is named and never chosen for them."""
    if not given and deployed:
        raise FlyError("Fly.io builds Chronicle from a copy of its code, and no folder was named with --code. This "
                       "Chronicle is already deployed, and a deploy puts the copy it is given in the place of the "
                       "code that runs there, so the copy is not chosen for you: name its folder with --code")
    if not given:
        installed_from, _editable = extras.code_folder()
        if installed_from is None:
            raise FlyError("Fly.io builds Chronicle from a copy of its code, and no folder was named with --code. "
                           "With none named, the copy this Chronicle was installed from is used, and none is "
                           "recorded for it, or the copy has gone. Name a copy's folder with --code. The setup "
                           "skill names it for you: it is the plugin's own folder")
        print(f"No --code was given, so Fly.io builds from the copy this Chronicle was installed from: "
              f"{installed_from}. To build from another copy, name its folder with --code.")
        given = str(installed_from)
    folder = Path(given).expanduser().resolve()
    missing = [name for name in ("Dockerfile", CONFIG) if not (folder / name).is_file()]
    if missing:
        raise FlyError(f"{folder} is not a copy of Chronicle's code: it has no {' and no '.join(missing)}")
    return folder


def settings_of(code: Path) -> dict[str, Any]:
    """The repository's fly.toml, read: what the volume is called, how large it starts, how long its snapshots
    are kept. One file says these, for fly and for this command alike."""
    try:
        found = tomllib.loads((code / CONFIG).read_text(encoding="utf-8"))
        mounts = found["mounts"]
        size = re.fullmatch(r"(\d+)\s*gb", str(mounts["initial_size"]).strip().lower())
        return {"volume": str(mounts["source"]), "size": int(size.group(1)) if size else int(mounts["initial_size"]),
                "retention": int(mounts["snapshot_retention"])}
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError, ValueError):
        raise FlyError(f"{code / CONFIG} is not Chronicle's fly.toml as this version knows it") from None


def person_config(code: Path, app: str, region: str) -> str:
    """The person's own fly.toml: the repository's, with the app's name and region filled in, and no Dockerfile
    named. fly.toml's dockerfile is a path relative to where fly looks, or a web address, and this file is kept in
    the store folder, away from the code: the deploy names the copy's Dockerfile by its full path instead, with
    --dockerfile, as Fly.io's documentation gives it (deploy_command)."""
    text = (code / CONFIG).read_text(encoding="utf-8")
    line = re.compile(r'(?m)^(\s*)dockerfile\s*=\s*"Dockerfile"[ \t]*$')       # the line break after it kept
    if len(line.findall(text)) != 1:
        raise FlyError(f"{code / CONFIG} is not Chronicle's fly.toml as this version knows it")
    text = line.sub(lambda found: found.group(1) + "# the Dockerfile: named to fly deploy with --dockerfile", text)
    made = (f"# This app's own fly.toml, made by chronicle cloud setup from {code / CONFIG}: its name and region\n"
            f"# filled in. Deploying again by hand: fly deploy with a copy of Chronicle's code, --config with this\n"
            f"# file, and --dockerfile with that copy's Dockerfile.\n"
            f"app = {codex._toml_string(app)}\nprimary_region = {codex._toml_string(region)}\n\n")
    out = made + text
    check = tomllib.loads(out)
    if (check.get("app"), check.get("primary_region"), "dockerfile" in check.get("build", {})) != (app, region, False):
        raise FlyError("the app's own fly.toml could not be made in a way that reads back, so nothing was deployed")
    return out


def deploy_command(fly: str, code: Path, config: Path, app: str) -> list[str]:
    """fly deploy, as the guided command runs it: the copy of the code to build, the app's own fly.toml, and the
    copy's Dockerfile by its full path. One machine (--ha=false: the store is one file on one volume)."""
    return [fly, "deploy", str(code), "--config", str(config), "--dockerfile", str(code / "Dockerfile"), "--app", app,
            "--ha=false", "--yes"]


# ---------------------------------------------------------------------- asking the person

def confirm_new(store: Path, before: dict[str, Any], token_store: str | None = None) -> None:
    """The first question of all on a run that would make a new Chronicle at Fly.io: before the place for the token
    is asked, before anything is made, looked for or signed in to, and before the name and the region. A second
    Chronicle is the person's money, and the line for Fly.io never asks whether one already runs. So this says what
    is about to be made and how to connect to one that already runs instead, and asks. Enter is no, and stops here.

    Not asked on a run taken up again, whose app this folder already made. Where no one can be asked, nothing is
    asked and nothing is made: setup itself stops there and says to run it in a terminal. The line it gives for one
    that already runs keeps the place for the token the person's own line named."""
    from . import remote                                     # remote.py imports this module

    made = before.get("fly")
    if (isinstance(made, dict) and made.get("app")) or not local.someone_to_ask():
        return
    instead = local.command_line(store, "cloud", "setup", "--address", "https://NAME.fly.dev",
                                 *(["--token-store", token_store] if token_store else []))
    print(NEW_ONE)
    print("If your Chronicle already runs at Fly.io, made from another computer, do not make another. Connect this "
          "computer to it instead, with its own name in place of NAME:")
    print(f"  {instead}")
    if not remote._yes("Make a new one?", False):
        raise FlyError(f"no new Chronicle was made. To connect this computer to one that already runs: {instead}")


def ask_name() -> str:
    """The app's name, which is also its address: one the person types, or the one offered."""
    offered = "chronicle-" + secrets.token_hex(3)
    while True:
        answer = local._answer(f"A name for it, which is also its address, https://NAME.fly.dev [{offered}]: ")
        if answer is None:
            raise FlyError("no name was given, so nothing was made")
        name = answer or offered
        if _NAME.fullmatch(name):
            return name
        print("A name is 3 to 63 lowercase letters, digits and dashes, starting and ending with a letter or a digit.")


def ask_region() -> str:
    """The region the machine and its volume live in, which is where the store lives: the person's to choose, and
    never chosen for them."""
    print("Which region should it run in? Your store lives there. Some of Fly.io's:")
    for code, place in REGIONS:
        print(f"  {code}  {place}")
    print("  fly platform regions lists every one.")
    while True:
        answer = local._answer("Its region, by its three letters: ")
        if answer is None:
            raise FlyError("no region was given, so nothing was made")
        if _REGION.fullmatch(answer):
            return answer
        print("A region is three letters, such as iad or fra.")


# ---------------------------------------------------------------------- the steps

def _done(store: Path, made: dict[str, Any], step: str) -> None:
    """Write down that *step* is done, so that a run after a stop takes up from the next one."""
    made["done"] = sorted({*made.get("done", []), step})
    local.save_choices(store, fly=made)


def _answers(app: str, address: str, token: str, waits: tuple[float, ...] = ANSWER_WAITS) -> dict[str, Any]:
    """Look at the address, again after each of *waits*, until the Chronicle there answers and takes the token: its
    /health."""
    from . import remote                                     # remote.py imports this module

    said = "it did not answer"
    for wait in (*waits, None):
        try:
            status, health = remote.ask_health(address, token)
            if status == 200 and health.get("service") == "chronicle":
                return health
            said = f"it answered with status {status}"
            if status == 401:
                break                                        # it answers, and not to this token: waiting will not help
        except remote.Unreachable as exc:
            said = f"it did not answer: {exc}"
        if wait is not None:
            SLEEP(wait)
    raise FlyError(f"{address} is not answering as Chronicle yet: {said}. fly status --app {app} and fly logs --app "
                   f"{app} say why. Run this again once it answers: nothing made is made twice")


def _signed_in(fly: str) -> bool:
    """Whether this computer is signed in to Fly.io. fly auth whoami prints the account's email alone, on a line of
    its own, so the line before it says what it is."""
    print("Checking which Fly.io account this computer is signed in to:")
    return RUN([fly, "auth", "whoami"]) == 0


def setup(store: Path, args: Any, before: dict[str, Any], where: str) -> tuple[str, str, dict[str, Any], str | None]:
    """Make, or update, the Chronicle at Fly.io, and keep its token here. Returns its address, the token, what its
    /health said, and, when the token was made here this time, what was done with it, in words (never the token)."""
    from . import remote                                     # remote.py imports this module

    made = dict(before.get("fly")) if isinstance(before.get("fly"), dict) else {}
    new_token = bool(getattr(args, "new_token", False))
    deployed = "deployed" in made.get("done", [])
    if deployed and not new_token:
        address = f"https://{made['app']}.fly.dev"
        token = local.read_token(store) if local.cloud_address(store) == address else None
        update = (token is not None and getattr(args, "code", None) and local.someone_to_ask()
                  and remote._yes(f"Deploy this copy of Chronicle's code to {address} now? That is how it is updated.",
                                  False))                    # Enter deploys nothing: an update is the person's act
        if token is not None and not update:
            return address, token, _answers(str(made["app"]), address, token, ANSWER_WAITS[:1]), None
    code = code_folder(getattr(args, "code", None), deployed)
    again = local.command_line(store, "cloud", "setup", "--host", "fly", "--code", str(code))
    if not local.someone_to_ask():
        raise FlyError("Fly.io's tool signs in in your browser and asks its own questions as it goes, and nothing here "
                       f"can answer them. Run this in your own terminal, not in a Claude Code session: {again}")
    if where == "keychain":
        local.ready_keychain()               # before anything is made: Fly.io never holds a token not kept here
    if before.get("token") not in local.TOKEN_STORES:
        # The place is kept as soon as it is given and can be used, so a run that stops before the
        # token is made does not ask for it again. Only where none is kept yet: a place kept with its token stands
        # until the new token is kept (local.keep_token), which moves it and takes the old one away.
        local.save_choices(store, token=where)
    fly = FIND()
    if fly is None:
        raise FlyError(f"Fly.io's own tool, fly, is not on this computer: not on the PATH, nor in "
                       f"{' or '.join(str(folder) for folder in fly_folders())}, where Fly.io's installer puts it. "
                       f"Install it with:\n  {install_line()}\n"
                       f"then run this again: {again}")
    wanted = settings_of(code)
    if not _signed_in(fly):
        print("Sign in to your Fly.io account: fly opens your browser for it.")
        if RUN([fly, "auth", "login"]) != 0 or not _signed_in(fly):
            raise FlyError(f"this computer is not signed in to Fly.io, so nothing was made. Run this again: {again}")
    print(TRIAL)

    region = None
    if not made.get("app"):
        app, region = ask_name(), ask_region()
        print(f"Making the app {app}.")
        if RUN([fly, "apps", "create", app]) != 0:
            raise FlyError(f"Fly.io did not make the app {app}: what fly said is above. Nothing else was made. Run "
                           f"this again, with another name if that one is taken: {again}")
        made = {"app": app}
        _done(store, made, "app")
    app = str(made["app"])
    address = f"https://{app}.fly.dev"

    if "volume" not in made.get("done", []):
        if region is None and not made.get("region"):
            print(f"The app {app} is made, and its volume is not yet, so its region is asked for again.")
        region = region or made.get("region") or ask_region()
        print(f"Making its volume, {wanted['volume']}, {wanted['size']} GB in {region}: the store lives on it.")
        if RUN([fly, "volumes", "create", wanted["volume"], "--app", app, "--region", region, "--size",
                str(wanted["size"]), "--snapshot-retention", str(wanted["retention"]), "--yes"]) != 0:
            if made.pop("region", None) is not None:
                local.save_choices(store, fly=made)          # one kept before its volume was made: not kept now
            raise FlyError(f"Fly.io did not make the volume in {region}: what fly said is above. The app {app} is "
                           "made, and the region is not kept, so the next run asks for one again (fly platform "
                           f"regions lists every one). Run this again: {again}")
        made["region"] = region                              # kept with its volume, and never asked for again
        _done(store, made, "volume")
    region = str(made["region"])

    token = local.read_token(store) if local.cloud_address(store) == address else None
    token_note = None
    if token is None or new_token:
        if "token" in made.get("done", []) and not new_token:
            raise FlyError("this computer no longer has the token it gave Fly.io, and Fly.io never shows one again. To "
                           "make a new one, run this with --new-token; any other computer connected to it then sets "
                           f"up again: {again} --new-token")
        if "token" in made.get("done", []):                  # it had one: said before the new one is handed over
            print(NEW_TOKEN_ENDS_KEYS)
        token = secrets.token_urlsafe(36)
        print("Giving it its token: made here at random, handed to Fly.io as a secret, and never shown.")
        if RUN([fly, "secrets", "import", "--app", app, "--stage"], given=f"CHRONICLE_TOKENS={token}\n") != 0:
            raise FlyError(f"Fly.io did not take the token: what fly said is above. Nothing was kept here. Run this "
                           f"again: {again}")
        if local.cloud_address(store) != address:
            local.forget_token(store)                         # another Chronicle's: never beside this one's
            local.save_choices(store, cloud=address)
        local.keep_token(store, where, given=token)
        token_note = ("made on this computer, given to Fly.io as the app's secret, and kept in "
                      + ("this computer's keychain" if where == "keychain" else "a file only you can read"))
        # Staged: the service takes the new token with the next deploy, and holds the one before until then. So the
        # app counts as not deployed, and a run after a deploy that stops deploys, unasked.
        made["done"] = [step for step in made.get("done", []) if step != "deployed"]
        _done(store, made, "token")

    print("Deploying this copy of Chronicle's code. Fly.io builds it; the first time takes a few minutes.")
    try:
        private.replace(store / CONFIG, person_config(code, app, region).encode("utf-8"))
    except OSError as exc:
        raise FlyError(f"{store / CONFIG} cannot be written: {type(exc).__name__}") from None
    if RUN(deploy_command(fly, code, store / CONFIG, app)) != 0:
        raise FlyError(f"Fly.io did not deploy it: what fly said is above. Everything made so far is kept; run this "
                       f"again to try once more: {again}")
    _done(store, made, "deployed")
    print(f"Looking at {address} until it answers.")
    return address, token, _answers(app, address, token), token_note
