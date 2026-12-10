"""Calls to a model API for the worker: one model chain, a key ring for each provider, one price table, and
one transport for each way a provider is reached (providers.py): Anthropic's Messages API, OpenAI's Responses
API, and the chat completions format that many other servers speak.

A job walks the chain: the primary model, then each fallback once. A fallback
may sit on another provider, with that provider's own transport and keys. Any
failure on one model moves on to the next: a refusal (stop_reason "refusal"), a
request the model rejects (400, 404, 413, 422), a rate limit, an overload, a
server error or a dropped connection, output cut at max_tokens, or output that
does not parse or validate. When every model is spent the chain fails with each
model's reason, and says whether a retry could help: not when every model
refused. A key the API rejects (401, 402, 403) is disabled for the life of the
process, named on /health, and the call moves to the next key. A provider with
no key left is passed over; with no key left on any provider in the chain the
worker stops.

Every attempt is reported to the caller (model, key label, tokens, dollars,
outcome), so the worker can keep one row per call. No error text that leaves
this module carries a key: keys are never formatted into messages, and the text
is masked by the credential gate before it is stored.

Tests never reach the network: the worker takes any Transport, and the tests
pass a fake, or give a transport an HTTP client that answers from the test.
Each transport imports its SDK only when it makes a call, so a service that
never names an API never loads its SDK, and need not have it installed.
"""

from __future__ import annotations

import importlib.util
import json
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol, Sequence

from . import extras
from .config import _MODEL_NAME, EFFORT_LEFT_TO_MODEL, NO_KEY, ApiKey, Endpoint
from .gates import mask_credentials
from .providers import PROVIDERS

# US dollars per million tokens, input then output: what a call to each provider's
# own API costs at its standard rate, as its own price page gave it in late 2026.
#
# A table is read only for calls to that provider's own API. The same model costs
# something else through another provider, and a model reached through Azure goes
# by the name of a deployment, which no table can know. A model that is not in its
# provider's table is still called and counted; its dollars show as unknown, unless
# CHRONICLE_PRICE_IN and CHRONICLE_PRICE_OUT give them.
#
# Three providers charge more for a very long prompt: over 100K tokens on Haiku 5.5,
# over 272K on OpenAI's models, over 200K on gemini-3.1-pro-preview. A row is the
# price below that line. The largest call made here, ten mirrored turns, stays well
# under the lowest of them. Google's output price covers the tokens a model spends
# thinking.
PRICES: dict[str, dict[str, tuple[float, float]]] = {
    "anthropic": {
        "claude-fable-5-2": (8.00, 40.00),
        "claude-fable-5-1": (10.00, 50.00),
        "claude-fable-5": (10.00, 50.00),
        "claude-opus-5-5": (4.00, 20.00),
        "claude-opus-5": (5.00, 25.00),
        "claude-opus-4-8": (5.00, 25.00),
        "claude-opus-4-7": (5.00, 25.00),
        "claude-opus-4-6": (5.00, 25.00),
        "claude-sonnet-5-5": (2.00, 10.00),
        "claude-sonnet-5": (2.00, 10.00),
        "claude-sonnet-4-6": (3.00, 15.00),
        "claude-haiku-5-5": (0.10, 0.50),
        "claude-haiku-4-5": (1.00, 5.00),
    },
    "openai": {
        "gpt-6.2-astra": (8.00, 40.00),
        "gpt-6-astra": (10.00, 50.00),
        "gpt-6.2-sol": (2.00, 10.00),
        "gpt-6.1-sol": (2.00, 10.00),
        "gpt-6-sol": (2.00, 10.00),
        "gpt-6.1-terra": (1.00, 5.00),
        "gpt-6-luna": (0.10, 0.50),
        "gpt-5.6-sol": (4.00, 20.00),
        "gpt-5.6-terra": (2.00, 12.00),
        "gpt-5.6-luna": (0.20, 1.20),
        "gpt-5.5": (5.00, 30.00),
        "gpt-5.4": (2.50, 15.00),
        "gpt-5.4-mini": (0.75, 4.50),
        "gpt-5.4-nano": (0.20, 1.25),
        "gpt-5-mini": (0.25, 2.00),
        "gpt-5-nano": (0.05, 0.40),
    },
    "google": {
        "gemini-3.6-flash": (1.50, 7.50),
        "gemini-3.5-flash": (1.50, 9.00),
        "gemini-3.5-flash-lite": (0.30, 2.50),
        "gemini-3.1-pro-preview": (2.00, 12.00),
        "gemini-3.1-flash-lite": (0.25, 1.50),
        "gemini-2.5-flash": (0.30, 2.50),
        "gemini-2.5-flash-lite": (0.10, 0.40),
    },
    "groq": {
        "openai/gpt-oss-120b": (0.15, 0.60),
        "openai/gpt-oss-20b": (0.075, 0.30),
        "openai/gpt-oss-safeguard-20b": (0.075, 0.30),
    },
}
# A dated id of one of Anthropic's models: its name, then a date, as claude-haiku-4-5-20251001 or
# claude-x@20260101. The other providers' models are matched by their exact names only.
_DATED = re.compile(r"(?P<name>.+?)[-@](?P<date>20[0-9]{6})")

# Models that reject the effort setting; it is left off their requests.
NO_EFFORT = frozenset({"claude-haiku-4-5", "claude-sonnet-4-5"})

# One of Anthropic's models as Amazon Bedrock names it: an inference profile's region in front (us., eu., global.)
# when there is one, then anthropic., then the model's own name, then a version (-v1:0) when there is one.
_BEDROCK_NAME = re.compile(r"(?:[a-z]{2,8}\.)?anthropic\.(?P<name>claude-[a-z0-9.-]+?)(?:-v[0-9]+(?::[0-9]+)?)?")


def claude_name(model: str) -> str:
    """The plain name of one of Anthropic's models, however a provider writes it: anthropic.claude-haiku-4-5-20251001-v1:0
    and claude-haiku-4-5-20251001 are both claude-haiku-4-5. Any other name comes back as it is."""
    bedrock = _BEDROCK_NAME.fullmatch(model)
    name = bedrock.group("name") if bedrock else model
    dated = _DATED.fullmatch(name)
    return dated.group("name") if dated else name


def price(model: str, provider: str = "anthropic") -> tuple[float, float] | None:
    """The price row for *model* on *provider*'s own API: its own, or for one of Anthropic's its base name's
    when it is a dated id (claude-x-20260101). Any other name has none, so a newer model is never shown at an
    older one's price, and a provider with no table has none for any model."""
    table = PRICES.get(provider)
    if table is None:
        return None
    if model in table:
        return table[model]
    if provider != "anthropic":
        return None
    dated = _DATED.fullmatch(model)
    return table.get(dated.group("name")) if dated else None


def cost_usd(model: str, input_tokens: int, output_tokens: int, *, rate: tuple[float, float] | None = None,
             provider: str = "anthropic", asked: str | None = None) -> float | None:
    """What a call cost, in US dollars: at *rate* when one is given (the price settings), else at the table's
    price for the model on the provider that was called. None when neither is known.

    *model* is the name the provider answered under, and *asked* the name it was called by. An API may answer
    under a fuller name than the one asked for, a dated edition of the same model; when the table does not have
    the answered name, the price of the name asked for is the one that applies."""
    row = rate or price(model, provider) or (price(asked, provider) if asked else None)
    if row is None:
        return None
    return round((input_tokens * row[0] + output_tokens * row[1]) / 1_000_000, 6)


def clean_error(text: str) -> str:
    """Error text as it may be stored or shown: one line, credentials masked, short."""
    masked, _labels = mask_credentials(" ".join(str(text).split()))
    return masked[:300]


@dataclass(frozen=True)
class Reply:
    """One answer. *thinking_tokens* is how many of its output tokens went to the model's own reasoning, which
    counts against the same limit as the answer; None when the provider did not say."""
    model: str
    text: str
    stop_reason: str
    refusal_category: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int | None = None


# A reply cut at its limit by the model's thinking is asked again, once, with this many times the room.
THINKING_ROOM = 2


def _thinking(usage: Any, details: str, field: str) -> int | None:
    """The reasoning tokens a usage block reports, by its provider's own names; None when it reports none."""
    count = getattr(getattr(usage, details, None), field, None)
    return int(count) if isinstance(count, int) and not isinstance(count, bool) else None


def cut_by_thinking(reply: Reply) -> bool:
    """Whether a reply that stopped at its limit was cut by the model's thinking and not by the length of its
    answer: it holds no answer at all, so nothing else can have used the room, or its provider says thinking took
    at least half of what it wrote. Such a reply says nothing about how much the answer needs: it is asked again
    with more room (ModelChain.run), and never taken as an input that holds too much."""
    if reply.stop_reason != "max_tokens":
        return False
    if not reply.text.strip():
        return True
    return reply.thinking_tokens is not None and reply.thinking_tokens * 2 >= max(reply.output_tokens, 1)


class CallError(Exception):
    """A call that returned no usable reply. kind is transient, key or model."""

    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


def classify_status(status: int) -> str:
    """Which way an HTTP error sends a job: key (disable the key), transient (back off), model (next model)."""
    if status in (401, 402, 403):
        return "key"
    if status in (408, 409, 429) or status >= 500:
        return "transient"
    return "model"


class Transport(Protocol):
    def create(self, *, api_key: str, model: str, effort: str | None, max_tokens: int, system: str,
               user: str, schema: Mapping[str, Any]) -> Reply: ...


def _sent(effort: str | None) -> str | None:
    """The effort a request carries: none when it is left to the model (CHRONICLE_EFFORT=default)."""
    return None if not effort or effort == EFFORT_LEFT_TO_MODEL else effort


class AnthropicTransport:
    """The official SDK, structured output against a JSON schema. One client per key. base_url pins the API's
    address, for a caller that must not follow ANTHROPIC_BASE_URL; left
    out, the SDK picks it, as the service has it. client_options are passed to the SDK's client as they are
    (the tests give it an HTTP client that answers from the test)."""

    def __init__(self, *, timeout: float = 90.0, max_retries: int = 2, base_url: str | None = None,
                 client_options: Mapping[str, Any] | None = None):
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_url = base_url
        self.client_options = dict(client_options or {})
        self._clients: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _client(self, api_key: str):
        import anthropic

        with self._lock:
            client = self._clients.get(api_key)
            if client is None:
                pinned = {"base_url": self.base_url} if self.base_url else {}
                client = anthropic.Anthropic(api_key=api_key, timeout=self.timeout, max_retries=self.max_retries,
                                             **pinned, **self.client_options)
                self._clients[api_key] = client
            return client

    def _kind(self, status: int, message: str) -> str:
        """Which way an HTTP error from this API sends a job."""
        return classify_status(status)

    def create(self, *, api_key: str, model: str, effort: str | None, max_tokens: int, system: str,
               user: str, schema: Mapping[str, Any]) -> Reply:
        import anthropic

        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": dict(schema)}}
        if _sent(effort) and claude_name(model) not in NO_EFFORT:
            output_config["effort"] = effort
        try:
            response = self._client(api_key).messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config=output_config,
            )
        except anthropic.APIStatusError as exc:
            message = clean_error(exc.message)
            raise CallError(self._kind(exc.status_code, message), f"{exc.status_code} {message}",
                            exc.status_code) from None
        except anthropic.APIConnectionError as exc:
            raise CallError("transient", f"{type(exc).__name__}: {clean_error(str(exc))}") from None
        text = "".join(block.text for block in response.content if getattr(block, "type", "") == "text")
        details = getattr(response, "stop_details", None)
        usage = response.usage
        return Reply(
            model=getattr(response, "model", None) or model,
            text=text,
            stop_reason=response.stop_reason or "",
            refusal_category=getattr(details, "category", None) if details else None,
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
            thinking_tokens=_thinking(usage, "output_tokens_details", "thinking_tokens"),
        )


# What a 403 from Amazon Bedrock says when the request's own credentials were refused: an unknown or expired key or
# token, or a bad signature. No model on the same provider would take them either, so the key is set aside. Any
# other 403 from Bedrock says that one model is not open to the account (not approved in its private marketplace, an
# agreement still being made): the job moves on to the next model, and the key stays in use.
_BEDROCK_CREDENTIALS = re.compile(r"(?i)security token|signature|credential|expired|api key|bearer|access key")

def _not_installed(package: str) -> str:
    """What a missing SDK is told as. Each SDK is an extra named after its package (pyproject.toml), so a
    Chronicle that calls no model installs none. The message gives the line that installs the extra from the copy
    of the code Chronicle was installed from, and names no package index: Chronicle is on none (extras.py)."""
    return extras.not_installed(package)


class BedrockTransport(AnthropicTransport):
    """Anthropic's models on Amazon Bedrock, through the Bedrock clients in Anthropic's SDK: the same request as on
    Anthropic's API, sent to Bedrock's model call API (bedrock-runtime), or with mantle to Anthropic's Messages API
    on Bedrock (bedrock-mantle).

    A Bedrock API key is sent as a bearer token. The stand-in key, which a Bedrock provider is given when no key is
    set, means AWS's own credentials: the client signs each request with whatever the machine has (an instance
    role, a profile, or AWS's variables), which needs boto3. The region is AWS's own: AWS_REGION or
    AWS_DEFAULT_REGION, else the profile's. What keeps a call from being signed is said in plain words, as a key
    that cannot be used."""

    def __init__(self, *, mantle: bool = False, **options: Any):
        super().__init__(**options)
        self.mantle = mantle

    @property
    def _api(self) -> str:
        return "Amazon Bedrock's Messages API" if self.mantle else "Amazon Bedrock"

    def _client(self, api_key: str):
        import anthropic

        with self._lock:
            client = self._clients.get(api_key)
            if client is None:
                kind = getattr(anthropic, "AnthropicBedrockMantle" if self.mantle else "AnthropicBedrock", None)
                if kind is None:
                    raise CallError("key", f"the installed anthropic package has no client for {self._api}; "
                                           "upgrade it with pip install -U anthropic")
                given = {} if api_key == NO_KEY else {"api_key": api_key}
                pinned = {"base_url": self.base_url} if self.base_url else {}
                try:
                    client = kind(timeout=self.timeout, max_retries=self.max_retries, **given, **pinned,
                                  **self.client_options)
                except (ValueError, anthropic.AnthropicError) as exc:
                    raise CallError("key", f"{self._api} cannot be reached: {clean_error(str(exc))}") from None
                self._clients[api_key] = client
            return client

    def _kind(self, status: int, message: str) -> str:
        if status == 403 and not _BEDROCK_CREDENTIALS.search(message):
            return "model"
        return classify_status(status)

    def create(self, **request: Any) -> Reply:
        try:
            return super().create(**request)
        except ImportError as exc:
            if (exc.name or "").partition(".")[0] == "anthropic":       # the SDK itself, not AWS's library
                raise CallError("key", f"{self._api}: {_not_installed('anthropic')}") from None
            raise CallError("key", f"signing in to {self._api} with AWS's own credentials needs boto3, which is "
                                   f"not installed ({extras.how('bedrock')}); or set a Bedrock API key") from None
        except RuntimeError as exc:
            if "credentials" not in str(exc):
                raise
            # The SDK's words when AWS's own credentials hold nothing to sign with.
            raise CallError("key", f"{self._api}: AWS's own credentials could not be found ({clean_error(str(exc))});"
                                   " set AWS's variables or a profile, or a Bedrock API key") from None
        except Exception as exc:
            if not type(exc).__module__.startswith("botocore"):
                raise
            raise CallError("key", f"{self._api}: AWS's own credentials could not be used: {type(exc).__name__}: "
                                   f"{clean_error(str(exc))}") from None


# What OpenAI's API calls a request it will not answer for policy reasons, as an error code: the same request
# would be refused again, so it counts as a refusal, never as an error to retry.
_OPENAI_REFUSAL_CODES = ("invalid_prompt", "content_filter")


def _openai_refusal(code: str | None) -> bool:
    code = str(code or "")
    return code in _OPENAI_REFUSAL_CODES or "policy" in code


class OpenAITransport:
    """The official OpenAI SDK and its Responses API, structured output against a strict JSON schema. One
    client per key. The request asks OpenAI not to keep the reply (store is false). base_url pins the API's
    address, as on AnthropicTransport; left out, the SDK picks it. client_options are passed to the SDK's
    client as they are (the tests give it an HTTP client that answers from the test).

    What comes back becomes a Reply the chain reads like any other: a refusal in the answer, an answer held
    back by the content filter, or a request refused under a policy is stop_reason "refusal"; an answer cut at
    max_output_tokens is "max_tokens"."""

    SCHEMA_NAME = "reply"           # the API wants a name for the schema; it is not shown to anyone

    def __init__(self, *, timeout: float = 90.0, max_retries: int = 2, base_url: str | None = None,
                 client_options: Mapping[str, Any] | None = None):
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_url = base_url
        self.client_options = dict(client_options or {})
        self._clients: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _client(self, api_key: str):
        import openai

        with self._lock:
            client = self._clients.get(api_key)
            if client is None:
                pinned = {"base_url": self.base_url} if self.base_url else {}
                client = openai.OpenAI(api_key=api_key, timeout=self.timeout, max_retries=self.max_retries,
                                       **pinned, **self.client_options)
                self._clients[api_key] = client
            return client

    def create(self, *, api_key: str, model: str, effort: str | None, max_tokens: int, system: str,
               user: str, schema: Mapping[str, Any]) -> Reply:
        import openai

        request: dict[str, Any] = {
            "model": model,
            "instructions": system,
            "input": user,
            "max_output_tokens": max_tokens,
            "store": False,
            "text": {"format": {"type": "json_schema", "name": self.SCHEMA_NAME, "schema": dict(schema),
                                "strict": True}},
        }
        if _sent(effort):
            request["reasoning"] = {"effort": effort}
        try:
            response = self._client(api_key).responses.create(**request)
        except openai.APIStatusError as exc:
            if _openai_refusal(getattr(exc, "code", None)):
                return Reply(model=model, text="", stop_reason="refusal", refusal_category=str(exc.code))
            raise CallError(classify_status(exc.status_code), f"{exc.status_code} {clean_error(exc.message)}",
                            exc.status_code) from None
        except openai.APIConnectionError as exc:
            raise CallError("transient", f"{type(exc).__name__}: {clean_error(str(exc))}") from None
        return self._reply(response, model)

    @staticmethod
    def _reply(response: Any, model: str) -> Reply:
        usage = getattr(response, "usage", None)
        spent = {"input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
                 "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
                 "thinking_tokens": _thinking(usage, "output_tokens_details", "reasoning_tokens")}
        answered = getattr(response, "model", None) or model
        texts: list[str] = []
        refused = False
        for item in getattr(response, "output", None) or []:
            if getattr(item, "type", "") != "message":
                continue                                # reasoning items and the like carry no answer
            for part in getattr(item, "content", None) or []:
                if getattr(part, "type", "") == "output_text":
                    texts.append(getattr(part, "text", None) or "")
                elif getattr(part, "type", "") == "refusal":
                    refused = True
        if refused:
            return Reply(model=answered, text="", stop_reason="refusal", **spent)

        status = getattr(response, "status", None) or "completed"
        if status == "incomplete":
            reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
            if reason == "content_filter":
                return Reply(model=answered, text="", stop_reason="refusal", refusal_category="content_filter", **spent)
            if reason == "max_output_tokens":
                return Reply(model=answered, text="".join(texts), stop_reason="max_tokens", **spent)
            raise CallError("model", f"the answer came back incomplete ({reason or 'no reason given'})")
        if status == "failed":
            error = getattr(response, "error", None)
            code = str(getattr(error, "code", None) or "failed")
            if _openai_refusal(code):
                return Reply(model=answered, text="", stop_reason="refusal", refusal_category=code, **spent)
            kind = "transient" if code in ("server_error", "rate_limit_exceeded") else "model"
            raise CallError(kind, f"{code}: {clean_error(str(getattr(error, 'message', None) or 'no message'))}")
        if status != "completed":                       # queued, in_progress, cancelled: not an answer yet
            raise CallError("transient", f"the response came back {status}")
        return Reply(model=answered, text="".join(texts), stop_reason="end_turn", **spent)


_FENCE = re.compile(r"^\s*```[A-Za-z0-9_-]*[ \t]*\n(.*?)\n?[ \t]*```\s*$", re.DOTALL)
_SCHEMA_NOTE = ("\n\nAnswer with one JSON object and nothing else: no words before or after it, and no code fence. "
                "It must match this JSON schema:\n")


def _unfenced(text: str) -> str:
    """An answer without the code fence some models put around JSON they were asked to send bare."""
    match = _FENCE.match(text)
    return match.group(1) if match else text


class ChatTransport:
    """The chat completions format, through OpenAI's SDK pointed at a provider's address: Google's, OpenRouter's,
    Groq's, an Ollama server on this machine, or any server that speaks the format. One client per key.

    Not every server can hold an answer to a JSON schema, and nothing says in advance which can. So a request
    asks for the schema first. A server that rejects that request (400 or 422) is asked again for a plain JSON
    object, and then with no format at all, and the first one that works is remembered for that model. Below
    the schema, the system text carries the schema itself and a code fence around the answer is taken off.
    The caller's validator judges the answer either way.

    What comes back becomes a Reply the chain reads like any other: a refusal in the answer, an answer the
    content filter stopped, or a request refused under a policy is stop_reason "refusal"; an answer cut at
    max_tokens is "max_tokens"."""

    FORMATS = ("json_schema", "json_object", "none")
    SCHEMA_NAME = "reply"           # the format wants a name for the schema; it is not shown to anyone

    def __init__(self, *, base_url: str | None = None, timeout: float = 90.0, max_retries: int = 2,
                 client_options: Mapping[str, Any] | None = None):
        self.base_url = base_url
        self.timeout = timeout
        self.max_retries = max_retries
        self.client_options = dict(client_options or {})
        self._clients: dict[str, Any] = {}
        self._format: dict[str, int] = {}       # by model: the first of FORMATS its server took
        self._lock = threading.Lock()

    def _client(self, api_key: str):
        import openai

        with self._lock:
            client = self._clients.get(api_key)
            if client is None:
                pinned = {"base_url": self.base_url} if self.base_url else {}
                client = openai.OpenAI(api_key=api_key, timeout=self.timeout, max_retries=self.max_retries,
                                       **pinned, **self.client_options)
                self._clients[api_key] = client
            return client

    def _request(self, form: str, *, model: str, effort: str | None, max_tokens: int, system: str, user: str,
                 schema: Mapping[str, Any]) -> dict[str, Any]:
        if form != "json_schema":
            system = system + _SCHEMA_NOTE + json.dumps(dict(schema), ensure_ascii=False)
        request: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": max_tokens,
        }
        if form == "json_schema":
            request["response_format"] = {"type": "json_schema", "json_schema": {
                "name": self.SCHEMA_NAME, "strict": True, "schema": dict(schema)}}
        elif form == "json_object":
            request["response_format"] = {"type": "json_object"}
        if _sent(effort):
            request["reasoning_effort"] = effort
        return request

    def create(self, *, api_key: str, model: str, effort: str | None, max_tokens: int, system: str,
               user: str, schema: Mapping[str, Any]) -> Reply:
        import openai

        with self._lock:
            settled = self._format.get(model)
        level = settled or 0
        while True:
            form = self.FORMATS[level]
            request = self._request(form, model=model, effort=effort, max_tokens=max_tokens, system=system,
                                    user=user, schema=schema)
            try:
                response = self._client(api_key).chat.completions.create(**request)
            except openai.APIStatusError as exc:
                if _openai_refusal(getattr(exc, "code", None)):
                    return Reply(model=model, text="", stop_reason="refusal", refusal_category=str(exc.code))
                if exc.status_code in (400, 422) and settled is None and level + 1 < len(self.FORMATS):
                    level += 1                      # the server may not take this format: ask the plainer way
                    continue
                raise CallError(classify_status(exc.status_code), f"{exc.status_code} {clean_error(exc.message)}",
                                exc.status_code) from None
            except openai.APIConnectionError as exc:
                raise CallError("transient", f"{type(exc).__name__}: {clean_error(str(exc))}") from None
            with self._lock:
                self._format.setdefault(model, level)
            return self._reply(response, model, bare=form != "json_schema")

    @staticmethod
    def _reply(response: Any, model: str, *, bare: bool) -> Reply:
        usage = getattr(response, "usage", None)
        spent = {"input_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
                 "output_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
                 "thinking_tokens": _thinking(usage, "completion_tokens_details", "reasoning_tokens")}
        answered = getattr(response, "model", None) or model
        choices = getattr(response, "choices", None) or []
        if not choices:
            raise CallError("model", "the answer held no choice")
        message = getattr(choices[0], "message", None)
        reason = getattr(choices[0], "finish_reason", None)
        if getattr(message, "refusal", None):
            return Reply(model=answered, text="", stop_reason="refusal", **spent)
        if reason == "content_filter":
            return Reply(model=answered, text="", stop_reason="refusal", refusal_category="content_filter", **spent)
        text = getattr(message, "content", None) or ""
        if reason == "length":
            return Reply(model=answered, text=text, stop_reason="max_tokens", **spent)
        return Reply(model=answered, text=_unfenced(text) if bare else text, stop_reason="end_turn", **spent)


def sdk_missing(provider: str) -> str | None:
    """Why the package that reaches a provider cannot be used here, or None when it can."""
    spec = PROVIDERS.get(provider)
    if spec is None or importlib.util.find_spec(spec.sdk) is not None:
        return None
    return _not_installed(spec.sdk)


def transport_for(endpoint: Endpoint) -> Transport:
    """The transport for a provider as this service reaches it: by its wire, at its address."""
    if endpoint.wire == "anthropic":
        return AnthropicTransport(base_url=endpoint.base_url)
    if endpoint.wire in ("bedrock", "mantle"):
        return BedrockTransport(base_url=endpoint.base_url, mantle=endpoint.wire == "mantle")
    if endpoint.wire == "responses":
        return OpenAITransport(base_url=endpoint.base_url)
    return ChatTransport(base_url=endpoint.base_url)


class KeyRing:
    """The configured keys, taken in turn. A disabled key is skipped until the service restarts."""

    def __init__(self, keys: Sequence[ApiKey]):
        self._keys = list(keys)
        self._disabled: dict[str, str] = {}
        self._next = 0
        self._lock = threading.Lock()

    def take(self) -> ApiKey | None:
        with self._lock:
            for _ in range(len(self._keys)):
                key = self._keys[self._next % len(self._keys)]
                self._next += 1
                if key.label not in self._disabled:
                    return key
            return None

    def disable(self, label: str, reason: str) -> None:
        with self._lock:
            self._disabled.setdefault(label, clean_error(reason))

    @property
    def configured(self) -> int:
        return len(self._keys)

    @property
    def enabled(self) -> int:
        with self._lock:
            return sum(1 for k in self._keys if k.label not in self._disabled)

    def status(self) -> list[dict[str, str]]:
        with self._lock:
            return [{"label": k.label, "state": "disabled" if k.label in self._disabled else "ok",
                     **({"reason": self._disabled[k.label]} if k.label in self._disabled else {})}
                    for k in self._keys]


class NoKeys(Exception):
    """Every configured key is disabled (or none is configured)."""


class InvalidOutput(ValueError):
    """The reply parsed, but is not what the job's schema needs."""


class Oversize(InvalidOutput):
    """The reply parsed and is in shape, but breaks a size limit: the one failure a rewrite on the same model,
    told what was measured, may fix. *measured* holds the numbers for that prompt."""

    def __init__(self, message: str, measured: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.measured = dict(measured or {})


@dataclass(frozen=True)
class Attempt:
    model: str
    outcome: str                 # ok, refused, error
    detail: str | None = None
    key_label: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    thinking_cut: bool = False   # the reply stopped at its limit, and its thinking is what used the room


@dataclass
class Result:
    model: str                   # the model that answered, by the name the settings gave it
    requested_model: str         # the chain's primary when the job ran
    data: dict[str, Any]
    attempts: list[Attempt] = field(default_factory=list)
    # The name its provider gave the model that answered (a snapshot id, say), with the provider in front as model
    # has it; None when the provider gave none, or gave what is not a model's name.
    answered: str | None = None


class ChainFailed(Exception):
    """Every model in the chain refused or failed. The message names each one and why.
    retryable is False only when every model refused: a later try would meet the same refusals."""

    def __init__(self, attempts: Sequence[Attempt]):
        self.attempts = list(attempts)
        self.retryable = any(a.outcome != "refused" for a in self.attempts)
        parts = [f"{a.model} {a.outcome}" + (f" ({a.detail})" if a.detail else "") for a in self.attempts]
        super().__init__("every model failed: " + "; ".join(parts))


class OutOfRoom(Exception):
    """A reply stopped at its max_tokens, for a job that asked to hear of it (ModelChain.run, stop_when_cut): its
    input holds more than one reply can carry, so the next model would most likely run out of room too, and the job
    does better to split its input. *attempts* are the chain's so far. Never raised for a reply that was cut by
    the model's thinking (cut_by_thinking): that says nothing about the input."""

    def __init__(self, attempts: Sequence[Attempt], max_tokens: int):
        self.attempts = list(attempts)
        self.max_tokens = max_tokens
        super().__init__(f"the reply ran out of room at {max_tokens} tokens")


@dataclass(frozen=True)
class Link:
    """One model in a chain, with what reaches it: its provider's transport, its provider's keys, and the
    effort it is sent. label is how attempts, usage rows and messages name it: the model's name, with its
    provider in front when that is not the main one."""
    label: str
    model: str
    transport: Transport
    ring: KeyRing
    effort: str | None = None
    provider: str = "anthropic"
    rate: tuple[float, float] | None = None     # its price from the settings, in dollars per million tokens


def named_by_provider(link: Link, said: str | None) -> str | None:
    """The name a provider gave in its reply for the model that answered, with the provider in front as the link's
    label has it (provider=name, for a model that is not on the main provider). None when it gave none, or gave
    what is not a model's name."""
    name = (said or "").strip()
    if not _MODEL_NAME.fullmatch(name):
        return None
    front = link.label[:-len(link.model)] if link.model and link.label.endswith(link.model) else ""
    return front + name


class ModelChain:
    """The models a job walks. Built from links, each with its own provider's transport and keys; or, on one
    provider, from one transport, one key ring and the models' names."""

    def __init__(self, transport: Transport | None = None, ring: KeyRing | None = None, models: Sequence[str] = (),
                 effort: str | None = None, on_attempt: Callable[[Attempt], None] | None = None, *,
                 links: Sequence[Link] = ()):
        self.links = tuple(links) or tuple(Link(model, model, transport, ring, effort) for model in models)
        if not self.links:
            raise ValueError("the model chain is empty")
        self.models = tuple(link.label for link in self.links)
        self.on_attempt = on_attempt

    def _report(self, attempts: list[Attempt], attempt: Attempt) -> None:
        attempts.append(attempt)
        if self.on_attempt is not None:
            self.on_attempt(attempt)

    def run(self, *, system: str, user: str, schema: Mapping[str, Any], max_tokens: int,
            validate: Callable[[Any], dict[str, Any]],
            rewrite: Callable[[str, Oversize, str], str] | None = None, stop_when_cut: bool = False) -> Result:
        """Walk the chain until one model returns output that validates. A model whose provider has no usable
        key is passed over, so a fallback on another provider can still answer.

        With *rewrite*, a reply that breaks a size limit (Oversize from *validate*) gets one more try on the
        same model: the prompt *rewrite* builds from the first prompt, the measured numbers and the first reply.
        A second break, or any other failure, moves the chain to the next model.

        With *stop_when_cut*, a reply cut at max_tokens raises OutOfRoom at once instead of moving on: the job
        splits its input and asks again (the ingest, mirror.split_stretch).

        A reply cut at max_tokens by the model's thinking (cut_by_thinking) is another matter, with or without
        *stop_when_cut*: the same model is asked once more with THINKING_ROOM times the room. If thinking cuts
        that reply too, the chain moves to the next model. It is never OutOfRoom, so nothing is split on it.

        Raises NoKeys when no provider in the chain has a key left, and ChainFailed when every model that could
        be called refused or failed.
        """
        attempts: list[Attempt] = []
        for link in self.links:
            prompt, rewritten = user, False
            room, widened = max_tokens, False
            while True:
                key = link.ring.take()
                if key is None:
                    break                             # no usable key for this provider: the next model
                try:
                    reply = link.transport.create(api_key=key.value, model=link.model, effort=link.effort,
                                                  max_tokens=room, system=system, user=prompt, schema=schema)
                except CallError as exc:
                    self._report(attempts, Attempt(link.label, "error", clean_error(str(exc)), key.label))
                    if exc.kind == "key":
                        link.ring.disable(key.label, str(exc))
                        continue                      # the same model, the next key
                    break                             # any other failure: the next model
                spent = dict(key_label=key.label, input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
                             cost_usd=cost_usd(reply.model or link.model, reply.input_tokens, reply.output_tokens,
                                               rate=link.rate, provider=link.provider, asked=link.model))
                if reply.stop_reason == "refusal":
                    self._report(attempts, Attempt(link.label, "refused", reply.refusal_category or "no category",
                                                   **spent))
                    break
                if cut_by_thinking(reply):
                    used = ("no answer came" if reply.thinking_tokens is None
                            else f"{reply.thinking_tokens} of its {reply.output_tokens} tokens were thinking")
                    detail = f"output cut at {room} tokens by thinking ({used})"
                    if not widened:
                        self._report(attempts, Attempt(
                            link.label, "error", f"{detail}; one more try with room for {room * THINKING_ROOM}",
                            thinking_cut=True, **spent))
                        room, widened = room * THINKING_ROOM, True
                        continue                      # the same model once more, with more room
                    self._report(attempts, Attempt(link.label, "error", f"{detail}, the second time",
                                                   thinking_cut=True, **spent))
                    break                             # the next model; never a split
                if reply.stop_reason == "max_tokens":
                    self._report(attempts, Attempt(link.label, "error", f"output cut at {room} tokens", **spent))
                    if stop_when_cut:
                        raise OutOfRoom(attempts, room)
                    break
                try:
                    data = validate(json.loads(reply.text))
                except Oversize as exc:
                    if rewrite is not None and not rewritten:
                        self._report(attempts, Attempt(link.label, "error",
                                                       f"over the limits, one rewrite: {clean_error(str(exc))}",
                                                       **spent))
                        prompt, rewritten = rewrite(user, exc, reply.text), True
                        continue                      # the same model once more, told what did not fit
                    self._report(attempts, Attempt(link.label, "error", f"over the limits: {clean_error(str(exc))}",
                                                   **spent))
                    break
                except (ValueError, TypeError) as exc:   # InvalidOutput and JSONDecodeError are ValueErrors
                    self._report(attempts, Attempt(link.label, "error", f"unusable output: {clean_error(str(exc))}",
                                                   **spent))
                    break
                self._report(attempts, Attempt(link.label, "ok", None, **spent))
                return Result(model=link.label, requested_model=self.models[0], data=data, attempts=attempts,
                              answered=named_by_provider(link, reply.model))
        rings = [link.ring for link in self.links]
        if not any(ring.enabled for ring in rings):
            raise NoKeys("every API key is disabled" if any(ring.configured for ring in rings)
                         else "no API key is configured")
        raise ChainFailed(attempts)
