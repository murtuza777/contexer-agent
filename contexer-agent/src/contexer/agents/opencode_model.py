"""Which model OpenCode builds with.

OpenCode is sent a ``provider/model`` with every message, so one has to be chosen before a run starts.
Contexer used to complete a missing choice with one of OpenCode's own free models. Those answer nothing
when they are called from a program: a run waited the whole 15 minutes of its first turn and said only
that it had timed out, and the person had chosen an Azure deployment for everything else.

So a model is taken from where a person put one, in this order, and there is no default behind them:

1. the model that was named: ``--model``, ``[agent] model`` in contexer.toml, or what ``contexer setup``
   saved (``CONTEXER_AGENT_MODEL``);
2. ``OPENCODE_MODEL_ID``, with ``OPENCODE_MODEL_PROVIDER`` when the model is not one of OpenCode's own;
3. Contexer's own provider and model, when OpenCode knows that provider: one key and one model for the
   whole run. The id is made by ``ProviderSpec.opencode_model``, the rule ``contexer setup`` saves by;
4. with an OpenRouter key, the free model there that was measured to build headless.

With none of these the adapter is not built (:class:`NoCodingModel`), and the command says what to set.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from contexer.config.settings import DEFAULT_OPENROUTER_CODING_MODEL, ContexerConfig, load_config
from contexer.llm.catalog import ProviderSpec, provider_spec

if TYPE_CHECKING:
    from contexer.config.project import CompilerSettings

# Where the model came from: a person named it, the OPENCODE_* variables did, it is Contexer's own
# model, or it is the free model an OpenRouter key allows.
ModelSource = Literal["named", "environment", "contexer", "openrouter-key"]


class NoCodingModel(ValueError):
    """OpenCode has no model to build with: why, and what to set. Nothing was started or spent.

    ``why`` and ``remedy`` are the two parts of a command's own error form (``Not started: why`` /
    ``Next: remedy``). As one text, for a caller that only stops on a ValueError, they are two sentences.
    """

    def __init__(self, why: str, remedy: str) -> None:
        super().__init__(f"{why}. {remedy[:1].upper()}{remedy[1:]}")
        self.why, self.remedy = why, remedy


@dataclass(frozen=True)
class OpenCodeModel:
    provider: str
    model_id: str
    source: ModelSource

    @property
    def name(self) -> str:
        return f"{self.provider}/{self.model_id}"


def choose_opencode_model(
    named: str | None = None,
    config: ContexerConfig | None = None,
    compiler: CompilerSettings | None = None,
) -> OpenCodeModel:
    """The model OpenCode is sent, in the order the module's text gives. Raises :class:`NoCodingModel`.

    ``compiler`` is the project's ``[compiler]``: with it, Contexer's own model is the one this project
    drafts with, as the run's header shows it. Nothing is called and nothing is started here.
    """
    config = config or load_config()
    if named and "/" in named:
        provider, model_id = named.split("/", 1)
        return OpenCodeModel(provider, model_id, "named")
    if named:
        return OpenCodeModel(config.opencode_model_provider, named, "named")
    if config.opencode_model_id:
        return OpenCodeModel(config.opencode_model_provider, config.opencode_model_id, "environment")
    own = _own_model(config, compiler)
    # At an address of its own (a local server, a gateway) it is not the provider OpenCode knows by that name:
    # OpenCode would call the provider's own host, with a key and a model that belong to the other address.
    moved = own[2] if own is not None else ""
    shared = own[0].opencode_model(own[1]) if own is not None and not moved else None
    if shared:
        provider, model_id = shared.split("/", 1)
        return OpenCodeModel(provider, model_id, "contexer")
    if (config.openrouter_api_key or "").strip():
        return OpenCodeModel("openrouter", DEFAULT_OPENROUTER_CODING_MODEL, "openrouter-key")
    what = "OpenCode has no model to build with: none is named, and "
    name_one = "name one with --model provider/model or [agent] model in contexer.toml"
    if own is None:
        raise NoCodingModel(f"{what}Contexer has no model of its own to give it", f"run `contexer setup`, or {name_one}.")
    raise NoCodingModel(
        f"{what}it has no provider for Contexer's own ({own[0].label} · {own[1]}{f' at {moved}' if moved else ''})",
        f"{name_one}, or save one with `contexer setup --agent opencode --agent-model provider/model`.",
    )


def _own_model(config: ContexerConfig, compiler: CompilerSettings | None) -> tuple[ProviderSpec, str, str] | None:
    """The provider and model Contexer itself drafts with, or None when it has none that is ready (no key, no endpoint).

    The third part is the address it is called at when that is not the provider's own ("" when it is, and for a
    provider such as Azure whose address is always the person's).
    """
    from contexer.llm.factory import compiler_provider

    try:
        llm = compiler_provider(config, compiler)
        if llm is None or not llm.model:
            return None
        spec = provider_spec(llm.name)
        called_at = str(getattr(llm, "_base_url", "") or "").rstrip("/")
        elsewhere = bool(spec.base_url and called_at and called_at != spec.base_url.rstrip("/"))
        return spec, llm.model, called_at if elsewhere else ""
    except Exception:  # as `compiler_llm` does: a provider that cannot be built is no provider
        return None
