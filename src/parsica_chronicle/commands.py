"""The commands that show and save the background work's settings, one for each setting:

    chronicle settings                  every setting, its value, and where it comes from
    chronicle provider [NAME]           the provider; changing it to another clears what was saved for the one before
    chronicle model [NAME]              the main model
    chronicle fallbacks [MODEL ...]     the models tried after it; provider=model for one on another provider
    chronicle effort [VALUE]            how hard the model is asked to think
    chronicle address [URL]             the provider's address, where it differs by account or machine
    chronicle price [IN OUT]            the main model's price, in US dollars per million tokens
    chronicle key [PROVIDER]            a key, typed at a hidden prompt and saved in the computer's keychain

and one for the setting that stands apart from the background work:

    chronicle copies [on|off]           whether the hooks keep each prompt and reply (the conversation copies)

Given no value, each shows the current one and where it comes from. --clear removes what was saved, so the
default or the environment applies again. Nothing is saved that the service would refuse to start with: each
change is checked on its own and then as a whole, and a refused change saves nothing.

Settings go to the store folder's settings.json (settings.py), and the environment wins over them, but for one:
a saved provider of none switches the background work off even where the environment names a provider, as a
hosting service's settings do. A key goes to the keychain (keychain.py): never to a file, never on the command
line, never to the screen.

A folder that is this computer's connection to a Chronicle in the cloud holds none of that Chronicle's settings, and
no service reads what is saved in it. So there every one of these commands saves nothing, shows nothing, and says
where the settings are changed (_env).
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path
from typing import Any, Mapping

from . import backup, config, extras, keychain, providers, settings
from .config import ConfigError
from .extras import program

# What belongs to one provider, and is cleared when the provider changes to another.
BELONGS_TO_PROVIDER = ("CHRONICLE_MODEL", "CHRONICLE_FALLBACK_MODELS", "CHRONICLE_EFFORT", "CHRONICLE_BASE_URL",
                       "CHRONICLE_PRICE_IN", "CHRONICLE_PRICE_OUT")
NO_DEFAULT = "not set"


class Refused(Exception):
    """A command that saves nothing. The message says why and never holds a key."""


# ---------------------------------------------------------------------- reading what is there

def in_the_cloud(folder: Path, address: str) -> str:
    """What a setting command says in a folder that is a connection to a Chronicle in the cloud: that nothing is
    saved there, and where that Chronicle's settings are changed."""
    return (f"{folder} is this computer's connection to a Chronicle in the cloud, at {address}. That Chronicle's "
            "settings are kept in the cloud, and no service reads a setting saved in this folder, so nothing is "
            "saved here. To change one, use the service's own page at Fly.io or Render, where its secrets or "
            "environment variables are kept, or run this command in the service's shell: at Fly.io, fly ssh console "
            "--app NAME, with your app's name, or the Shell page at Render")


def _env(args: argparse.Namespace) -> dict[str, str]:
    """The environment, with the store folder the command line names; with none named and none in the environment,
    the usual one in the home folder, where a Chronicle is there (config.for_command).

    Refused where the folder is this computer's connection to a Chronicle in the cloud, named with --store, by
    CHRONICLE_STORE_PATH, or the usual one: its settings are in the cloud, and the message says where they are
    changed (in_the_cloud)."""
    try:
        env = config.for_command(args)
    except config.CloudConnection as exc:
        raise Refused(in_the_cloud(exc.folder, exc.address)) from None
    except ConfigError as exc:
        raise Refused(str(exc)) from None
    named = env.get("CHRONICLE_STORE_PATH", "").strip()
    address = config.cloud_connection(Path(named)) if named else None
    if address:
        raise Refused(in_the_cloud(Path(named), address))
    return env


def _place(env: Mapping[str, str]) -> tuple[Path, dict[str, Any]]:
    """The store folder and the settings saved in it."""
    path = config.store_path(env)
    try:
        return path, settings.read(path)
    except settings.SettingsError as exc:
        raise Refused(str(exc)) from None


SAVED_NONE_WINS = "saved, and it wins over the environment"


def _source(name: str, env: Mapping[str, str], saved: Mapping[str, Any]) -> str:
    if name == settings.PROVIDER and settings.switched_off(env, saved) is not None:
        return SAVED_NONE_WINS
    if name in env:
        return "from the environment"
    if name in saved:
        return "saved"
    return "the default"


def _provider_now(env: Mapping[str, str], saved: Mapping[str, Any]) -> str:
    raw = settings.effective(env, saved).get("CHRONICLE_PROVIDER") or "none"
    return raw.strip().lower() or "none"


STILL_NAMED = "THE BACKGROUND WORK IS SWITCHED OFF, BUT THE HOSTING SERVICE'S SETTINGS STILL NAME A PROVIDER."


def _still_named(env: Mapping[str, str], saved: Mapping[str, Any], *, loud: bool) -> list[str]:
    """What to say where a saved none switches off a provider the environment still names, as a hosting service's
    settings do: that off is off, that the name is still there, and how to take it out there. Said loudly by the
    command that switched it off, and in fewer words by the ones that show the settings. Empty anywhere else."""
    named = settings.switched_off(env, saved)
    if named is None:
        return []
    to = f" to {named.lower()}" if named.lower() in providers.PROVIDERS else ""    # shown only when it is a provider
    there = (f"{settings.PROVIDER} is still set{to} in the environment, which is where the settings of a hosting "
             "service such as Fly.io or Render arrive.")
    out = ("To take it out there too: at your hosting service, open the settings of the service Chronicle runs as, "
           f"where its environment variables or secrets are kept, delete {settings.PROVIDER}, and let the service "
           "restart. On a server of your own, take it out of the env file the service starts with.")
    again = (f"To switch the background work on again: {program()} provider NAME. While {settings.PROVIDER} is set in "
             "the environment, the provider it names there is the one that runs, whichever is saved.")
    if not loud:
        return ["The saved none wins: the background work is off, and no model is called. " + there, out, again]
    return ["", STILL_NAMED,
            "The saved none wins over it. Off is off: from the service's next start, no model is called.",
            "Restart the service now, so that it reads the saved none. " + backup.how_to_restart(env),
            there, out, again]


# ---------------------------------------------------------------------- saving

def _check_value(name: str, value: str, provider: str) -> None:
    """One setting on its own, by the rule the service reads it with. Raises ConfigError."""
    if name == "CHRONICLE_PROVIDER":
        config._provider({name: value})
    elif name == config.COPIES_VAR:
        config._copies({name: value})
    elif name == "CHRONICLE_MODEL":
        config._model(name, value)
    elif name == "CHRONICLE_FALLBACK_MODELS":
        if value.strip().lower() not in ("", "none"):
            home = provider if provider in providers.PROVIDERS else "anthropic"
            for part in value.replace(",", " ").split():
                config._fallback(part, home)
    elif name == "CHRONICLE_EFFORT":
        config._effort({name: value}, provider)
    elif name.endswith("_BASE_URL"):
        owner = provider if name == "CHRONICLE_BASE_URL" else name[len("CHRONICLE_"):-len("_BASE_URL")].lower()
        config._address(name, value, providers.PROVIDERS.get(owner, providers.PROVIDERS["custom"]))


def _save(env: Mapping[str, str], changes: Mapping[str, str | None], kept: tuple[str, ...] = ()) -> int:
    """Apply *changes* to the saved settings (None removes one), check them, and write them. Returns the exit
    code. Each change is checked on its own and the whole as the service would read it; a refusal saves nothing.
    *kept* is what the command has to say of settings it left as they were, said with what it saved."""
    path, saved = _place(env)
    new = dict(saved)
    for name, value in changes.items():
        if value is None:
            new.pop(name, None)
        else:
            new[name] = value
    provider = _provider_now(env, new)
    try:
        for name, value in changes.items():
            if value is not None:
                _check_value(name, value, provider)
        if "CHRONICLE_PRICE_IN" in changes or "CHRONICLE_PRICE_OUT" in changes:
            config._price(new)
        loaded = config.load(env, need_tokens=False, read_keychain=False, saved=new)
        where = settings.write(path, new)
    except (ConfigError, settings.SettingsError) as exc:
        raise Refused(f"nothing was saved. {exc}") from None
    except OSError as exc:
        raise Refused(f"nothing was saved. {_not_written(path, exc)}") from None
    still_named = _still_named(env, new, loud=True)
    for name, value in changes.items():
        if name == settings.SAVED_FOR:              # a note for the next chronicle provider NAME, not a setting
            continue
        print(f"Cleared {name}" if value is None else f"Saved {name}: {value}")
        if name in env and not (name == settings.PROVIDER and still_named):
            print(f"  {name} is also set in the environment, and the environment wins over a saved setting.")
    for line in kept:
        print(line)
    print(f"Settings file: {where}. The service reads it when it next starts.")
    if settings.PROVIDER in changes:            # said by the command that switched it off, and by no other
        for line in still_named:
            print(line)
    installed = True
    if settings.PROVIDER in changes or "CHRONICLE_FALLBACK_MODELS" in changes:      # a provider was picked
        installed = _install_packages(loaded)
    for note in _sdk_notes(loaded):             # what is still missing, after an install or where there is none
        print(f"Before it can call a model: {note}. The background work stays off until then.")
    return 0 if installed else 1


def _not_written(store: Path, exc: Exception) -> str:
    """Why the settings file was not written, in a line: what the check of it says, or that the file itself could
    not be written, as a folder that cannot be written to, a full disk or a file another program holds do it."""
    if isinstance(exc, settings.SettingsError):
        return str(exc)
    return f"{settings.path(store)} cannot be written: {type(exc).__name__}"


def _install_packages(loaded: config.Config | None) -> bool:
    """When a person picks a provider: install what reaches each provider in use and is not there yet, into the
    Python that runs Chronicle, saying what and where first. Each is the provider's own package, by its own name
    (extras.py). Nothing is installed with the background work off, or where Chronicle was not installed with pip,
    as in the container. False when pip could not install one; what it said is shown, with the line to type."""
    if loaded is None or not loaded.background:
        return True
    worked = True
    for extra in dict.fromkeys(providers.PROVIDERS[endpoint.provider].extra for endpoint in loaded.endpoints):
        wanted = extras.missing(extra)
        if not wanted:
            continue
        titles = [providers.PROVIDERS[endpoint.provider].title for endpoint in loaded.endpoints
                  if providers.PROVIDERS[endpoint.provider].extra == extra]
        worked = _install(" and ".join(dict.fromkeys(titles)), wanted) and worked
    return worked


def _install(reaches: str, wanted: list[str]) -> bool:
    """Install packages into the Python that runs Chronicle, saying what they reach, what they are and where they
    go first. False when pip could not: what it said is shown, with the line to type."""
    print(f"Installing what reaches {reaches}: {', '.join(wanted)}, from the Python Package Index, into the Python "
          f"that runs Chronicle ({extras.python()}). This can take a minute.")
    done, said = extras.install(wanted)
    if done:
        print("Installed.")
        return True
    print("It could not be installed. The end of what pip said:")
    for line in said.splitlines():
        print(f"  {line}")
    print(f"This step needs the network. To try again, run this command again, or: {extras.pip_line(wanted)}")
    return False


def have_keyring() -> bool:
    """The keyring package, which reaches this computer's keychain: there already, or installed here and now, as
    chronicle provider installs a provider's package. False when pip could not install it; what it said is shown.
    Where Chronicle was not installed with pip, as in the container, there is nothing to install it with, so
    nothing is tried, and whoever asked says what to do when the keychain then cannot be reached. chronicle key
    asks this before it asks for a key, and setup before it keeps a token in the keychain (local.ready_keychain)."""
    wanted = [] if keychain.installed() else extras.missing("keychain")
    return not wanted or _install("this computer's keychain", wanted)


def _sdk_notes(loaded: config.Config | None) -> list[str]:
    """What this install lacks to reach the providers in use: each missing package once, with the command that
    installs it. Empty with the background work off, which needs no package."""
    if loaded is None or not loaded.background:
        return []
    from .llm import sdk_missing

    found = (sdk_missing(endpoint.provider) for endpoint in loaded.endpoints)
    return list(dict.fromkeys(note for note in found if note))


def _show_one(name: str, env: Mapping[str, str], what: str) -> int:
    _path, saved = _place(env)
    merged = settings.effective(env, saved)
    value = merged.get(name)
    shown = value if value not in (None, "") else NO_DEFAULT
    print(f"{what}: {shown} ({_source(name, env, saved)})")
    return 0


def _set_or_show(args: argparse.Namespace, name: str, value: str | None, what: str) -> int:
    env = _env(args)
    if getattr(args, "clear", False):
        return _save(env, {name: None})
    if value is None:
        return _show_one(name, env, what)
    return _save(env, {name: value})


# ---------------------------------------------------------------------- the commands

def cmd_settings(args: argparse.Namespace) -> int:
    env = _env(args)
    path, saved = _place(env)
    print(f"Store folder: {path}")
    where = settings.path(path)
    print(f"Saved settings: {where}" + ("" if saved else " (nothing saved yet)")
          + ". The environment wins over a saved setting, but for a saved provider of none.\n")
    try:
        loaded = config.load(env, need_tokens=False, read_keychain=False)
    except ConfigError as exc:
        loaded = None
        problem = str(exc)
    rows: list[tuple[str, str, str]] = []
    if loaded is not None and loaded.background:
        endpoint = loaded.endpoints[0]
        rows.append(("provider", loaded.provider, _source("CHRONICLE_PROVIDER", env, saved)))
        rows.append(("model", loaded.model, _source("CHRONICLE_MODEL", env, saved)))
        rows.append(("fallbacks", ", ".join(loaded.fallback_models) or "none",
                     _source("CHRONICLE_FALLBACK_MODELS", env, saved)))
        rows.append(("effort", loaded.effort, _source("CHRONICLE_EFFORT", env, saved)))
        rows.append(("address", endpoint.base_url or "the provider's own", _source("CHRONICLE_BASE_URL", env, saved)))
        price = (f"{loaded.price[0]:g} in, {loaded.price[1]:g} out, per million tokens" if loaded.price
                 else "the built-in price, where Chronicle knows one")
        rows.append(("price", price, _source("CHRONICLE_PRICE_IN", env, saved)))
    else:
        merged = settings.effective(env, saved)
        for name, label in (("CHRONICLE_PROVIDER", "provider"), ("CHRONICLE_MODEL", "model"),
                            ("CHRONICLE_FALLBACK_MODELS", "fallbacks"), ("CHRONICLE_EFFORT", "effort"),
                            ("CHRONICLE_BASE_URL", "address"), ("CHRONICLE_PRICE_IN", "price in"),
                            ("CHRONICLE_PRICE_OUT", "price out")):
            rows.append((label, merged.get(name) or ("none" if label == "provider" else NO_DEFAULT),
                         _source(name, env, saved)))
    copies = _copies_now(env, saved)
    rows.append(("copies", {True: "on", False: "off", None: "not valid"}[copies], _source(config.COPIES_VAR, env, saved)))
    width = max(len(row[1]) for row in rows)
    for label, value, source in rows:
        print(f"  {label:<10} {value:<{width}}  {source}")
    print()
    for line in _key_lines(env, saved, loaded):
        print(line)
    print()
    if copies is False:
        print(COPIES_OFF + (" " + COPIES_OFF_BACKGROUND if loaded is not None and loaded.background else ""))
    if loaded is None:
        print(f"The service would refuse to start with these settings: {problem}")
        return 1
    missing = _sdk_notes(loaded)
    if not loaded.background:
        print(f"The background work is off: no model is called. {program()} provider NAME switches it on.")
        for line in _still_named(env, saved, loud=False):
            print(line)
    elif missing:
        print("The service would start with these settings, but the background work would stay off:")
        for note in missing:
            print(f"  {note}")
    else:
        print(f"The service would start with these settings. {program()} enrich --check asks the main model once, a "
              "paid call, and --check --fallbacks every fallback too.")
    return 0


def _key_lines(env: Mapping[str, str], saved: Mapping[str, Any], loaded: config.Config | None) -> list[str]:
    """Where each provider in use gets its key. No key is read, and none is shown."""
    if loaded is None or not loaded.background:
        return ["  keys       none read: the background work is off"]
    in_keychain = settings.keychain_names(saved)
    lines = []
    for endpoint in loaded.endpoints:
        spec = providers.PROVIDERS[endpoint.provider]
        if any(name == spec.key_var or name.startswith(spec.key_var + "_") for name in env if env.get(name)):
            where = "set in the environment"
        elif spec.key_var in in_keychain:
            where = "saved in the keychain"
        elif spec.without_key:
            where = f"not set, so {spec.without_key} are used"
        elif not spec.key_required:
            where = "not needed"
        else:
            where = f"not set; run {program()} key {spec.name}"
        lines.append(f"  {'keys' if not lines else '':<10} {spec.title} ({spec.key_var}): {where}")
    return lines


def cmd_provider(args: argparse.Namespace) -> int:
    env = _env(args)
    if args.name is None:
        _path, saved = _place(env)
        current = _provider_now(env, saved)
        print(f"provider: {current} ({_source('CHRONICLE_PROVIDER', env, saved)})\n")
        print(f"  {'none':<15} no background work: no model is called")
        for spec in providers.PROVIDERS.values():
            needs = ["a model"] if spec.model is None else []
            if spec.base_url_required:
                needs.append("an address")
            if spec.without_key:
                key = f"{spec.key_var}, or {spec.without_key}"
            else:
                key = spec.key_var + ("" if spec.key_required else ", when it wants one")
            extra = f"; needs {' and '.join(needs)}" if needs else ""
            print(f"  {spec.name:<15} {spec.title}: key {key}{extra}")
        print(f"\nTo change it: {program()} provider NAME, with --model and --address where it needs them.")
        for line in _still_named(env, saved, loud=False):
            print(line)
        return 0
    name = args.name.strip().lower()
    _path, saved = _place(env)
    changes: dict[str, str | None] = {"CHRONICLE_PROVIDER": name}
    kept: list[str] = []
    before = settings.saved_for(env, saved)     # the provider what is saved was saved for
    mine = [setting for setting in BELONGS_TO_PROVIDER if setting in saved]
    if name != "none" and before != name:
        for setting in mine:                    # they belong to the provider before
            if setting == "CHRONICLE_FALLBACK_MODELS" and _names_no_model(saved[setting]):
                kept.append(f"Kept {setting}: none. It names no model, so it holds for {name} too: no fallback "
                            "model is tried.")
            else:
                changes[setting] = None
    if args.model:
        changes["CHRONICLE_MODEL"] = args.model
    if args.address:
        changes["CHRONICLE_BASE_URL"] = args.address
    if name == "none":
        # Remembered, so that the same provider named again finds it all. Only where something is saved for it:
        # with nothing saved there is nothing to find, and the file stays one an older version can read.
        held = [setting for setting in BELONGS_TO_PROVIDER if changes.get(setting, saved.get(setting))]
        if before in providers.PROVIDERS and held:
            changes[settings.SAVED_FOR] = before
        elif settings.SAVED_FOR in saved:
            changes[settings.SAVED_FOR] = None
    else:
        if settings.SAVED_FOR in saved:
            changes[settings.SAVED_FOR] = None
        still = [setting for setting in mine if setting not in changes]     # not what this very command saves
        if before == name and _provider_now(env, saved) == "none" and still:
            kept.append(f"Kept what was saved for {name}: {', '.join(still)}.")   # said, since it is what runs
    spec = providers.PROVIDERS.get(name)
    after = settings.effective(env, {**saved, **{k: v for k, v in changes.items() if v is not None}})
    after = {k: v for k, v in after.items() if not (k in changes and changes[k] is None and k not in env)}
    needs = []
    if spec is not None and spec.model is None and not after.get("CHRONICLE_MODEL"):
        needs.append("--model NAME")
    if spec is not None and spec.base_url_required and not (after.get("CHRONICLE_BASE_URL")
                                                            or after.get(spec.base_url_var)):
        needs.append("--address URL")
    if needs:
        raise Refused(f"nothing was saved. {spec.title} needs {' and '.join(needs)} in the same step: "
                      f"{program()} provider {name} {' '.join(needs)}")
    return _save(env, changes, tuple(kept))


def _names_no_model(fallbacks: str) -> bool:
    """Whether a saved list of fallbacks is the choice to have none, which holds whatever the provider is."""
    return fallbacks.strip().lower() in ("", "none")


def cmd_model(args: argparse.Namespace) -> int:
    return _set_or_show(args, "CHRONICLE_MODEL", args.name, "model")


def cmd_fallbacks(args: argparse.Namespace) -> int:
    value = ", ".join(part.strip(", ") for part in args.models if part.strip(", ")) if args.models else None
    return _set_or_show(args, "CHRONICLE_FALLBACK_MODELS", value, "fallbacks")


def cmd_effort(args: argparse.Namespace) -> int:
    return _set_or_show(args, "CHRONICLE_EFFORT", args.value.lower() if args.value else None, "effort")


def cmd_address(args: argparse.Namespace) -> int:
    if args.provider:
        name = args.provider.strip().lower()
        if name not in providers.PROVIDERS:
            raise Refused(f"{name!r} is not a provider; the providers are {', '.join(providers.NAMES)}")
        setting = providers.PROVIDERS[name].base_url_var
    else:
        setting = "CHRONICLE_BASE_URL"
    return _set_or_show(args, setting, args.url, "address")


COPIES_ON = ("The hooks keep each prompt and reply in the store, and memory_search finds them when it is asked "
             "to include turns.")
COPIES_OFF = "The hooks keep no prompt and no reply: conversation copies are off."
COPIES_OFF_BACKGROUND = ("The background work has no turns to read, so it writes no checkpoints and no records from "
                         "conversations; it still describes what sessions write.")


def _copies_now(env: Mapping[str, str], saved: Mapping[str, Any]) -> bool | None:
    """Whether conversation copies are on as the service would read it; None for a value it would refuse."""
    try:
        return config._copies(settings.effective(env, saved))
    except ConfigError:
        return None


def cmd_copies(args: argparse.Namespace) -> int:
    env = _env(args)
    if args.clear:
        return _save(env, {config.COPIES_VAR: None})
    if args.value is None:
        _path, saved = _place(env)
        now = _copies_now(env, saved)
        if now is None:
            raise Refused(f"{config.COPIES_VAR} holds a value that is neither on nor off; "
                          f"set it with {program()} copies on or {program()} copies off")
        print(f"copies: {'on' if now else 'off'} ({_source(config.COPIES_VAR, env, saved)})")
        print(COPIES_ON if now else COPIES_OFF)
        return 0
    value = args.value.strip().lower()
    if value not in ("on", "off"):
        raise Refused(f"nothing was saved. Say on or off: {program()} copies on, or {program()} copies off")
    code = _save(env, {config.COPIES_VAR: value})
    _path, saved = _place(env)
    if _copies_now(env, saved):                 # as the service will read it: the environment may say otherwise
        print(COPIES_ON)
    else:
        print(COPIES_OFF + " What was already kept stays in the store.")
    return code


def cmd_price(args: argparse.Namespace) -> int:
    env = _env(args)
    if args.clear:
        return _save(env, {"CHRONICLE_PRICE_IN": None, "CHRONICLE_PRICE_OUT": None})
    if not args.prices:
        _path, saved = _place(env)
        merged = settings.effective(env, saved)
        price_in, price_out = merged.get("CHRONICLE_PRICE_IN"), merged.get("CHRONICLE_PRICE_OUT")
        if price_in and price_out:
            print(f"price: {price_in} in, {price_out} out, in US dollars per million tokens "
                  f"({_source('CHRONICLE_PRICE_IN', env, saved)})")
        else:
            print("price: not set. Chronicle uses its own price where it knows one, and counts tokens otherwise.")
        return 0
    if len(args.prices) != 2:
        raise Refused("give two prices, in US dollars per million tokens: the price in, then the price out")
    return _save(env, {"CHRONICLE_PRICE_IN": args.prices[0], "CHRONICLE_PRICE_OUT": args.prices[1]})


def _key_owner(env: Mapping[str, str], saved: Mapping[str, Any], named: str | None) -> providers.Provider:
    name = (named or _provider_now(env, saved)).strip().lower()
    if name == "none":
        raise Refused(f"name the provider the key is for, such as: {program()} key openai")
    if name not in providers.PROVIDERS:
        raise Refused(f"{name!r} is not a provider; the providers are {', '.join(providers.NAMES)}")
    return providers.PROVIDERS[name]


def cmd_key(args: argparse.Namespace) -> int:
    env = _env(args)
    path, saved = _place(env)
    spec = _key_owner(env, saved, args.provider)
    names = [name for name in settings.keychain_names(saved) if name != spec.key_var]
    instead = f"In a container or on a server, set {spec.key_var} in the environment instead."
    recorded = spec.key_var in settings.keychain_names(saved)
    if args.remove:
        try:
            removed = keychain.remove(spec.key_var)
        except keychain.KeychainError as exc:
            raise Refused(f"the key was not removed: {exc}") from None
        if recorded:
            try:
                settings.write(path, {**saved, settings.KEYCHAIN: names})
            except (settings.SettingsError, OSError) as exc:    # the keychain no longer holds it by now
                raise Refused(f"the key for {spec.title} is out of this computer's keychain, but the settings file "
                              f"still lists {spec.key_var} as saved there: {_not_written(path, exc)}. Run this "
                              "again once the file can be written") from None
        print(f"Removed the key for {spec.title} from the keychain." if removed
              else f"There was no key for {spec.title} in the keychain.")
        return 0
    from .local import someone_to_ask       # a real terminal, which on Windows the null device also claims to be

    if not someone_to_ask():
        raise Refused(f"{program()} key reads the key at a hidden prompt, so run it in your own terminal. It never "
                      "takes a key from a pipe or from the command line.")
    # The keyring package reaches the keychain. Where this Chronicle does not have it, it is installed here, before
    # the key is asked for (have_keyring). Where Chronicle was not installed with pip, as in the container, there is
    # nothing to install it with, and the message below says what to do.
    if not have_keyring():
        raise Refused("no key was asked for, and nothing was saved: the keyring package, which reaches this "
                      f"computer's keychain, could not be installed. {instead}")
    try:
        keychain.ready()                        # said before the key is typed, not after
        value = getpass.getpass(f"Key for {spec.title} ({spec.key_var}), hidden as you type: ").strip()
        if not value:
            raise Refused("nothing was typed, so nothing was saved")
        if any(ch.isspace() for ch in value) or len(value) > 1000:
            raise Refused("what was typed does not look like one key, so nothing was saved")
        keychain.put(spec.key_var, value)
    except keychain.KeychainError as exc:
        raise Refused(f"nothing was saved: {exc}. {instead}") from None
    if not recorded:                            # a key typed again is already on the file's list, which stays as it is
        try:
            settings.write(path, {**saved, settings.KEYCHAIN: names + [spec.key_var]})
        except (settings.SettingsError, OSError) as exc:        # the key is in the keychain by now
            raise Refused(f"the key is in this computer's keychain, as {spec.key_var}, but the settings file could "
                          f"not record that it is there, so the service will not read it: {_not_written(path, exc)}. "
                          f"To take it out again: {program()} key {spec.name} --remove") from None
    print(f"Saved the key for {spec.title} in this computer's keychain, as {spec.key_var}. It is never written to "
          "a file or shown.")
    if spec.key_var in env:
        print(f"  {spec.key_var} is also set in the environment, and the environment wins over the keychain.")
    print("The service reads it when it next starts.")
    return 0


# ---------------------------------------------------------------------- registry

def add_parsers(sub: Any) -> None:
    """The setting commands, on the command line's subparsers."""

    def parser(name: str, summary: str, func) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=summary, description=summary)
        p.add_argument("--store", help=config.STORE_HELP)
        p.set_defaults(func=func)
        return p

    parser("settings", "show every setting and where it comes from", cmd_settings)

    p = parser("provider", "show or set the provider the background work calls", cmd_provider)
    p.add_argument("name", nargs="?", help=f"one of: none, {', '.join(providers.NAMES)}")
    p.add_argument("--model", help="the model to call, in the same step")
    p.add_argument("--address", help="the provider's address, in the same step, where it needs one")

    p = parser("model", "show or set the main model", cmd_model)
    p.add_argument("name", nargs="?", help="the model's name, as the provider writes it")
    p.add_argument("--clear", action="store_true", help="remove the saved model")

    p = parser("fallbacks", "show or set the models tried after the main one", cmd_fallbacks)
    p.add_argument("models", nargs="*", help="models in order; provider=model for one on another provider; none")
    p.add_argument("--clear", action="store_true", help="remove the saved list, so the provider's default applies")

    p = parser("effort", "show or set how hard the model is asked to think", cmd_effort)
    p.add_argument("value", nargs="?", help="a value the provider takes, or default to send none")
    p.add_argument("--clear", action="store_true", help="remove the saved effort")

    p = parser("address", "show or set the provider's address, where it differs by account or machine", cmd_address)
    p.add_argument("url", nargs="?", help="https, unless it is this machine or a private network address")
    p.add_argument("--provider", help="the provider the address is for, when it is not the main one")
    p.add_argument("--clear", action="store_true", help="remove the saved address")

    p = parser("price", "show or set the main model's price, in US dollars per million tokens", cmd_price)
    p.add_argument("prices", nargs="*", help="the price in, then the price out")
    p.add_argument("--clear", action="store_true", help="remove the saved price")

    p = parser("copies", "show or set whether the hooks keep each prompt and reply", cmd_copies)
    p.add_argument("value", nargs="?", help="on or off")
    p.add_argument("--clear", action="store_true", help="remove the saved choice, so the default (on) applies")

    p = parser("key", "save a provider's key in this computer's keychain, typed at a hidden prompt", cmd_key)
    p.add_argument("provider", nargs="?", help="the provider the key is for; the main one when left out")
    p.add_argument("--remove", action="store_true", help="remove the saved key from the keychain")
