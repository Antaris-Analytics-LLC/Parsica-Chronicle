"""Configuration, read once at start from environment variables.

Absence is refusal: a missing store path or a missing token stops the service
with a plain message instead of starting with a guess. Nothing here has a
default that points at a real home directory, so a test suite can never write
into one by accident. Nothing here has a default hostname either: a service
that was never told its public address builds its links from each request and
keeps the OAuth door shut.

Nothing here switches the background work on by itself. An API key in the
environment is not consent to spend it: CHRONICLE_PROVIDER has to name the API,
and until it does no job is queued, no model is called and no key is read.

A person sets three things to switch it on: CHRONICLE_PROVIDER, CHRONICLE_MODEL
and that provider's key (providers.py lists the providers). An address is asked
for only where it differs by account or machine. A fallback model may sit on
another provider, written provider=model in CHRONICLE_FALLBACK_MODELS; that
provider's own key is read for it, and no other provider's key is read at all.

Those settings may also be saved with a command, in the store folder's
settings.json (settings.py); the environment wins over a saved setting. A key
saved with the key command lives in the computer's keychain (keychain.py) and
is read only when the settings file records that it was saved there.

One setting stands apart from the background work: CHRONICLE_CONVERSATION_COPIES,
whether the hooks keep each prompt and reply. It is on by default and can be
saved with a command too.

Two settings are about copies of the store (backup.py). CHRONICLE_BACKUPS tells a
service that is not a local one to make a copy a day by itself: rolling, all or
manual, and unset it makes none, as it always has. A local service has its own
choice, made at setup. CHRONICLE_COPY_BEFORE_UPDATE is on unless it says off: the
copy made before newer code changes the store's layout.
"""

from __future__ import annotations

import ipaddress
import os
import re
import urllib.parse
import zoneinfo
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from . import keychain, providers, settings
from .providers import LEFT_TO_MODEL, Provider

MIN_TOKEN_LENGTH = 24

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}

# Which provider the background work calls. With none there is no background work: no job is queued and no
# model is called, whatever keys the environment holds, and each session describes its own writes.
PROVIDERS = ("none",) + providers.NAMES
DEFAULT_PROVIDER = "none"

# With no background work the Anthropic names stand in for the model settings: they are only shown.
_STAND_IN = providers.PROVIDERS["anthropic"]
DEFAULT_MODEL = _STAND_IN.model
DEFAULT_FALLBACK_MODELS = _STAND_IN.fallback_models
DEFAULT_EFFORT = _STAND_IN.effort
EFFORTS = providers.ANTHROPIC_EFFORTS
EFFORT_LEFT_TO_MODEL = LEFT_TO_MODEL    # CHRONICLE_EFFORT=default: no effort is sent, and the model uses its own
DEFAULT_CONCURRENCY = 2
MAX_CONCURRENCY = 16
# A stretch of a session's turns closes at ten turns or when the clipped text of its turns reaches this, whichever
# comes first. The floor is one turn, a prompt and a reply each clipped at 6,000; the ceiling is ten such turns.
DEFAULT_STRETCH_CHARS = 48_000
MIN_STRETCH_CHARS = 12_000
MAX_STRETCH_CHARS = 120_000

# A model's name is kept as it was typed, on every provider, and checked only for what is safe to log and store.
# Names differ too much to do more: o3, a fine-tuned model's id with colons and capitals, a name with a slash, a
# "latest" alias that starts with a tilde.
_MODEL_NAME = re.compile(r"~?[A-Za-z0-9][A-Za-z0-9._:/@+~-]{0,199}")

# A key for a provider that needs none: its SDK still wants a value to send.
NO_KEY = "not-needed"

# A price, in US dollars per million tokens: a plain decimal number, and no more than this.
_PRICE = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6})?")
MAX_PRICE = 100_000.0

# Names that stay on a private network, where plain http is usual.
_LOCAL_SUFFIXES = (".localhost", ".local", ".lan", ".internal", ".home.arpa")


class ConfigError(Exception):
    """Raised when the configuration cannot be read or does not make sense."""


@dataclass(frozen=True)
class ApiKey:
    """One API key of a provider the background work calls. Its label (from the variable
    name) is what /health and the logs show; the value is never printed."""
    label: str
    value: str = field(repr=False)


@dataclass(frozen=True)
class Target:
    """One model to call: a provider, and the model's name on it."""
    provider: str
    model: str


@dataclass(frozen=True)
class Endpoint:
    """One provider as this service reaches it: how it is called, where, with which keys and at which effort."""
    provider: str
    wire: str                           # anthropic, bedrock, mantle, responses or chat (providers.py)
    base_url: str | None                # None: the address the provider's SDK uses by itself
    key_var: str
    keys: tuple[ApiKey, ...] = field(default=(), repr=False)
    effort: str = LEFT_TO_MODEL


@dataclass(frozen=True)
class Config:
    store_path: Path
    tokens: tuple[str, ...] = field(repr=False)
    record_cap: int = 2000
    require_refs_on_verified: bool = False
    host: str | None = None             # the public hostname, when the service was told one
    timezone: str = "UTC"               # of the journal page a person reads in a browser
    provider: str = DEFAULT_PROVIDER    # the provider the background work calls; none means no background work
    model: str = DEFAULT_MODEL
    fallback_models: tuple[str, ...] = DEFAULT_FALLBACK_MODELS   # as named: provider=model when on another provider
    effort: str = DEFAULT_EFFORT
    api_keys: tuple[ApiKey, ...] = field(default=(), repr=False)   # the main provider's
    worker_concurrency: int = DEFAULT_CONCURRENCY
    stretch_chars: int = DEFAULT_STRETCH_CHARS
    endpoints: tuple[Endpoint, ...] = ()    # every provider in the chain, the main one first; none without background work
    price: tuple[float, float] | None = None   # dollars per million tokens in and out, for the main model, when set
    notes: tuple[str, ...] = ()         # what could not be read and is worth saying, such as a keychain that failed
    conversation_copies: bool = True    # whether the hooks keep each prompt and reply; off, they keep neither
    backups: str = "manual"             # the copies a service that is not local makes by itself: rolling, all, manual
    copy_before_update: bool = True     # a copy before newer code changes the store's layout

    @property
    def db_path(self) -> Path:
        return self.store_path / "chronicle.db"

    @property
    def background(self) -> bool:
        """Whether the server does work of its own with a model API: enrichment, checkpoints and ingest."""
        return self.provider != "none"

    @property
    def models(self) -> tuple[str, ...]:
        """The chain a job walks, as each model is named: the primary, then each fallback once."""
        return tuple(dict.fromkeys((self.model,) + self.fallback_models))

    @property
    def _home(self) -> str:
        return self.provider if self.background else _STAND_IN.name

    @property
    def chain(self) -> tuple[Target, ...]:
        """The chain a job walks, each model with its provider: the primary on the main provider, then each
        fallback, which names its provider in front (provider=model) when it sits on another."""
        targets = [Target(self._home, self.model)]
        for name in self.fallback_models:
            provider, named, model = name.partition("=")
            targets.append(Target(provider, model) if named else Target(self._home, name))
        return tuple(dict.fromkeys(targets))

    def label(self, target: Target) -> str:
        """How a model is named in settings, messages and usage rows: its name, with its provider in front
        when that is not the main one."""
        return _label(target, self._home)

    def endpoint(self, provider: str) -> Endpoint | None:
        return next((e for e in self.endpoints if e.provider == provider), None)


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be greater than zero, got {value}")
    return value


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ConfigError(f"{name} must be true or false, got {raw!r}")


def _tokens(env: Mapping[str, str]) -> tuple[str, ...]:
    raw = env.get("CHRONICLE_TOKENS", "")
    parts = [p for p in re.split(r"[\s,]+", raw.strip()) if p]
    if not parts:
        raise ConfigError(
            "CHRONICLE_TOKENS is not set. The service refuses to start without "
            "at least one token; generate one with: python -m parsica_chronicle token"
        )
    for token in parts:
        if len(token) < MIN_TOKEN_LENGTH:
            raise ConfigError(
                f"a token in CHRONICLE_TOKENS is {len(token)} characters long; "
                f"the minimum is {MIN_TOKEN_LENGTH}"
            )
    return tuple(dict.fromkeys(parts))


COPIES_VAR = "CHRONICLE_CONVERSATION_COPIES"


def _copies(env: Mapping[str, str]) -> bool:
    """CHRONICLE_CONVERSATION_COPIES: whether the Claude Code and Codex hooks keep each prompt and reply in the
    store. On unless it is set to off. It is a setting of its own: the background work does not switch it. Left
    empty it counts as unset, so an empty line in an env file never switches the copies off by accident."""
    raw = (env.get(COPIES_VAR) or "").strip().lower()
    if not raw or raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ConfigError(f"{COPIES_VAR} must be on or off, got {raw!r}")


BACKUPS_VAR = "CHRONICLE_BACKUPS"
BACKUPS = settings.LOCAL_BACKUPS            # rolling, all, manual: the same three a local service is asked at setup
COPY_FIRST_VAR = "CHRONICLE_COPY_BEFORE_UPDATE"


def _backups(env: Mapping[str, str]) -> str:
    """CHRONICLE_BACKUPS: the copies of its store a service makes by itself when it is not a local one. Unset, or
    manual, it makes none, as a service always has: a copy is then made only when someone asks."""
    raw = (env.get(BACKUPS_VAR) or "").strip().lower() or "manual"
    if raw not in BACKUPS:
        raise ConfigError(f"{BACKUPS_VAR} must be one of {', '.join(BACKUPS)}, got {raw!r}")
    return raw


def _copy_first(env: Mapping[str, str]) -> bool:
    """CHRONICLE_COPY_BEFORE_UPDATE: whether a copy of the store is made before newer code changes its layout. On
    unless it says off. Left empty it counts as unset."""
    raw = (env.get(COPY_FIRST_VAR) or "").strip().lower()
    if not raw or raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ConfigError(f"{COPY_FIRST_VAR} must be on or off, got {raw!r}")


def _provider(env: Mapping[str, str]) -> str:
    """CHRONICLE_PROVIDER: the provider the background work calls. Unset, or none, there is no background work
    and no model is called, even when a key is in the environment."""
    raw = (env.get("CHRONICLE_PROVIDER") or "").strip().lower() or DEFAULT_PROVIDER
    if raw not in PROVIDERS:
        raise ConfigError(f"CHRONICLE_PROVIDER must be one of {', '.join(PROVIDERS)}, got {raw!r}")
    return raw


def _spec(provider: str) -> Provider:
    """What a provider needs. With no background work Anthropic stands in: its names are only shown."""
    return providers.PROVIDERS.get(provider, _STAND_IN)


def key_variable(provider: str) -> str:
    """The environment variable a provider's keys are read from, for a message that names it."""
    return _spec(provider).key_var


def _label(target: Target, home: str) -> str:
    return target.model if target.provider == home else f"{target.provider}={target.model}"


def _model(name: str, raw: str) -> str:
    """A model's name as it was typed, with the space around it taken off. Whether the provider knows the model
    is for the provider to say (enrich --check asks it); this only refuses what is not safe to log and store."""
    model = raw.strip()
    if not _MODEL_NAME.fullmatch(model):
        raise ConfigError(f"{name} has {raw!r}, which is not a model's name: letters, digits and . _ : / @ + ~ - "
                          "only, starting with a letter, a digit or a tilde")
    return model


def _fallback(part: str, home: str) -> Target:
    """One entry of CHRONICLE_FALLBACK_MODELS: a model on the main provider, or provider=model for one on
    another. No model's name holds an equals sign, so the first one ends the provider's name."""
    name, named, model = part.partition("=")
    if not named:
        return Target(home, _model("CHRONICLE_FALLBACK_MODELS", part))
    name = name.strip().lower()
    if name not in providers.PROVIDERS:
        raise ConfigError(f"CHRONICLE_FALLBACK_MODELS has {part!r}, and {name!r} is not a provider; the providers "
                          f"are {', '.join(providers.NAMES)}")
    return Target(name, _model("CHRONICLE_FALLBACK_MODELS", model))


def _chain(env: Mapping[str, str], provider: str) -> tuple[Target, ...]:
    """The models a job walks: CHRONICLE_MODEL on the main provider, then each of CHRONICLE_FALLBACK_MODELS once,
    in order."""
    spec = _spec(provider)
    raw = env.get("CHRONICLE_MODEL")
    if raw and raw.strip():
        model = _model("CHRONICLE_MODEL", raw)
    elif spec.model is None:
        raise ConfigError(f"CHRONICLE_MODEL is not set. With CHRONICLE_PROVIDER={provider} there is no default "
                          "model; name the model the background work should call")
    else:
        model = spec.model
    raw_fallbacks = env.get("CHRONICLE_FALLBACK_MODELS")
    if raw_fallbacks is None:
        fallbacks = [Target(spec.name, name) for name in spec.fallback_models]
    elif raw_fallbacks.strip().lower() in ("", "none"):
        fallbacks = []
    else:
        fallbacks = [_fallback(part, spec.name) for part in re.split(r"[\s,]+", raw_fallbacks.strip()) if part]
    return tuple(dict.fromkeys([Target(spec.name, model)] + fallbacks))


def _effort(env: Mapping[str, str], provider: str) -> tuple[str, bool]:
    """CHRONICLE_EFFORT: one of the values the main provider takes, or default to send none and leave it to the
    model. Returns the effort for the main provider, and whether the setting gave it."""
    spec = _spec(provider)
    raw = (env.get("CHRONICLE_EFFORT") or "").strip().lower()
    if not raw:
        return spec.effort, False
    efforts = spec.efforts + (LEFT_TO_MODEL,)
    if raw not in efforts:
        raise ConfigError(f"CHRONICLE_EFFORT must be one of {', '.join(efforts)}, got {raw!r}")
    return raw, True


def _api_keys(env: Mapping[str, str], spec: Provider, main: bool, saved_in_keychain: tuple[str, ...],
              read_keychain: bool, notes: list[str]) -> tuple[ApiKey, ...]:
    """A provider's keys, and no other's: its variable is labelled default, and the variable with _<LABEL> after
    it adds more, labelled by name. With none in the environment, the key saved for its variable in the keychain,
    labelled keychain, when the settings file records one. A fallback provider's labels carry its name in front,
    so a usage row says whose key it was. A provider that needs no key and has none gets one stand-in to send;
    on Bedrock the stand-in means AWS's own credentials, and is labelled aws.
    A keychain that cannot be read gives no key and a note that says why."""
    key_var = re.compile(re.escape(spec.key_var) + r"(?:_([A-Z0-9_]{1,40}))?")
    keys: list[ApiKey] = []
    for name in sorted(env):
        match = key_var.fullmatch(name)
        value = (env.get(name) or "").strip()
        if not match or not value:
            continue
        keys.append(ApiKey((match.group(1) or "default").lower(), value))
    keys.sort(key=lambda k: (k.label != "default", k.label))
    if not keys and read_keychain and spec.key_var in saved_in_keychain:
        try:
            value = keychain.get(spec.key_var)
        except keychain.KeychainError as exc:
            notes.append(f"{spec.key_var} was saved in the keychain, but {exc}")
        else:
            if value:
                keys.append(ApiKey("keychain", value))
            else:
                notes.append(f"{spec.key_var} was saved in the keychain, but the keychain no longer holds it")
    if not keys and not spec.key_required:
        keys = [ApiKey(spec.standin, NO_KEY)]
    front = "" if main else spec.name + "/"
    return tuple(ApiKey(front + key.label, key.value) for key in keys)


def _is_local(host: str) -> bool:
    """Whether a host is this machine or stays on a private network: localhost, a name with no dot in it, a
    name under a local suffix, or a loopback, private or link-local address."""
    host = host.lower().rstrip(".")
    if host == "localhost" or "." not in host and ":" not in host or host.endswith(_LOCAL_SUFFIXES):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private or address.is_link_local


def _address(name: str, raw: str, spec: Provider) -> str:
    """An address a provider's API answers at. It has to be https unless it is this machine or stays on a
    private network, so what Chronicle sends is not sent in the clear across the internet by a typo. It may not
    carry a user name, a password, a query or a fragment. No message here shows the address back: a mistyped
    one may hold a password or a key."""
    url = raw.strip()
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        parts.port                          # read here so a port that is no number is refused with the rest
    except ValueError:
        parts = host = None
    if parts is None or parts.scheme not in ("http", "https") or not host:
        raise ConfigError(f"{name} must be an address such as https://api.example.com/v1")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigError(f"{name} must be a plain address, with no user name, password, query or fragment in it")
    if parts.scheme == "http" and not _is_local(host):
        raise ConfigError(f"{name} must start with https unless it is this machine or a private network address")
    if spec.name == "azure" and parts.path in ("", "/"):
        url = url.rstrip("/") + "/openai/v1/"     # the resource's address alone: the API sits under /openai/v1
    return url


def _base_url(env: Mapping[str, str], spec: Provider, main: bool) -> str | None:
    """A provider's address: its own setting, or CHRONICLE_BASE_URL for the main provider, or the one every
    account shares. One that differs by account or machine has to be given."""
    names = [spec.base_url_var] + (["CHRONICLE_BASE_URL"] if main else [])
    for name in names:
        raw = (env.get(name) or "").strip()
        if raw:
            return _address(name, raw, spec)
    if spec.base_url_required:
        raise ConfigError(f"{' or '.join(names)} is not set. {spec.title} has no address of its own here; give "
                          "the address its API answers at")
    return spec.base_url


def _endpoints(env: Mapping[str, str], provider: str, chain: tuple[Target, ...], effort: str, effort_set: bool,
               saved_in_keychain: tuple[str, ...], read_keychain: bool, notes: list[str]) -> tuple[Endpoint, ...]:
    """Every provider in the chain as this service reaches it, the main one first. A fallback's provider is sent
    CHRONICLE_EFFORT when the setting gives a value it takes, and its own default otherwise."""
    out: list[Endpoint] = []
    for name in dict.fromkeys([provider] + [target.provider for target in chain]):
        spec = providers.PROVIDERS[name]
        main = name == provider
        if main or (effort_set and effort in spec.efforts + (LEFT_TO_MODEL,)):
            sent = effort
        else:
            sent = spec.effort
        keys = _api_keys(env, spec, main, saved_in_keychain, read_keychain, notes)
        out.append(Endpoint(provider=name, wire=spec.wire, base_url=_base_url(env, spec, main),
                            key_var=spec.key_var, keys=keys, effort=sent))
    return tuple(out)


def _price(env: Mapping[str, str]) -> tuple[float, float] | None:
    """CHRONICLE_PRICE_IN and CHRONICLE_PRICE_OUT: what the main model costs, in US dollars per million tokens in
    and out, for the usage figures. Both or neither. They win over the prices Chronicle knows by itself."""
    raw = {name: (env.get(name) or "").strip() for name in ("CHRONICLE_PRICE_IN", "CHRONICLE_PRICE_OUT")}
    given = [name for name, value in raw.items() if value]
    if not given:
        return None
    if len(given) == 1:
        missing = "CHRONICLE_PRICE_OUT" if given == ["CHRONICLE_PRICE_IN"] else "CHRONICLE_PRICE_IN"
        raise ConfigError(f"{given[0]} is set and {missing} is not; give both, the price in and the price out")
    prices = []
    for name, value in raw.items():
        if not _PRICE.fullmatch(value) or float(value) > MAX_PRICE:
            raise ConfigError(f"{name} must be a price in US dollars per million tokens, such as 0.25, got {value!r}")
        prices.append(float(value))
    return prices[0], prices[1]


def store_path(env: Mapping[str, str]) -> Path:
    """CHRONICLE_STORE_PATH: the folder that holds the store and its settings. It has no default on purpose. It is
    made when it is not there yet, and it has to be writable."""
    raw_path = env.get("CHRONICLE_STORE_PATH", "").strip()
    if not raw_path:
        raise ConfigError(
            "CHRONICLE_STORE_PATH is not set. It has no default on purpose; "
            "point it at the directory that holds chronicle.db"
        )
    path = Path(raw_path)
    if not path.is_absolute():
        raise ConfigError(f"CHRONICLE_STORE_PATH must be an absolute path, got {raw_path!r}")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"CHRONICLE_STORE_PATH {raw_path!r} cannot be created: {exc}") from exc
    if not os.access(path, os.W_OK):
        raise ConfigError(f"CHRONICLE_STORE_PATH {raw_path!r} is not writable")
    return path


def saved_settings(path: Path) -> dict:
    """The settings saved in the store folder. Raises ConfigError for a settings file it cannot use."""
    try:
        return settings.read(path)
    except settings.SettingsError as exc:
        raise ConfigError(str(exc)) from None


def _concurrency(env: Mapping[str, str]) -> int:
    value = _int(env, "CHRONICLE_WORKER_CONCURRENCY", DEFAULT_CONCURRENCY)
    if value > MAX_CONCURRENCY:
        raise ConfigError(f"CHRONICLE_WORKER_CONCURRENCY is {value}; the most it takes is {MAX_CONCURRENCY}")
    return value


def _stretch_chars(env: Mapping[str, str]) -> int:
    value = _int(env, "CHRONICLE_STRETCH_CHARS", DEFAULT_STRETCH_CHARS)
    if not MIN_STRETCH_CHARS <= value <= MAX_STRETCH_CHARS:
        raise ConfigError(f"CHRONICLE_STRETCH_CHARS is {value}; it takes {MIN_STRETCH_CHARS} to {MAX_STRETCH_CHARS}")
    return value


_HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?(?::[0-9]{1,5})?")


def _host(env: Mapping[str, str]) -> str | None:
    """CHRONICLE_HOST: the public hostname the service is reached at, with a port when it is not 443. There is no
    default. Without it the journal page builds its links from the request and the OAuth door stays shut."""
    raw = (env.get("CHRONICLE_HOST") or "").strip().lower()
    if not raw:
        return None
    if not _HOSTNAME.fullmatch(raw):
        raise ConfigError(f"CHRONICLE_HOST must be a hostname such as journal.example.com, got {raw!r}")
    return raw


def _timezone(env: Mapping[str, str]) -> str:
    """CHRONICLE_TIMEZONE: the IANA time zone of the journal page a person reads in a browser. UTC by default.

    UTC needs no time zone data, so the default works whatever the computer has. Any other zone is looked up in
    the computer's time zone data. Windows has none of its own, and nor has a pared-down container: there the
    tzdata package supplies it, which is why it is one of Chronicle's own packages (pyproject.toml). A computer
    with neither, such as an install made without its packages, is told so."""
    raw = (env.get("CHRONICLE_TIMEZONE") or "").strip() or "UTC"
    if raw.upper() == "UTC":
        return "UTC"
    try:
        zoneinfo.ZoneInfo(raw)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError) as exc:
        if not _has_zone_data():
            raise ConfigError(f"CHRONICLE_TIMEZONE is {raw!r}, and this computer has no time zone data to look it "
                              "up in. Install it with: pip install tzdata. Or leave CHRONICLE_TIMEZONE unset, "
                              "for UTC") from exc
        raise ConfigError(f"CHRONICLE_TIMEZONE must be an IANA time zone such as Europe/Berlin, got {raw!r}") from exc
    return raw


def _has_zone_data() -> bool:
    """Whether this computer has time zone data at all: its own, or the tzdata package's."""
    try:
        zoneinfo.ZoneInfo("Europe/London")
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return False
    return True


def load(env: Mapping[str, str] | None = None, *, need_tokens: bool = True, read_keychain: bool = True,
         saved: Mapping[str, Any] | None = None) -> Config:
    """Read the configuration from *env* (default: the process environment), with the settings saved in the store
    folder added where the environment does not set them.

    The service always needs tokens. Offline commands (import, stats, rebuild)
    pass need_tokens=False: they read the tokens when CHRONICLE_TOKENS is set,
    so the import refuses them as the service does, and get an empty tuple
    instead of an error when it is not.

    A command that is about to save settings passes them as *saved*, to check them before they are written, and
    read_keychain=False, so checking never opens the keychain.
    """
    env = os.environ if env is None else env
    path = store_path(env)
    if saved is None:
        saved = saved_settings(path)
    in_keychain = settings.keychain_names(saved)
    env = settings.effective(env, saved)

    provider = _provider(env)
    chain = _chain(env, provider)
    effort, effort_set = _effort(env, provider)
    notes: list[str] = []
    if env.get("CHRONICLE_INGEST_CAP", "").strip():     # gone with ingest-4: every record the model returns is kept
        notes.append("CHRONICLE_INGEST_CAP is set and no longer read: every record the model returns is written")
    # With no background work no provider is reached, so no address is asked for and no key is read.
    endpoints = (_endpoints(env, provider, chain, effort, effort_set, in_keychain, read_keychain, notes)
                 if provider != "none" else ())
    home = chain[0].provider
    return Config(
        store_path=path,
        tokens=_tokens(env) if need_tokens or env.get("CHRONICLE_TOKENS", "").strip() else (),
        record_cap=_int(env, "CHRONICLE_RECORD_CAP", 2000),
        require_refs_on_verified=_bool(env, "CHRONICLE_REQUIRE_REFS_ON_VERIFIED", False),
        host=_host(env),
        timezone=_timezone(env),
        provider=provider,
        model=chain[0].model,
        fallback_models=tuple(_label(target, home) for target in chain[1:]),
        effort=effort,
        api_keys=endpoints[0].keys if endpoints else (),
        worker_concurrency=_concurrency(env),
        stretch_chars=_stretch_chars(env),
        endpoints=endpoints,
        price=_price(env),
        notes=tuple(notes),
        conversation_copies=_copies(env),
        backups=_backups(env),
        copy_before_update=_copy_first(env),
    )
