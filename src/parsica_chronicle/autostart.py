"""Starting the local service when a person logs in: one entry, in the place each system keeps such things.

    macOS     a launch agent: ~/Library/LaunchAgents/parsica.chronicle.plist, loaded with launchctl
    Linux     a systemd user service: ~/.config/systemd/user/parsica-chronicle.service, enabled with systemctl
    Windows   a value under the current user's Run key in the registry

Each belongs to the one user and needs no administrator rights. The entry holds the command that runs the service
(local.py) and nothing secret: no token is ever written into it.

On macOS and Linux the system also keeps the service up: it starts it again when it dies, and leaves it alone
when it stops because it was asked to (the service then exits with status 0). Windows only starts it at login.

Every command this module runs goes through RUN, and the registry through REGISTRY. Tests put stand-ins there, so
no test touches a real login entry.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

LABEL = "parsica.chronicle"                     # the launch agent's name
UNIT = "parsica-chronicle.service"              # the systemd user service's name
RUN_VALUE = "ParsicaChronicle"                  # the value's name under the Run key
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RETRY_SECONDS = 30                              # how long the system waits before it starts a dead service again
LOAD_TRIES = 5                                  # how often launchctl is asked to load the agent before giving up
LOAD_WAIT = 1.0                                 # seconds between those tries
UNLOAD_SECONDS = 15.0                           # how long remove waits for the system to let the agent go
UNLOAD_WAIT = 0.25                              # seconds between its looks


class AutostartError(Exception):
    """The login entry could not be written, switched on or taken away. The message says why."""


def _run(argv: Sequence[str]) -> tuple[int, str]:
    """Run one system command. Returns its exit status and what it said, or 127 when it is not on this computer."""
    try:
        done = subprocess.run(list(argv), capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, type(exc).__name__
    return done.returncode, " ".join((done.stdout + " " + done.stderr).split())[:300]


RUN: Callable[[Sequence[str]], tuple[int, str]] = _run


class _WindowsRegistry:
    """The current user's Run key. Only ever imported and used on Windows."""

    def _key(self, write: bool) -> Any:
        import winreg

        if write:       # an account that has never had a startup entry has no Run key yet: it is made here
            return winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                      winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE)
        return winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE)

    def get(self, name: str) -> str | None:
        import winreg

        try:
            with self._key(False) as key:
                return str(winreg.QueryValueEx(key, name)[0])
        except OSError:
            return None

    def set(self, name: str, value: str) -> None:
        import winreg

        with self._key(True) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    def delete(self, name: str) -> None:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)


REGISTRY: Any = None            # the registry stand-in of a test, or None for the real one


def _registry() -> Any:
    return REGISTRY if REGISTRY is not None else _WindowsRegistry()


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


class LaunchAgent:
    """macOS: a launch agent in the user's own Library, loaded into their login session."""

    kind = "a launch agent"
    keeps_it_up = True

    def __init__(self, home: Path, uid: int):
        self.path = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        self.domain = f"gui/{uid}"

    def unavailable(self) -> str | None:
        return None if shutil.which("launchctl") else "launchctl is not on this computer"

    def installed(self) -> bool:
        return self.path.exists()

    def install(self, command: Sequence[str]) -> None:
        entry = {
            "Label": LABEL,
            "ProgramArguments": list(command),
            "RunAtLoad": True,
            # Started again when it dies; left alone when it stops because it was asked to (exit status 0).
            "KeepAlive": {"SuccessfulExit": False},
            "ThrottleInterval": RETRY_SECONDS,
            "ProcessType": "Background",
        }
        try:
            _write(self.path, plistlib.dumps(entry))
        except OSError as exc:
            raise AutostartError(f"{self.path} could not be written: {type(exc).__name__}") from None
        RUN(["launchctl", "bootout", f"{self.domain}/{LABEL}"])      # an older copy, when one is loaded
        # launchctl may still be unloading that older copy, and refuses to load over it for a moment.
        for attempt in range(LOAD_TRIES):
            status, said = RUN(["launchctl", "bootstrap", self.domain, str(self.path)])
            if status == 0:
                return
            if attempt + 1 < LOAD_TRIES:
                time.sleep(LOAD_WAIT)
        raise AutostartError(f"launchctl could not load {self.path} ({said or status})")

    def start(self) -> bool:
        return RUN(["launchctl", "kickstart", f"{self.domain}/{LABEL}"])[0] == 0

    def loaded(self) -> bool:
        """Whether the system knows the agent right now."""
        return RUN(["launchctl", "print", f"{self.domain}/{LABEL}"])[0] == 0

    def remove(self) -> bool:
        if not self.path.exists():
            return False
        RUN(["launchctl", "bootout", f"{self.domain}/{LABEL}"])      # not loaded is fine
        # launchctl answers before it has finished unloading. Wait until the system no longer knows the agent,
        # so that removed means removed, and a setup right after does not find the old one in its way.
        deadline = time.monotonic() + UNLOAD_SECONDS
        while self.loaded() and time.monotonic() < deadline:
            time.sleep(UNLOAD_WAIT)
        try:
            self.path.unlink()
        except OSError as exc:
            raise AutostartError(f"{self.path} could not be removed: {type(exc).__name__}") from None
        return True


def _systemd_word(word: str) -> str:
    """One word of a command, as a unit file takes it: quoted, with its own special characters doubled."""
    escaped = word.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{escaped}"'


class SystemdUser:
    """Linux: a service of the user's own systemd, started with their first login."""

    kind = "a systemd user service"
    keeps_it_up = True

    def __init__(self, home: Path, config_home: str | None = None):
        self.path = Path(config_home or home / ".config") / "systemd" / "user" / UNIT

    def unavailable(self) -> str | None:
        if RUN(["systemctl", "--user", "show-environment"])[0] != 0:
            return "this computer has no systemd user session"
        return None

    def installed(self) -> bool:
        return self.path.exists()

    def install(self, command: Sequence[str]) -> None:
        unit = ("[Unit]\n"
                "Description=Parsica Chronicle, the local service\n"
                "\n"
                "[Service]\n"
                "Type=simple\n"
                f"ExecStart={' '.join(_systemd_word(word) for word in command)}\n"
                # Started again when it dies; left alone when it stops because it was asked to (exit status 0).
                "Restart=on-failure\n"
                f"RestartSec={RETRY_SECONDS}\n"
                "\n"
                "[Install]\n"
                "WantedBy=default.target\n")
        try:
            _write(self.path, unit.encode("utf-8"))
        except OSError as exc:
            raise AutostartError(f"{self.path} could not be written: {type(exc).__name__}") from None
        RUN(["systemctl", "--user", "daemon-reload"])
        status, said = RUN(["systemctl", "--user", "enable", "--now", UNIT])
        if status != 0:
            raise AutostartError(f"systemctl could not enable {UNIT} ({said or status})")

    def start(self) -> bool:
        return RUN(["systemctl", "--user", "start", UNIT])[0] == 0

    def remove(self) -> bool:
        if not self.path.exists():
            return False
        RUN(["systemctl", "--user", "disable", "--now", UNIT])       # not enabled is fine
        try:
            self.path.unlink()
        except OSError as exc:
            raise AutostartError(f"{self.path} could not be removed: {type(exc).__name__}") from None
        RUN(["systemctl", "--user", "daemon-reload"])
        return True


class WindowsRun:
    """Windows: a value under the current user's Run key. Windows runs it at login and does nothing more, so
    local.py starts the service itself the rest of the time."""

    kind = "an entry in your Windows startup list"
    keeps_it_up = False

    def unavailable(self) -> str | None:
        return None

    def installed(self) -> bool:
        return _registry().get(RUN_VALUE) is not None

    def install(self, command: Sequence[str]) -> None:
        try:
            _registry().set(RUN_VALUE, subprocess.list2cmdline(list(command)))
        except OSError as exc:
            raise AutostartError(f"the startup entry could not be written: {type(exc).__name__}") from None

    def start(self) -> bool:
        return False            # nothing here starts a service now; local.py does

    def remove(self) -> bool:
        if _registry().get(RUN_VALUE) is None:
            return False
        try:
            _registry().delete(RUN_VALUE)
        except OSError as exc:
            raise AutostartError(f"the startup entry could not be removed: {type(exc).__name__}") from None
        return True


def entry(platform: str | None = None, home: Path | None = None) -> Any:
    """The login entry for this kind of computer, or None where Chronicle knows of none."""
    platform = platform or sys.platform
    home = home or Path.home()
    if platform == "darwin":
        return LaunchAgent(home, os.getuid())
    if platform.startswith("linux"):
        return SystemdUser(home, os.environ.get("XDG_CONFIG_HOME"))
    if platform == "win32":
        return WindowsRun()
    return None
