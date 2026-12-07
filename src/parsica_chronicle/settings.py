"""Settings a person saves with a command, kept in a file in the store folder: settings.json.

The background work's settings can come from the environment, as they always could, or from this file, which
the commands write: chronicle provider, model, fallbacks, effort, address, price and key (__main__.py). So can
the one setting that stands apart from the background work: chronicle copies, whether the hooks keep each prompt
and reply. The environment wins: a setting in both is read from the environment, so a service set up with an env
file behaves as it always did.

The file may hold only the settings in NAMES, each as a string; one list, the key variables that a key was
saved for in the computer's keychain (KEYCHAIN), by name; and what local mode chose (LOCAL): its port and
where its token is kept, never the token, or the web address of the Chronicle in the cloud this computer connects
to (remote.py), and the answers setup keeps about Claude Code and Codex (clients.py). No key and no token is ever
written here: a value shaped like a
credential is refused on the way in and on the way out. The file is written whole,
through a new file beside it (private.replace), and only its owner may read it, on every system.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from . import private, providers
from .gates import first_credential
# What local mode chose (local.py), checked by the rules a hook reads them by too (place.py): its port, where its
# token is kept, how it backs its store up, whether it was removed, the address of a Chronicle in the cloud, and the
# answers setup keeps about Claude Code and Codex (clients.py).
from .place import CLOUD_ADDRESS, LOCAL, LOCAL_BACKUPS, LOCAL_TOKEN_STORES, local_problem
from .place import SETTINGS_FILE as FILE

KEYCHAIN = "keychain"           # the key variables a key was saved for in the keychain, names only

# The settings this file may hold, as the environment names them: the background work's, a provider's own address
# among them, and whether the hooks keep conversation copies.
NAMES: tuple[str, ...] = (
    "CHRONICLE_PROVIDER", "CHRONICLE_MODEL", "CHRONICLE_FALLBACK_MODELS", "CHRONICLE_EFFORT", "CHRONICLE_BASE_URL",
    "CHRONICLE_PRICE_IN", "CHRONICLE_PRICE_OUT", "CHRONICLE_CONVERSATION_COPIES",
) + tuple(spec.base_url_var for spec in providers.PROVIDERS.values())

_KEY_VAR = re.compile(r"[A-Z][A-Z0-9_]{0,60}_API_KEY")


class SettingsError(Exception):
    """The settings file cannot be used as it is. The message says why and never holds a value."""


def path(store_path: Path) -> Path:
    return Path(store_path) / FILE


def _check(data: Any, where: Path) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise SettingsError(f"{where} is not a JSON object of settings")
    unknown = sorted(name for name in data if name not in NAMES and name not in (KEYCHAIN, LOCAL))
    if unknown:
        raise SettingsError(f"{where} holds {', '.join(unknown)}, which is not a setting this file may hold")
    for name, value in data.items():
        if name == KEYCHAIN:
            if not isinstance(value, list) or not all(isinstance(v, str) and _KEY_VAR.fullmatch(v) for v in value):
                raise SettingsError(f"{where}: {KEYCHAIN} must be a list of key variable names")
        elif name == LOCAL:
            _check_local(value, where)
        elif not isinstance(value, str):
            raise SettingsError(f"{where}: {name} must be a string")
    found = first_credential((name, value) for name, value in data.items() if name not in (KEYCHAIN, LOCAL))
    if found:
        raise SettingsError(f"{where}: {found[0]} holds what looks like {found[1]}. A key belongs in the keychain "
                            "or the environment, never in this file")
    return dict(data)


def _check_local(value: Any, where: Path) -> None:
    """What local mode may save (place.local_problem): a port, the place its token is kept, as one of two words, how
    it backs its store up, as one of three, whether it was removed, the web address of a Chronicle in the cloud,
    and the answers setup keeps about Claude Code and Codex. Nothing else, so a token can never be written here by
    mistake."""
    problem = local_problem(value)
    if problem is not None:
        raise SettingsError(f"{where}: {problem}")


def read(store_path: Path) -> dict[str, Any]:
    """The saved settings, or none when the file is not there. Raises SettingsError for a file it cannot use."""
    where = path(store_path)
    try:
        text = where.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise SettingsError(f"{where} cannot be read: {type(exc).__name__}") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise SettingsError(f"{where} is not valid JSON; fix it, or delete it to start again") from None
    return _check(data, where)


def write(store_path: Path, data: Mapping[str, Any]) -> Path:
    """Replace the saved settings whole: through a new file beside it, readable only by its owner on every system
    (private.replace). An empty list of keychain names is left out, and so is an empty set of local choices.
    Returns the file's path."""
    where = path(store_path)
    clean = _check({name: value for name, value in data.items() if not (name in (KEYCHAIN, LOCAL) and not value)},
                   where)
    private.replace(where, (json.dumps(clean, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return where


def effective(env: Mapping[str, str], saved: Mapping[str, Any]) -> dict[str, str]:
    """The environment, with each saved setting added where the environment does not set it."""
    merged = dict(env)
    for name, value in saved.items():
        if name in NAMES and name not in env:
            merged[name] = value
    return merged


def keychain_names(saved: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(saved.get(KEYCHAIN) or ())


def local(saved: Mapping[str, Any]) -> dict[str, Any]:
    """What local mode saved: its port and where its token is kept, each only when it was chosen."""
    return dict(saved.get(LOCAL) or {})
