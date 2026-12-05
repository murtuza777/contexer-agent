"""What the tests of OpenCode's coding model share: a machine on which nobody has chosen a model yet."""

from __future__ import annotations

from pathlib import Path

import pytest

from contexer.config import user
from contexer.llm.catalog import PROVIDERS

AZURE_ROOT = "https://my-resource.services.ai.azure.com/openai/v1"
# OpenCode's own free model: what Contexer used to fall back to (issue 181). Now only a person names it.
FREE_MODEL = "opencode/nemotron-3.5-lightning-free"

_CHOICES = (
    "CONTEXER_LLM_PROVIDER",
    "CONTEXER_LLM_MODEL",
    "CONTEXER_LLM_BASE_URL",
    "CONTEXER_AGENT",
    "CONTEXER_AGENT_MODEL",
    "OPENCODE_MODEL_PROVIDER",
    "OPENCODE_MODEL_ID",
    "OPENCODE_CONFIG_CONTENT",
    "OPENROUTER_MODEL",
    "OPENAI_MODEL",
    "OPENAI_BASE_URL",
    "ANTHROPIC_MODEL",
    "AZURE_OPENAI_ENDPOINT",
)


def nothing_chosen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No provider, no model, no key and no coding model, wherever the tests run.

    The working folder is moved too: ``load_config`` reads the nearest ``.env``, and a developer's own
    would put a key back.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(user, "_APPLIED", {})
    for name in (*_CHOICES, *(spec.key_env for spec in PROVIDERS)):
        monkeypatch.delenv(name, raising=False)


def saved_by_setup(**settings: str) -> None:
    """``contexer setup`` saved these (``~/.contexer/config.toml``), with an Azure key, and a command has started."""
    user.save_user_settings(user.UserSettings(**settings))
    user.save_credential("AZURE_OPENAI_API_KEY", "az-secret-key")
    user.apply_user_settings()
