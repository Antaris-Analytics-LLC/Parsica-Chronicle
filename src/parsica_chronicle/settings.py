"""Settings a person saves with a command, kept in the store folder: settings.json, and beside it
settings-optional.json.

The background work's settings can come from the environment, as they always could, or from this file, which
the commands write: chronicle provider, model, fallbacks, effort, address, price and key (__main__.py). So can
the one setting that stands apart from the background work: chronicle copies, whether the hooks keep each prompt
and reply. The environment wins: a setting in both is read from the environment, so a service set up with an env
file behaves as it always did. One saved setting wins over the environment: a provider of none. Off is off wherever
it is said, so chronicle provider none stops the paid calls on a service whose hosting settings name a provider
(switched_off below).

The file may hold only the settings in NAMES, each as a string; one list, the key variables that a key was
saved for in the computer's keychain (KEYCHAIN), by name; the provider the saved settings were saved for, kept
while the provider is none (SAVED_FOR); and what local mode chose (LOCAL): its port and
where its token is kept, never the token, or the web address of the Chronicle in the cloud this computer connects
to (remote.py), and the answers setup keeps about Claude Code and Codex (clients.py). No key and no token is ever
written here: a value shaped like a
credential is refused on the way in and on the way out. The file is written whole,
through a new file beside it (private.replace), and only its owner may read it, on every system.

Two files, for two kinds of setting. settings.json holds what must be understood: a version that finds a name
there it does not know stops, and says to update, as every version always has. So this version writes nothing
there that the release before it, 1.0.0b1, does not take, and going back to that release needs no hand step
(MUST_UNDERSTAND). settings-optional.json holds what is safe to skip: a version that finds a name there it does
not know skips it, says so in the service's log, and keeps it when it writes the file again. 1.0.0b1 never
looks at that file. The two things this version saves that 1.0.0b1 refuses go there: the provider the saved
settings were saved for (SAVED_FOR), and a key variable in the keychain list whose name is not an _API_KEY one,
as Amazon Bedrock's is. A value shaped like a credential stops the start in either file, whatever its name, and
so does a name shaped like one, which is never written out, in an error or in the log.

A version that does not look at the optional file can change settings.json under it. So the note of the provider
is kept with a mark of the settings it was saved with (SAVED_WITH), and counts only while settings.json still
holds those: after 1.0.0b1 saved another provider's model there, the note is about settings that are gone, and
it is skipped, said, and taken away at the next write.

One place has no optional file: a store folder whose path is so long that settings.json just fits under the 259
characters Windows takes without long paths. The longer name does not fit there, so it holds nothing, and what
would go to it is written to settings.json, as before there were two files (_too_long). Everything still works
there. Only going back to 1.0.0b1 from such a folder takes the hand step it always took.
"""

from __future__ import annotations

import errno
import hashlib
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

OPTIONAL_FILE = "settings-optional.json"    # beside it: what a version that does not know it may skip
KEYCHAIN = "keychain"           # the key variables a key was saved for in the keychain, names only
# The provider that was switched off with chronicle provider none, by name: the one the saved model, fallbacks,
# effort, address and price were saved for. Kept while the saved provider is none and one of those is saved, so that
# the same provider named again finds them as they were left (commands.cmd_provider). It is a note for a command
# and no setting of the service, so it is safe to skip, and it is kept in settings-optional.json: 1.0.0b1 refuses a
# settings.json that holds it and does not start.
SAVED_FOR = "saved_for"
# Beside SAVED_FOR in settings-optional.json: a mark of the settings it was saved with (_mark). Never in settings.json.
SAVED_WITH = "saved_with"

# The settings this file may hold, as the environment names them: the background work's, a provider's own address
# among them, and whether the hooks keep conversation copies.
NAMES: tuple[str, ...] = (
    "CHRONICLE_PROVIDER", "CHRONICLE_MODEL", "CHRONICLE_FALLBACK_MODELS", "CHRONICLE_EFFORT", "CHRONICLE_BASE_URL",
    "CHRONICLE_PRICE_IN", "CHRONICLE_PRICE_OUT", "CHRONICLE_CONVERSATION_COPIES",
) + tuple(spec.base_url_var for spec in providers.PROVIDERS.values())

# A key variable's name, as the keychain list may hold it: one that ends in _API_KEY, as most providers name
# theirs, or a provider's own name for its key where it is another, as Amazon Bedrock's AWS_BEARER_TOKEN_BEDROCK is.
# The first kind is all that 1.0.0b1 takes in settings.json, so the other kind is kept in settings-optional.json.
_KEY_VAR = re.compile(r"[A-Z][A-Z0-9_]{0,60}_API_KEY")
_KEY_VARS = frozenset(spec.key_var for spec in providers.PROVIDERS.values())
# A name the optional file's keychain list may hold, from this version or a later one: a variable's name.
_ANY_VAR = re.compile(r"[A-Z][A-Z0-9_]{0,80}")
# What settings.json may hold when this version writes it: the names 1.0.0b1 takes there, and no other. A setting
# added after it that must be understood joins this list, and a version from before it then stops on it, which is
# the point; one that is safe to skip goes to settings-optional.json and never here.
MUST_UNDERSTAND: tuple[str, ...] = NAMES + (KEYCHAIN, LOCAL)
PROVIDER = "CHRONICLE_PROVIDER"
OFF = "none"                    # the provider that is no provider: no background work, and no model called


class SettingsError(Exception):
    """The settings file cannot be used as it is. The message says why and never holds a value."""


def path(store_path: Path) -> Path:
    return Path(store_path) / FILE


def optional_path(store_path: Path) -> Path:
    return Path(store_path) / OPTIONAL_FILE


def _no_key_as_a_name(data: Mapping[Any, Any], where: Path) -> None:
    """A name shaped like a credential stops the start as a value shaped like one does. The name itself is never
    written out: not here, and not in what is said of a name that was skipped or is not known."""
    found = first_credential([("a name in it", [str(name) for name in data])])
    if found:
        raise SettingsError(f"{where}: {found[0]} holds what looks like {found[1]}. A key belongs in the keychain "
                            "or the environment, never in this file")


def _mark(saved: Mapping[str, Any]) -> str:
    """A mark of the background work's saved settings, as settings.json holds them: the provider and everything
    saved for it. Whether the hooks keep conversation copies is no part of it."""
    bound = {name: saved[name] for name in sorted(NAMES) if name in saved and name != "CHRONICLE_CONVERSATION_COPIES"}
    return hashlib.sha256(json.dumps(bound, sort_keys=True).encode("utf-8")).hexdigest()[:32]


def _check(data: Any, where: Path) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise SettingsError(f"{where} is not a JSON object of settings")
    _no_key_as_a_name(data, where)
    unknown = sorted(str(name) for name in data if name not in NAMES and name not in (KEYCHAIN, LOCAL, SAVED_FOR))
    if len(unknown) == 1:
        raise SettingsError(f"{where}: {unknown[0]} is a setting from a newer version that this version must not "
                            "ignore. Update Chronicle, or take it out.")
    if unknown:
        raise SettingsError(f"{where}: {', '.join(unknown)} are settings from a newer version that this version "
                            "must not ignore. Update Chronicle, or take them out.")
    for name, value in data.items():
        if name == KEYCHAIN:
            if not isinstance(value, list) or not all(_is_key_var(v) for v in value):
                raise SettingsError(f"{where}: {KEYCHAIN} must be a list of key variable names")
        elif name == LOCAL:
            _check_local(value, where)
        elif name == SAVED_FOR:
            if not isinstance(value, str) or value not in providers.PROVIDERS:   # a name from the list, no other
                raise SettingsError(f"{where}: {SAVED_FOR} must be the name of a provider")
        elif not isinstance(value, str):
            raise SettingsError(f"{where}: {name} must be a string")
    found = first_credential((name, value) for name, value in data.items() if name not in (KEYCHAIN, LOCAL))
    if found:
        raise SettingsError(f"{where}: {found[0]} holds what looks like {found[1]}. A key belongs in the keychain "
                            "or the environment, never in this file")
    return dict(data)


def _is_key_var(value: Any) -> bool:
    return isinstance(value, str) and (value in _KEY_VARS or _KEY_VAR.fullmatch(value) is not None)


def _check_local(value: Any, where: Path) -> None:
    """What local mode may save (place.local_problem): a port, the place its token is kept, as one of two words, how
    it backs its store up, as one of three, whether it was removed, the web address of a Chronicle in the cloud,
    and the answers setup keeps about Claude Code and Codex. Nothing else, so a token can never be written here by
    mistake."""
    problem = local_problem(value)
    if problem is not None:
        raise SettingsError(f"{where}: {problem}")


def _strings(value: Any):
    """Every string in *value*, a JSON value: its own, and those of its lists and objects, names and all."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for name, item in value.items():
            yield str(name)
            yield from _strings(item)


def _check_optional(data: Any, where: Path) -> tuple[dict[str, Any], dict[str, Any], tuple[str, ...]]:
    """What settings-optional.json holds, in three parts: what this version uses of it, what it does not know or
    cannot use and so skips, kept as it is for the next write, and a line for each thing skipped. A file that is
    no object of settings, or holds a value shaped like a credential under any name, is a SettingsError: skipping
    is for a setting, never for a key left in a file."""
    if not isinstance(data, dict):
        raise SettingsError(f"{where} is not a JSON object of settings")
    _no_key_as_a_name(data, where)
    for name, value in data.items():
        found = first_credential([(str(name), list(_strings(value)))])
        if found:
            raise SettingsError(f"{where}: {found[0]} holds what looks like {found[1]}. A key belongs in the "
                                "keychain or the environment, never in this file")
    used: dict[str, Any] = {}
    kept: dict[str, Any] = {}
    skipped: list[str] = []
    for name, value in data.items():
        if name == SAVED_FOR and isinstance(value, str) and value in providers.PROVIDERS:
            used[name] = value
        elif name == SAVED_WITH and isinstance(value, str):
            used[name] = value              # of use only with the note it marks (read_all), and never kept without
        elif name == KEYCHAIN and isinstance(value, list) and all(
                isinstance(v, str) and _ANY_VAR.fullmatch(v) for v in value):
            used[name] = list(value)
        else:
            kept[name] = value
            what = "holds a value this version cannot use" if name in (SAVED_FOR, KEYCHAIN) else \
                "is not a setting this version knows"
            skipped.append(f"{name} in {where} {what}, so it is skipped.")
    return used, kept, tuple(skipped)


def _too_long(exc: OSError, where: Path) -> bool:
    """Whether *exc* says the system does not take a path as long as *where*, as Windows without long paths says of
    one of 260 characters or more: in its own word for that, or, on Windows, by not finding a path whose folder is
    there."""
    if exc.errno == errno.ENAMETOOLONG or getattr(exc, "winerror", None) == 206:
        return True
    return isinstance(exc, FileNotFoundError) and where.parent.is_dir()


def _load(where: Path, optional: bool = False) -> Any:
    """The JSON a settings file holds, or None when the file is not there. Raises SettingsError for one that cannot
    be read. The *optional* file is not there either where its path is too long for the system: nothing could have
    written it (_too_long)."""
    try:
        text = where.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        if optional and _too_long(exc, where):
            return None
        raise SettingsError(f"{where} cannot be read: {type(exc).__name__}") from None
    try:
        return json.loads(text)
    except ValueError:
        raise SettingsError(f"{where} is not valid JSON; fix it, or delete it to start again") from None


def _read_optional(store_path: Path) -> tuple[dict[str, Any], dict[str, Any], tuple[str, ...]]:
    where = optional_path(store_path)
    data = _load(where, optional=True)
    return ({}, {}, ()) if data is None else _check_optional(data, where)


def read_all(store_path: Path) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The saved settings, from both files as one, and a line for each thing in settings-optional.json that this
    version skipped. Raises SettingsError for a file it cannot use: settings.json that holds a name this version
    does not know, either file that is not JSON, or a value or a name in either that is shaped like a credential.

    The note of the provider in the optional file counts only with the mark of the settings it was saved with, and
    only while settings.json still holds those (_mark). Otherwise a version that does not look at that file has
    changed them since, the note is about settings that are gone, and it is skipped."""
    where = path(store_path)
    data = _load(where)
    saved = {} if data is None else _check(data, where)
    used, _kept, skipped = _read_optional(store_path)
    if SAVED_FOR in used:
        if used.get(SAVED_WITH) == _mark(saved):
            saved[SAVED_FOR] = used[SAVED_FOR]
        else:
            skipped += (f"{SAVED_FOR} in {optional_path(store_path)} was saved with other settings than {where} "
                        "holds now, so it is skipped.",)
    names = list(dict.fromkeys([*(saved.get(KEYCHAIN) or ()), *(used.get(KEYCHAIN) or ())]))
    if names:
        saved[KEYCHAIN] = names
    return saved, skipped


def read(store_path: Path) -> dict[str, Any]:
    """The saved settings, or none when no file is there. Raises SettingsError for a file it cannot use."""
    return read_all(store_path)[0]


def write(store_path: Path, data: Mapping[str, Any]) -> Path:
    """Replace the saved settings whole: through a new file beside it, readable only by its owner on every system
    (private.replace). An empty list of keychain names is left out, and so is an empty set of local choices.
    Returns settings.json's path.

    What 1.0.0b1 takes goes to settings.json, and the rest to settings-optional.json (the module's first lines say
    which). What that file holds that this version skipped is written back as it was, so a setting a newer version
    saved there is still there when that version runs again. With nothing to hold, the optional file is taken
    away. It is written first: settings.json never names what the other file does not hold yet."""
    where, beside = path(store_path), optional_path(store_path)
    clean = _check({name: value for name, value in data.items() if not (name in (KEYCHAIN, LOCAL) and not value)},
                   where)
    names = list(clean.get(KEYCHAIN) or ())
    first = [name for name in names if _KEY_VAR.fullmatch(name)]
    must = {name: value for name, value in clean.items() if name in MUST_UNDERSTAND and name != KEYCHAIN}
    if first:
        must[KEYCHAIN] = first
    _used, optional, _skipped = _read_optional(store_path)   # what this version skipped is kept as it was
    if SAVED_FOR in clean:
        optional[SAVED_FOR] = clean[SAVED_FOR]
        optional[SAVED_WITH] = _mark(must)
    if len(first) < len(names):
        optional[KEYCHAIN] = [name for name in names if name not in first]
    try:
        if optional:
            private.replace(beside, (json.dumps(optional, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        else:
            beside.unlink(missing_ok=True)
    except OSError as exc:
        if not _too_long(exc, beside):
            raise
        must = clean                        # no room for the longer name here: all of it in settings.json, as before
    private.replace(where, (json.dumps(must, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return where


def switched_off(env: Mapping[str, str], saved: Mapping[str, Any]) -> str | None:
    """The provider the environment names, as it is written there, when a saved provider of none switches it off;
    None when no saved none does. The background work is paid calls, so off is off wherever it is said: a saved
    none is the one saved setting that wins over the environment."""
    kept = saved.get(PROVIDER)
    if not isinstance(kept, str) or kept.strip().lower() != OFF:
        return None
    named = (env.get(PROVIDER) or "").strip()
    return named if named and named.lower() != OFF else None


def effective(env: Mapping[str, str], saved: Mapping[str, Any]) -> dict[str, str]:
    """The environment, with each saved setting added where the environment does not set it, and with the provider
    as none where a saved none switches off the one the environment names (switched_off)."""
    merged = dict(env)
    for name, value in saved.items():
        if name in NAMES and name not in env:
            merged[name] = value
    if switched_off(env, saved) is not None:
        merged[PROVIDER] = OFF
    return merged


def keychain_names(saved: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(saved.get(KEYCHAIN) or ())


def saved_for(env: Mapping[str, str], saved: Mapping[str, Any]) -> str:
    """The provider the saved model, fallbacks, effort, address and price were saved for, or none: the saved
    provider; while that is none, the one it was switched off from (SAVED_FOR); and where no provider was ever
    saved, the one the environment names, since they were saved while that one ran."""
    kept = saved.get(PROVIDER)
    kept = kept.strip().lower() if isinstance(kept, str) else ""
    if kept and kept != OFF:
        return kept
    before = saved.get(SAVED_FOR)
    if isinstance(before, str) and before:
        return before
    return OFF if kept else (env.get(PROVIDER) or "").strip().lower() or OFF


def local(saved: Mapping[str, Any]) -> dict[str, Any]:
    """What local mode saved: its port and where its token is kept, each only when it was chosen."""
    return dict(saved.get(LOCAL) or {})
