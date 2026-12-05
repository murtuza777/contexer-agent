"""Chat models that can call tools, for every provider in the catalog.

The agents (``crew/``) need tool calling, which the drafting providers in this
package do not have. This module builds a LangChain chat model from the same
catalog, keys and precedence rules as :mod:`contexer.llm.factory`:

* OpenAI-compatible providers (OpenRouter, OpenAI, Groq, a local Ollama, your
  own gateway...) all use one class, ``ChatOpenAI``, with the provider's base URL;
* Anthropic uses ``ChatAnthropic``.

LangChain is imported only when a model is built, so commands that never run
an agent do not pay for it.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from contexer.config.settings import DEFAULT_OPENROUTER_MODEL, OPENROUTER_FREE_ROUTER, ContexerConfig, load_config
from contexer.llm import discovery
from contexer.llm.base import LLMAuthenticationError, LLMError, sanitize_sensitive_text
from contexer.llm.capabilities import ModelCapabilities, capabilities_of, model_capabilities
from contexer.llm.catalog import ProviderSpec, is_azure, normalize_endpoint, provider_spec

if TYPE_CHECKING:
    import httpx
    from langchain_core.language_models.chat_models import BaseChatModel

# Seconds one model call may take before the client gives up.
DEFAULT_REQUEST_TIMEOUT = 120.0
# The request parameter OpenAI and Azure route related requests to one prompt cache by.
_CACHE_KEY = "prompt_cache_key"
# No key Contexer sends is longer than this. 64 is believed to be OpenAI's limit; it is not in the
# documentation that was read for this, so the key is simply kept short.
_CACHE_KEY_LENGTH = 64


class ToolCallingError(LLMError):
    """The chosen model cannot call tools, so it cannot drive an agent."""


@dataclass(frozen=True)
class ModelChoice:
    """A provider and model, resolved the way :func:`contexer.llm.factory.create_llm_provider` resolves them."""

    spec: ProviderSpec
    model: str
    api_key: str | None
    base_url: str

    @property
    def label(self) -> str:
        return f"{self.spec.id} model '{self.model}'"


def resolve_model(provider: str, model: str | None = None, config: ContexerConfig | None = None) -> ModelChoice:
    """Work out the model, key and endpoint for ``provider``.

    Model precedence: ``model``, then ``CONTEXER_LLM_MODEL`` when ``provider``
    is the one named by ``CONTEXER_LLM_PROVIDER`` (a provider never inherits
    another's model or base URL), then the provider's own variable, then the
    catalog default.
    """
    config = config or load_config()
    spec = provider_spec(provider)  # ValueError for an unknown provider
    paired = spec.id == (config.compiler_provider or "").lower()
    chosen = model or (config.llm_model if paired else None)
    base_override = config.llm_base_url if paired else None
    if spec.id == "openrouter":
        api_key, chosen, base_url = config.openrouter_api_key, chosen or config.openrouter_model, spec.base_url
    elif spec.id == "openai":
        api_key = config.openai_api_key
        chosen = chosen or config.openai_model or spec.default_model
        base_url = base_override or config.openai_base_url or spec.base_url
    elif spec.id == "anthropic":
        api_key, chosen, base_url = config.anthropic_api_key, chosen or config.anthropic_model or spec.default_model, spec.base_url
    else:
        api_key = spec.key() or ("local" if spec.local else None)
        chosen = chosen or spec.default_model
        base_url = normalize_endpoint(base_override) if base_override else spec.endpoint()
        if not base_url and not spec.cli:
            where = f"{spec.base_url_env} or CONTEXER_LLM_BASE_URL" if spec.base_url_env else "CONTEXER_LLM_BASE_URL"
            raise ValueError(f"The '{spec.id}' provider needs a base URL: set {where} or run `contexer setup`.")
    if not chosen:
        raise LLMError(f"No model chosen for {spec.label}: pass one, or run `contexer setup`.")
    if not api_key or not api_key.strip():
        where = f" You can get one at {spec.keys_url}." if spec.keys_url else ""
        raise LLMAuthenticationError(f"{spec.label} API key is missing: set {spec.key_env}.{where}")
    return ModelChoice(spec=spec, model=chosen, api_key=api_key.strip(), base_url=base_url)


def chat_model(
    provider: str,
    model: str | None = None,
    *,
    config: ContexerConfig | None = None,
    max_tokens: int | None = None,
    timeout: float = DEFAULT_REQUEST_TIMEOUT,
    http_async_client: httpx.AsyncClient | None = None,
    effort: str | None = None,
    cache_key: str | None = None,
) -> BaseChatModel:
    """A tool-calling chat model for ``provider``. Building it makes no network call.

    ``http_async_client`` replaces the HTTP client of an OpenAI-compatible
    model; tests use it to replay recorded replies. ``effort`` and ``cache_key``: see :func:`chat_model_from`.
    """
    config = config or load_config()
    choice = resolve_model(provider, model, config)
    return chat_model_from(
        choice,
        config=config,
        max_tokens=max_tokens,
        timeout=timeout,
        http_async_client=http_async_client,
        effort=effort,
        cache_key=cache_key,
    )


def chat_model_from(
    choice: ModelChoice,
    *,
    config: ContexerConfig | None = None,
    max_tokens: int | None = None,
    timeout: float = DEFAULT_REQUEST_TIMEOUT,
    http_async_client: httpx.AsyncClient | None = None,
    effort: str | None = None,
    cache_key: str | None = None,
) -> BaseChatModel:
    """A chat model for exactly this provider, model, key and endpoint (``contexer setup`` has them before they are saved).

    ``cache_key`` (:func:`project_cache_key`) is sent as ``prompt_cache_key`` to OpenAI and Azure, and to
    nobody else. Both cache a prompt by themselves from 1,024 identical leading tokens; the key routes
    the requests that share it to the same cache, so more of them hit it. An agent sends its own, longer
    key with each call (:func:`agent_cache_key`). None sends nothing, and the class is the one built without it.

    ``effort`` (low, medium, high) is how hard a reasoning model thinks, sent under the provider's own
    name: ``reasoning_effort`` to OpenAI and Azure, ``reasoning.effort`` to OpenRouter and
    ``output_config.effort`` to Anthropic. A provider with no known name for it is sent nothing. Whether
    this *model* takes it is not checked here: the caller asks the model's record first
    (``ModelCapabilities.reasoning_effort``), as ``build_model`` does. None changes nothing in the request,
    and the class is the one built without it.

    A model built with an effort or a cache key survives a provider that refuses it: see :func:`_drops_refused`.
    """
    config = config or load_config()
    if choice.spec.cli:
        # The coding agent's own CLI and login answer (`llm/agent_cli.py`). It takes no effort and no cache key.
        from contexer.llm.agent_cli import ClaudeCodeChatModel

        return ClaudeCodeChatModel(model_name=choice.model)
    if choice.spec.protocol == "anthropic":
        # `output_config` and not the class's `effort`: that one also switches adaptive thinking on.
        asked: dict[str, Any] = {"output_config": {"effort": effort}} if effort else {}
        anthropic_cls = _drops_refused(_anthropic_class()) if effort else _anthropic_class()
        # `model` and `max_tokens` are the documented names; the class declares them as aliases.
        return anthropic_cls(
            model=choice.model,  # pyright: ignore[reportCallIssue]
            api_key=choice.api_key,  # type: ignore[arg-type]
            max_tokens=max_tokens or 8192,  # pyright: ignore[reportCallIssue]
            timeout=timeout,
            max_retries=2,
            **asked,
        )

    native = choice.spec.id in ("openai", "azure") or is_azure(choice.base_url)
    extras: dict[str, Any] = {}
    if effort and native:
        extras["reasoning_effort"] = effort
    keyed = bool(cache_key and native)
    if keyed:
        # langchain-openai has no field for it: `model_kwargs` is merged into the top level of the request body.
        extras["model_kwargs"] = {_CACHE_KEY: cache_key}
    if choice.spec.id == "openrouter":
        headers = {"X-Title": config.openrouter_app_name or "Contexer"}
        if config.openrouter_site_url:
            headers["HTTP-Referer"] = config.openrouter_site_url
        extras["default_headers"] = headers
        # OpenRouter picks a provider per request. Without this it may pick one that drops `tools`.
        body: dict[str, Any] = {"provider": {"require_parameters": True}}
        if choice.model == DEFAULT_OPENROUTER_MODEL:
            # Same fallback as the drafting client: free models come and go.
            body["models"] = [choice.model, OPENROUTER_FREE_ROUTER]
        # One id for every call this model object makes (an agent's run): OpenRouter keeps the calls of a
        # session on the provider that holds their cached prompt.
        body["session_id"] = uuid.uuid4().hex
        if effort:
            body["reasoning"] = {"effort": effort}  # OpenRouter's one name for it, whichever model answers
        extras["extra_body"] = body
    if http_async_client is not None:
        extras["http_async_client"] = http_async_client
    if max_tokens:
        extras["max_tokens"] = max_tokens
    # OpenAI renamed max_tokens to max_completion_tokens, and Azure's models refuse the old name;
    # the other providers still take max_tokens.
    cls = _openai_class(native=native)
    if keyed or (effort and (native or choice.spec.id == "openrouter")):
        cls = _drops_refused(cls)
    return cls(
        model=choice.model,
        api_key=choice.api_key,  # type: ignore[arg-type]
        base_url=choice.base_url,
        timeout=timeout,
        max_retries=2,
        # Every catalog provider speaks Chat Completions; only OpenAI itself has the Responses API.
        use_responses_api=False,
        **extras,
    )


@cache
def _drops_refused(base: Any) -> Any:
    """``base`` (a chat model class) that gives up a parameter the provider refuses: the effort, the cache key.

    Which models take an effort is mostly a rule on their names (``capabilities._takes_effort``), and
    a deployment behind an OpenAI or Azure address may not know ``prompt_cache_key``, so a provider may
    answer 400 to a request that carries one. That call is then repeated without the parameter, and the
    model object does not send it again; :func:`effort_refused` says it happened to the effort. Only a
    bad request whose message names the parameter counts: every other error is raised as it came. A
    provider that refuses both is called a third time: each refusal takes one parameter out, so it ends.
    """
    from pydantic import PrivateAttr

    class DropsRefused(base):
        _effort_refused: str | None = PrivateAttr(default=None)

        def _generate(self, *args: Any, **kwargs: Any) -> Any:
            while True:
                try:
                    return super()._generate(*args, **kwargs)
                except Exception as exc:
                    if not _give_up(self, exc, kwargs):
                        raise

        async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
            while True:
                try:
                    return await super()._agenerate(*args, **kwargs)
                except Exception as exc:
                    if not _give_up(self, exc, kwargs):
                        raise

    DropsRefused.__name__ = DropsRefused.__qualname__ = base.__name__  # errors and traces name the model class
    DropsRefused.__doc__ = base.__doc__
    return DropsRefused


def _give_up(model: Any, exc: BaseException, options: dict[str, Any]) -> bool:
    """Take out of ``model`` what ``exc`` is the provider refusing. False: not a refusal of anything it sends, nothing changed.

    ``options`` are this call's own (an agent's cache key is one): the refused parameter leaves them too,
    so the repeated call does not carry it.
    """
    if getattr(exc, "status_code", None) not in (400, 422):
        return False
    said = str(exc).lower()
    if _CACHE_KEY in said and (cache_key_of(model) or _CACHE_KEY in options):
        model.model_kwargs = {key: value for key, value in model.model_kwargs.items() if key != _CACHE_KEY}
        options.pop(_CACHE_KEY, None)
        return True
    effort = effort_of(model)
    # The name the refusal has to mention: the one this model sends the effort under.
    if getattr(model, "reasoning_effort", None):
        named = "reasoning_effort"
    else:
        named = "reasoning" if isinstance(getattr(model, "extra_body", None), dict) else "effort"
    if not effort or named not in said:
        return False
    if named == "reasoning_effort":
        model.reasoning_effort = None
    elif named == "reasoning":
        model.extra_body = {key: value for key, value in model.extra_body.items() if key != "reasoning"}
    else:
        model.output_config = {key: value for key, value in model.output_config.items() if key != "effort"} or None
    model._effort_refused = effort
    return True


def project_cache_key(project: Path) -> str:
    """The cache key of every model built for ``project``: the same on every run, another for another project.

    It is sent to the provider, so it says nothing of the project: twelve characters of a hash of the
    folder's full path, and no part of the path itself.
    """
    return "contexer-" + hashlib.sha256(str(Path(project).resolve()).encode()).hexdigest()[:12]


def cache_key_of(model: Any) -> str | None:
    """The cache key a built chat model sends with every request, or None when it sends none (any more)."""
    sent = getattr(getattr(model, "bound", model), "model_kwargs", None)
    key = sent.get(_CACHE_KEY) if isinstance(sent, dict) else None
    return key if isinstance(key, str) and key else None


def agent_cache_key(model: Any, agent: str, system_prompt: str) -> str | None:
    """The cache key for the calls ``agent`` makes on ``model``; None when the model sends none.

    The model's key (the project) with the agent's name and eight characters of a hash of its system
    prompt: each agent's requests start with its own prompt and tools, so each gets its own cache route,
    and a new version of a prompt does not share one with the old. Nothing of a run, a step or the time
    is in it. Below about 15 requests a minute per key the provider serves them from one cache; one agent
    calls its model a step at a time, far below that.
    """
    base = cache_key_of(model)
    if base is None:
        return None
    return f"{base}-{agent}"[: _CACHE_KEY_LENGTH - 9] + "-" + hashlib.sha256(system_prompt.encode()).hexdigest()[:8]


# Anthropic caches a request up to a marker, and only where one is set.
_CACHE_MARKER = {"type": "ephemeral"}


@cache
def _anthropic_class() -> Any:
    from langchain_anthropic import ChatAnthropic

    class CachingChatAnthropic(ChatAnthropic):
        """ChatAnthropic that asks for the tools and the system prompt to be cached.

        An agent sends the same tools and system prompt with every call of its run. Marked, the
        second call on reads them from the cache at the cached price. The conversation after them
        is not marked.
        """

        def _get_request_payload(self, input_: Any, *, stop: list[str] | None = None, **kwargs: Any) -> dict:
            payload = super()._get_request_payload(input_, stop=stop, **kwargs)
            tools = payload.get("tools")
            if isinstance(tools, list) and tools and isinstance(tools[-1], dict):
                payload["tools"] = [*tools[:-1], {**tools[-1], "cache_control": _CACHE_MARKER}]
            system = payload.get("system")
            if isinstance(system, str) and system:
                payload["system"] = [{"type": "text", "text": system, "cache_control": _CACHE_MARKER}]
            elif isinstance(system, list) and system and isinstance(system[-1], dict):
                payload["system"] = [*system[:-1], {**system[-1], "cache_control": _CACHE_MARKER}]
            return payload

    return CachingChatAnthropic


@cache
def _openai_class(native: bool) -> Any:
    from langchain_openai import ChatOpenAI

    if native:
        return ChatOpenAI

    class CompatibleChatOpenAI(ChatOpenAI):
        """ChatOpenAI for another provider's OpenAI-compatible endpoint."""

        def _get_request_payload(self, input_: Any, *, stop: list[str] | None = None, **kwargs: Any) -> dict:
            payload = super()._get_request_payload(input_, stop=stop, **kwargs)
            if "max_completion_tokens" in payload:
                payload["max_tokens"] = payload.pop("max_completion_tokens")
            return payload

    return CompatibleChatOpenAI


def supports_tools(
    provider: str,
    model: str,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> bool | None:
    """Whether ``model`` can call tools: True, False, or None when the provider does not say.

    A metadata lookup, never a model request. OpenRouter lists each model's
    supported parameters; every Claude model on Anthropic's API accepts tools;
    a model Contexer has run its agents on, or that ``contexer setup`` measured
    with one tool call, is known too. Otherwise the answer is None and the
    first agent run finds out (see :func:`tool_calling_error`).
    """
    known = model_capabilities(provider, model, api_key=api_key, base_url=base_url, transport=transport).native_tools
    return None if known.source == "assumed" else known.value


def require_tools(provider: str, model: str, **probe: Any) -> ModelCapabilities:
    """The model's capability record. Raises :class:`ToolCallingError` when it is known that ``model`` cannot call tools."""
    record = model_capabilities(provider, model, **probe)
    if record.native_tools.source != "assumed" and not record.native_tools.value:
        label = f"{record.provider} model '{model}'"
        raise ToolCallingError(f"{_cannot_call_tools(label)} ({record.native_tools.origin()})")
    return record


_NO_TOOLS_PHRASES = (
    "support tool use",  # OpenRouter: "No endpoints found that support tool use"
    "does not support tools",  # Ollama
    "does not support function calling",
    "tool calling is not supported",
    "tools is not supported",
    "tool use is not supported",
    "`tools` is not supported",
    "tool_choice is not supported",
)


def tool_calling_error(exc: BaseException, model: Any) -> ToolCallingError | None:
    """A :class:`ToolCallingError` naming the model, if ``exc`` is a provider refusing tools; else None."""
    text = str(exc).lower()
    if any(phrase in text for phrase in _NO_TOOLS_PHRASES):
        return ToolCallingError(_cannot_call_tools(describe_model(model)), original_error=exc if isinstance(exc, Exception) else None)
    return None


def describe_model(model: Any) -> str:
    """``model 'id'`` for a chat model (or a runnable wrapping one), for error messages."""
    inner = getattr(model, "bound", model)
    name = getattr(inner, "model_name", None) or getattr(inner, "model", None)
    return f"model '{name}'" if isinstance(name, str) and name else f"model {type(inner).__name__}"


def model_failed(model: Any, error: str) -> str:
    """What to say when a call to Contexer's own model failed: which model, where it is, what came back, what to type.

    ``ollama model 'llama3' at http://localhost:11434/v1`` when the model was built by ``build_model``
    (its record names the provider); the model alone otherwise. Seen on 0.9.0 with a local model that
    was not running: a run ended "write the goal more concretely" and a test "Could not test:
    Connection error.", and neither said what could not be reached.
    """
    inner = getattr(model, "bound", model)
    address = getattr(inner, "openai_api_base", None) or getattr(inner, "anthropic_api_url", None)
    who = f"{capabilities_of(model).provider} {describe_model(model)}".strip()
    if isinstance(address, str) and address:
        who += f" at {address.rstrip('/')}"
    said = error.strip().rstrip(".") or "no answer"
    return (
        f"Contexer's own model could not be used: {who} failed with \"{said}\". Next: `contexer doctor` says whether "
        "it can be reached, and `contexer setup` chooses another model."
    )


def effort_of(model: Any) -> str | None:
    """The reasoning effort a built chat model sends with every request, or None when it sends none."""
    inner = getattr(model, "bound", model)
    body, output = getattr(inner, "extra_body", None), getattr(inner, "output_config", None)
    reasoning = body.get("reasoning") if isinstance(body, dict) else None
    sent = (
        getattr(inner, "reasoning_effort", None)
        or (reasoning.get("effort") if isinstance(reasoning, dict) else None)
        or (output.get("effort") if isinstance(output, dict) else None)
    )
    return sent if isinstance(sent, str) else None


def effort_refused(model: Any) -> str | None:
    """The effort this chat model was built with and stopped sending because the provider refused it, or None.

    For whoever reports on a run (an agent's transcript): the model went on at the provider's default.
    """
    refused = getattr(getattr(model, "bound", model), "_effort_refused", None)
    return refused if isinstance(refused, str) else None


def uses_free_requests(model: Any) -> bool:
    """Whether calls to this chat model count against OpenRouter's daily free-request limit."""
    inner = getattr(model, "bound", model)
    name = getattr(inner, "model_name", None)
    base = str(getattr(inner, "openai_api_base", "") or "")
    return isinstance(name, str) and "openrouter.ai" in base and discovery.is_free_model(name)


def clean_error(exc: BaseException) -> str:
    """One line of ``exc`` with anything that looks like an API key masked."""
    lines = str(exc).strip().splitlines()
    return sanitize_sensitive_text(lines[0] if lines else type(exc).__name__)[:500]


async def check_tool_calling(model: BaseChatModel) -> str:
    """One real tool call and its result, end to end: returns the model's final text.

    Raises :class:`ToolCallingError` naming the model when it answers without
    calling the tool or the provider refuses tools.
    """
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.tools import tool

    @tool
    def add_numbers(a: int, b: int) -> int:
        """Add two whole numbers and return the sum."""
        return a + b

    messages: list[Any] = [
        HumanMessage("Use the add_numbers tool to add 19 and 23, then tell me the sum in one short sentence.")
    ]
    bound = model.bind_tools([add_numbers])
    try:
        reply = await bound.ainvoke(messages)
    except Exception as exc:
        raise (tool_calling_error(exc, model) or exc) from exc
    calls = reply.tool_calls if isinstance(reply, AIMessage) else []
    if not calls:
        raise ToolCallingError(_cannot_call_tools(describe_model(model)) + " It answered without calling the tool.")
    messages.append(reply)
    for call in calls:
        result = await add_numbers.ainvoke(call["args"])
        messages.append(ToolMessage(content=str(result), tool_call_id=call["id"] or ""))
    final = await bound.ainvoke(messages)
    return str(final.text)


def _cannot_call_tools(label: str) -> str:
    return (
        f"The {label} cannot call tools, which Contexer's agents need. "
        "Choose a model that supports tool calling (`contexer models` marks them)."
    )
