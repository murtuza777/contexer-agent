"""Asking a provider what it offers: its models, whether a key works, whether a model answers.

``contexer setup`` and ``contexer models`` use these so a user picks a model
that exists, with a key that works, before any run depends on them.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from contexer.llm.catalog import ProviderSpec, is_azure, normalize_endpoint

ANTHROPIC_VERSION = "2023-06-01"
# Seconds one request to a provider may take, unless the caller cannot wait that long (`contexer doctor`).
REQUEST_TIMEOUT = 30.0


class DiscoveryError(Exception):
    """The provider could not be reached, or refused the key."""


class ProviderUnreachable(DiscoveryError):
    """No answer came back at all (a dropped connection, a timeout, no network): asking again may work."""


@dataclass
class ModelInfo:
    id: str
    context: int | None = None
    free: bool | None = None
    tools: bool | None = None
    created: int | None = None
    # Azure only: the model a deployment serves. There ``id`` is the deployment's name, which is what a request names.
    base: str | None = None
    # The provider's whole row. `llm/capabilities.py` reads the prices and the other parameters from it.
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)


def _headers(spec: ProviderSpec, api_key: str | None) -> dict[str, str]:
    if not api_key:
        return {}
    if spec.protocol == "anthropic":
        return {"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION}
    return {"Authorization": f"Bearer {api_key}"}


def _get(
    url: str, spec: ProviderSpec, api_key: str | None, transport: httpx.BaseTransport | None, timeout: float = REQUEST_TIMEOUT
) -> Any:
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            response = client.get(url, headers=_headers(spec, api_key))
    except (httpx.HTTPError, httpx.InvalidURL) as exc:  # InvalidURL is not an HTTPError: a malformed address
        raise ProviderUnreachable(f"could not reach {spec.label} at {url}: {exc}") from exc
    if response.status_code in (401, 403):
        raise DiscoveryError(f"{spec.label} rejected the key (HTTP {response.status_code}). Check it at {spec.keys_url or url}.")
    if response.status_code >= 400:
        detail = response.text.strip().replace(api_key or "\0", "••••")[:200]
        raise DiscoveryError(f"{spec.label} answered HTTP {response.status_code} for {url}: {detail}")
    try:
        return response.json()
    except ValueError as exc:
        raise DiscoveryError(f"{spec.label} did not answer with JSON at {url}") from exc


def list_models(
    spec: ProviderSpec,
    api_key: str | None = None,
    base_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = REQUEST_TIMEOUT,
) -> list[ModelInfo]:
    """The provider's models, newest first when it says when they were created.

    On Azure these are the resource's deployments (:func:`_azure_deployments`), and the list is empty when
    Azure will not name them: its ``/models`` is every model Azure sells, image and speech models first,
    and a request needs the name of a deployment.
    """
    if spec.cli:
        from contexer.llm import agent_cli

        return [ModelInfo(id=name) for name in agent_cli.MODELS]  # the CLI's own names; it has no list to ask for
    root = (base_url or spec.endpoint()).rstrip("/")
    if not root:
        raise DiscoveryError(f"{spec.label} needs a base URL")
    if is_azure(root):
        root = normalize_endpoint(root)
        try:
            return _azure_deployments(root, spec, api_key, transport, timeout)
        except ProviderUnreachable:
            raise  # a dropped connection is not "this resource names no deployments"
        except DiscoveryError:
            _get(f"{root}/models", spec, api_key, transport, timeout)  # still says whether the key is good
            return []
    return _newest_first(_get(f"{root}/models", spec, api_key, transport, timeout))


# The newest API version that lists deployments with only the resource's key. Seen to answer on
# services.ai.azure.com, openai.azure.com and cognitiveservices.azure.com on 2026-12-03; the versions after
# it answer 404, and the other list of deployments is Azure's management API, which needs a login.
AZURE_DEPLOYMENTS_API = "2023-03-15-preview"


def _azure_deployments(
    root: str, spec: ProviderSpec, api_key: str | None, transport: httpx.BaseTransport | None, timeout: float = REQUEST_TIMEOUT
) -> list[ModelInfo]:
    """The deployments of the Azure resource whose OpenAI-compatible root is ``root`` (``.../openai/v1``)."""
    resource = root[: -len("/v1")]
    models = _newest_first(_get(f"{resource}/deployments?api-version={AZURE_DEPLOYMENTS_API}", spec, api_key, transport, timeout))
    for model in models:
        model.base = str(model.raw.get("model") or "") or None
    return models


def _newest_first(payload: Any) -> list[ModelInfo]:
    rows = payload.get("data", payload.get("models", [])) if isinstance(payload, dict) else payload
    models = [_model_info(row) for row in rows or [] if isinstance(row, dict) and row.get("id")]
    return sorted(models, key=lambda m: -(m.created or 0))


def check_key(
    spec: ProviderSpec,
    api_key: str | None,
    base_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Raise :class:`DiscoveryError` unless the provider accepts ``api_key`` (local servers need none)."""
    if spec.cli:
        from contexer.llm import agent_cli

        if not agent_cli.installed():
            raise DiscoveryError(agent_cli.INSTALL_HINT)
        return  # whether it is signed in shows at the first real call
    if spec.id == "openrouter":
        # OpenRouter's model list is public, so it cannot tell a good key from a bad one.
        _get(f"{(base_url or spec.base_url).rstrip('/')}/key", spec, api_key, transport)
        return
    list_models(spec, api_key, base_url, transport)


# A small change took about 15 free-model requests in our live runs: drafting, the agent's steps, a repair.
LOW_FREE_REQUESTS = 25


@dataclass
class FreeQuota:
    """OpenRouter's daily allowance of requests to ``:free`` models."""

    used: int
    limit: int
    remaining: int


def is_free_model(model: str) -> bool:
    """An OpenRouter model that counts against the daily free-request limit."""
    return model.endswith(":free") or model == "openrouter/free"


def openrouter_free_quota(
    api_key: str,
    base_url: str = "https://openrouter.ai/api/v1",
    transport: httpx.BaseTransport | None = None,
) -> FreeQuota | None:
    """Free requests left today, or None when OpenRouter does not say or cannot be reached.

    Reading the key's status is not itself a model request.
    """
    try:
        with httpx.Client(timeout=8, transport=transport) as client:
            response = client.get(f"{base_url.rstrip('/')}/key", headers={"Authorization": f"Bearer {api_key}"})
        counts = (response.json().get("data") or {}).get("free_model_daily_requests")
        if not isinstance(counts, dict):
            return None
        return FreeQuota(int(counts["used"]), int(counts["limit"]), int(counts["remaining"]))
    except (httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError):
        return None


async def try_model(provider: Any) -> tuple[bool, str, float]:
    """One tiny real request: (worked, detail, seconds). Proves the model answers before a run needs it."""
    started = time.monotonic()
    try:
        response = await provider.generate("Reply with the single word: ok")
    except Exception as exc:
        return False, str(exc).splitlines()[0][:300], time.monotonic() - started
    answered_by = getattr(response, "model", "") or provider.model
    return True, f"answered by {answered_by}", time.monotonic() - started


def _model_info(row: dict) -> ModelInfo:
    pricing = row.get("pricing") or {}
    free: bool | None = None
    if pricing:
        free = str(pricing.get("prompt")) in ("0", "0.0") and str(pricing.get("completion")) in ("0", "0.0")
    elif str(row.get("id", "")).endswith(":free"):
        free = True
    params = row.get("supported_parameters")
    created = row.get("created", row.get("created_at"))
    return ModelInfo(
        id=str(row["id"]),
        context=row.get("context_length") or row.get("context_window") or row.get("max_context_length"),
        free=free,
        tools=("tools" in params) if isinstance(params, list) else None,
        created=created if isinstance(created, int) else None,
        raw=row,
    )
