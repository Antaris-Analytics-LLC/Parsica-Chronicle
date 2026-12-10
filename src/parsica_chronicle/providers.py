"""The providers the background work can call, and what each one needs from the settings.

A provider is an API a person names in CHRONICLE_PROVIDER, or in front of a fallback model. Each is reached in
one of three ways, its wire:

    anthropic   Anthropic's Messages API, through Anthropic's SDK
    bedrock     Amazon Bedrock's model call API (bedrock-runtime), through Anthropic's SDK and its Bedrock client
    mantle      Anthropic's Messages API on Amazon Bedrock (bedrock-mantle), through the SDK's Mantle client
    responses   OpenAI's Responses API, through OpenAI's SDK
    chat        the chat completions format many servers speak, through OpenAI's SDK pointed at their address

Every row was checked against the provider's own documentation when it was written: its address, the name of
its key variable, and which of the calls it takes. A provider that is not listed can still be used when it
speaks the chat completions format: name it custom and give its address.

Anthropic and OpenAI have default models here: each provider's small model first, then fallbacks that cost
more for each call, a newer model before an older one, and the cheaper before the dearer where they are close.
Every other provider has none, so CHRONICLE_MODEL has to name it.
"""

from __future__ import annotations

from dataclasses import dataclass

LEFT_TO_MODEL = "default"       # CHRONICLE_EFFORT=default: no effort is sent, and the model uses its own
ANTHROPIC_EFFORTS = ("low", "medium", "high", "xhigh", "max")
OPENAI_EFFORTS = ("none", "minimal") + ANTHROPIC_EFFORTS      # the values OpenAI's SDK lists


@dataclass(frozen=True)
class Provider:
    name: str                               # the word a person sets
    title: str                              # as a message and docs/background-details.md name it
    wire: str                               # anthropic, bedrock, mantle, responses or chat
    key_var: str                            # its keys: this variable, and this variable with _<LABEL> after it
    key_required: bool = True               # False: it answers without a key, as a server on this machine does
    without_key: str = ""                   # what it signs in with when no key is set, when that is something
    standin: str = "none"                   # the label of the stand-in key a provider with no key set is given
    base_url: str | None = None             # its address, where every account shares one
    base_url_required: bool = False         # the address differs by account or machine, so it has to be given
    model: str | None = None                # the model called when CHRONICLE_MODEL names none; None: name one
    fallback_models: tuple[str, ...] = ()   # the models tried after it when CHRONICLE_FALLBACK_MODELS is unset
    efforts: tuple[str, ...] = OPENAI_EFFORTS
    effort: str = LEFT_TO_MODEL             # the effort sent when CHRONICLE_EFFORT is unset

    @property
    def sdk(self) -> str:
        """The package that reaches it."""
        return "anthropic" if self.wire in ("anthropic", "bedrock", "mantle") else "openai"

    @property
    def extra(self) -> str:
        """The extra of Chronicle's that brings what reaches it (pyproject.toml): its SDK's own. Amazon Bedrock has
        one of its own, which brings AWS's library beside the SDK, for signing in with AWS's own credentials."""
        return "bedrock" if self.wire in ("bedrock", "mantle") else self.sdk

    @property
    def base_url_var(self) -> str:
        """The setting that gives, or replaces, its address. A dash in its name is an underscore here."""
        return f"CHRONICLE_{self.name.upper().replace('-', '_')}_BASE_URL"


PROVIDERS: dict[str, Provider] = {provider.name: provider for provider in (
    # The small model first, then the fallbacks a refusal or a failure moves on to, in order. A fallback costs
    # more for each call than the primary.
    Provider("anthropic", "Anthropic", "anthropic", "ANTHROPIC_API_KEY",
             model="claude-haiku-5-5", fallback_models=("claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6"),
             efforts=ANTHROPIC_EFFORTS, effort="low"),
    # gpt-6.1-terra before gpt-6.2-sol: it costs a little less.
    Provider("openai", "OpenAI", "responses", "OPENAI_API_KEY",
             model="gpt-6-luna", fallback_models=("gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.1-sol"), effort="low"),
    # The model is the name of a deployment, and the address is the resource's own:
    # https://YOUR-RESOURCE-NAME.openai.azure.com/openai/v1/
    Provider("azure", "Azure OpenAI", "responses", "AZURE_OPENAI_API_KEY", base_url_required=True),
    # Anthropic's models on Amazon Bedrock, named as Bedrock names them: anthropic.claude-haiku-5-5, or an inference
    # profile's id such as us.anthropic.claude-sonnet-5-5 or global.anthropic.claude-fable-5-2. A Bedrock API key
    # is used when one is set; with none, each request is signed with AWS's own credentials (an instance role, a
    # profile, or AWS's variables), which needs boto3. The region is AWS's own setting, AWS_REGION. The model call
    # API serves every Claude model on Bedrock; the Messages API serves those Anthropic lists for it.
    Provider("bedrock", "Amazon Bedrock", "bedrock", "AWS_BEARER_TOKEN_BEDROCK", key_required=False,
             without_key="AWS's own credentials", standin="aws", efforts=ANTHROPIC_EFFORTS, effort="low"),
    Provider("bedrock-mantle", "Amazon Bedrock, Messages API", "mantle", "AWS_BEARER_TOKEN_BEDROCK",
             key_required=False, without_key="AWS's own credentials", standin="aws", efforts=ANTHROPIC_EFFORTS,
             effort="low"),
    Provider("google", "Google Gemini", "chat", "GEMINI_API_KEY",
             base_url="https://generativelanguage.googleapis.com/v1beta/openai/"),
    Provider("openrouter", "OpenRouter", "chat", "OPENROUTER_API_KEY", base_url="https://openrouter.ai/api/v1"),
    Provider("groq", "Groq", "chat", "GROQ_API_KEY", base_url="https://api.groq.com/openai/v1"),
    # A server on this machine by default. Its key is only for Ollama's own cloud.
    Provider("ollama", "Ollama", "chat", "OLLAMA_API_KEY", key_required=False,
             base_url="http://localhost:11434/v1/"),
    Provider("custom", "a server that speaks OpenAI's chat format", "chat", "CHRONICLE_API_KEY",
             key_required=False, base_url_required=True),
)}

NAMES = tuple(PROVIDERS)
