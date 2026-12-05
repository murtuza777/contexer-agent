"""Bring your own key: the provider catalogue, saved settings, discovery, and `contexer setup`."""

import os
import sys
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from contexer.cli import app
from contexer.config.settings import load_config
from contexer.config.user import (
    UserConfigError,
    UserSettings,
    apply_user_settings,
    contexer_home,
    load_credentials,
    load_user_settings,
    save_credential,
    save_user_settings,
)
from contexer.llm.catalog import PROVIDERS, provider_spec
from contexer.llm.discovery import DiscoveryError, ModelInfo, check_key, list_models
from contexer.llm.factory import compiler_provider, create_llm_provider


def test_every_provider_has_a_key_variable_and_an_endpoint_or_asks_for_one() -> None:
    ids = [p.id for p in PROVIDERS]
    assert len(ids) == len(set(ids))
    for spec in PROVIDERS:
        assert spec.key_env.endswith("_API_KEY")
        assert spec.base_url.startswith("http") or spec.base_url_env or spec.cli or spec.id == "custom"
    assert provider_spec("Groq").id == "groq"
    with pytest.raises(ValueError, match="openrouter"):
        provider_spec("nope")


def test_settings_round_trip_and_never_override_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    save_user_settings(UserSettings(provider="groq", model="llama-x", agent="opencode", agent_model="groq/llama-x"))
    save_credential("GROQ_API_KEY", "gsk_saved_key_123456")
    assert load_user_settings().agent_model == "groq/llama-x"
    assert load_credentials() == {"GROQ_API_KEY": "gsk_saved_key_123456"}
    if sys.platform != "win32":
        assert (contexer_home() / "credentials.toml").stat().st_mode & 0o077 == 0

    for name in ("GROQ_API_KEY", "CONTEXER_LLM_PROVIDER", "CONTEXER_LLM_MODEL", "CONTEXER_AGENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CONTEXER_AGENT", "claude-code")  # exported by the user: wins
    apply_user_settings()
    assert os.environ["GROQ_API_KEY"] == "gsk_saved_key_123456"
    assert os.environ["CONTEXER_LLM_PROVIDER"] == "groq"
    assert os.environ["CONTEXER_AGENT"] == "claude-code"


def test_any_catalogue_provider_drafts_with_its_endpoint_and_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "groq")
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "llama-x")
    llm = compiler_provider(load_config())
    assert llm is not None and llm.name == "groq" and llm.model == "llama-x"
    assert llm._base_url == "https://api.groq.com/openai/v1"  # type: ignore[attr-defined]

    # A project that picks another provider must not inherit groq's model id.
    from contexer.config.project import CompilerSettings

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    anthropic = compiler_provider(load_config(), CompilerSettings(provider="anthropic"))
    assert anthropic is not None and anthropic.model == "claude-opus-5-5"


def test_a_local_server_needs_no_key_and_custom_needs_a_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONTEXER_LLM_BASE_URL", raising=False)
    local = create_llm_provider(load_config(), "ollama", "qwen3-coder")
    assert local.validate_configuration()[0]
    with pytest.raises(ValueError, match="base URL"):
        create_llm_provider(load_config(), "custom", "my-model")


def _transport(routes: dict[str, tuple[int, Any]], seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        status, body = routes[request.url.path]
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handler)


def test_list_models_reads_free_tools_and_context_newest_first() -> None:
    rows = [
        {"id": "old/model", "created": 1, "context_length": 8000, "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
        {"id": "new/model:free", "created": 9, "context_length": 262144, "pricing": {"prompt": "0", "completion": "0"},
         "supported_parameters": ["tools", "temperature"]},
    ]
    seen: list[httpx.Request] = []
    found = list_models(provider_spec("openrouter"), "sk-or-x", transport=_transport({"/api/v1/models": (200, {"data": rows})}, seen))
    assert found == [
        ModelInfo(id="new/model:free", context=262144, free=True, tools=True, created=9),
        ModelInfo(id="old/model", context=8000, free=False, tools=None, created=1),
    ]
    assert seen[0].headers["authorization"] == "Bearer sk-or-x"


def test_a_rejected_key_is_named_and_never_echoed() -> None:
    seen: list[httpx.Request] = []
    transport = _transport({"/v1/models": (401, {"error": "invalid x-api-key"})}, seen)
    with pytest.raises(DiscoveryError, match="rejected the key") as info:
        check_key(provider_spec("anthropic"), "sk-ant-secret-value", transport=transport)
    assert "sk-ant-secret-value" not in str(info.value)
    assert seen[0].headers["x-api-key"] == "sk-ant-secret-value"  # Anthropic's own header, not Bearer
    # OpenRouter's model list is public, so its key is checked against /key.
    ok = _transport({"/api/v1/key": (200, {"data": {"is_free_tier": True}})}, seen)
    check_key(provider_spec("openrouter"), "sk-or-good", transport=ok)
    assert seen[-1].url.path == "/api/v1/key"


@pytest.fixture
def offline_provider(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """`contexer setup` against a provider that exists only in this test."""
    from contexer.cli import setup_cli

    state: dict[str, Any] = {"answers": True, "tried": []}
    monkeypatch.setattr(setup_cli, "check_key", lambda spec, key, url: None)
    monkeypatch.setattr(
        setup_cli, "list_models",
        lambda spec, key, url: [ModelInfo(id="llama-x", context=131072, tools=True), ModelInfo(id="llama-y")],
    )

    async def try_model(llm: Any) -> tuple[bool, str, float]:
        state["tried"].append((llm.name, llm.model))
        answers = state["answers"] and llm.model not in state.get("refuses", ())
        return (True, f"answered by {llm.model}", 0.4) if answers else (False, "model not found", 0.2)

    monkeypatch.setattr(setup_cli, "try_model", try_model)
    monkeypatch.setattr(setup_cli.shutil, "which", lambda name: f"/bin/{name}" if name == "opencode" else None)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    return state


def test_setup_saves_the_key_outside_the_project_and_the_models_it_proved(offline_provider: dict[str, Any]) -> None:
    result = CliRunner().invoke(
        app, ["setup", "--provider", "groq", "--key", "gsk_live_secret_987654", "--model", "llama-x", "--yes"]
    )
    assert result.exit_code == 0, result.output
    assert offline_provider["tried"] == [("groq", "llama-x")]  # one real-shaped request before saving
    assert "gsk_live_secret_987654" not in result.output
    settings = load_user_settings()
    assert (settings.provider, settings.model, settings.agent, settings.agent_model) == (
        "groq", "llama-x", "opencode", "groq/llama-x",
    )
    assert load_credentials() == {"GROQ_API_KEY": "gsk_live_secret_987654"}

    shown = CliRunner().invoke(app, ["setup", "--show"])
    assert "groq · llama-x" in shown.output and "gsk_live_secret_987654" not in shown.output


def test_setup_saves_no_model_that_does_not_answer_and_keeps_the_key_the_provider_accepted(offline_provider: dict[str, Any]) -> None:
    offline_provider["answers"] = False
    result = CliRunner().invoke(app, ["setup", "--provider", "groq", "--key", "gsk_x", "--model", "llama-z", "--yes"])
    shown = " ".join(result.output.split())
    assert result.exit_code == 1
    assert "did not answer" in shown and "No model was saved" in shown and "Your key is saved" in shown
    assert load_user_settings().provider is None  # no choice that was not proven
    assert load_credentials() == {"GROQ_API_KEY": "gsk_x"}  # the key is not typed again for the next try


TWO_KEYS = '[keys]\nPROVIDER_ONE_KEY = "first-saved-value"\nPROVIDER_TWO_KEY = "second-saved-value"\n'


def test_a_credentials_file_saved_with_a_byte_order_mark_keeps_its_keys() -> None:
    """Windows PowerShell 5.1 ``Set-Content -Encoding UTF8`` writes the mark. The file read as no keys with no
    message, and the next save wrote it again with only the new key: two saved keys became one."""
    path = contexer_home() / "credentials.toml"
    path.write_text(TWO_KEYS, encoding="utf-8-sig")

    assert sorted(load_credentials()) == ["PROVIDER_ONE_KEY", "PROVIDER_TWO_KEY"]
    save_credential("PROVIDER_THREE_KEY", "third")
    assert sorted(load_credentials()) == ["PROVIDER_ONE_KEY", "PROVIDER_THREE_KEY", "PROVIDER_TWO_KEY"]

    settings = contexer_home() / "config.toml"  # the settings next to it are read the same way
    settings.write_text('[model]\nprovider = "groq"\n', encoding="utf-8-sig")
    assert load_user_settings().provider == "groq"


@pytest.mark.parametrize(
    ("body", "encoding"),
    [
        (TWO_KEYS + "PROVIDER_THREE_KEY = pasted without quotes\n", "utf-8"),
        (TWO_KEYS, "utf-16"),  # what `>` writes in Windows PowerShell 5.1
        ('keys = "not a table"\n', "utf-8"),
    ],
)
def test_a_credentials_file_that_cannot_be_read_is_never_written_over(body: str, encoding: str) -> None:
    path = contexer_home() / "credentials.toml"
    path.write_text(body, encoding=encoding)
    before = path.read_bytes()

    assert load_credentials() == {}  # reading goes on without the keys, as before, and without a traceback
    with pytest.raises(UserConfigError) as info:
        save_credential("PROVIDER_FOUR_KEY", "fourth")

    assert path.read_bytes() == before, "the saved keys were written over"
    assert str(path) in str(info.value) and "does not write over it" in str(info.value)


def test_setup_says_which_file_it_cannot_read_before_it_asks_for_anything(offline_provider: dict[str, Any]) -> None:
    path = contexer_home() / "credentials.toml"
    path.write_text(TWO_KEYS + "PROVIDER_THREE_KEY = pasted without quotes\n", encoding="utf-8")
    before = path.read_bytes()

    result = CliRunner().invoke(app, ["setup", "--provider", "groq", "--key", "gsk_live_secret_987654", "--model", "llama-x", "--yes"])

    shown = "".join(result.output.split())  # the terminal wraps the long path wherever it likes
    assert result.exit_code == 1 and "Traceback" not in result.output
    assert "credentials.toml" in shown and "line4" in shown and "doesnotwriteoverit" in shown
    assert path.read_bytes() == before and offline_provider["tried"] == []
    assert "credentials.tomlcannotberead" in "".join(CliRunner().invoke(app, ["setup", "--show"]).output.split())


def test_setup_saves_no_key_the_provider_rejects(offline_provider: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.cli import setup_cli

    def rejected(spec: Any, key: Any, url: Any) -> None:
        raise DiscoveryError("Groq rejected the key (HTTP 401).")

    monkeypatch.setattr(setup_cli, "check_key", rejected)
    result = CliRunner().invoke(app, ["setup", "--provider", "groq", "--key", "gsk_bad", "--model", "llama-x", "--yes"])
    assert result.exit_code == 1 and "rejected the key" in result.output
    assert load_credentials() == {}


def _unreachable(monkeypatch: pytest.MonkeyPatch, drops: int, error: Exception | None = None) -> list[str]:
    """The key check fails ``drops`` times before it answers. Returns the list each try is recorded in."""
    from contexer.cli import setup_cli
    from contexer.llm.discovery import ProviderUnreachable

    tries: list[str] = []

    def check(spec: Any, key: Any, url: Any) -> None:
        tries.append(key)
        if len(tries) <= drops:
            raise error or ProviderUnreachable("could not reach Groq at https://api.groq.com/openai/v1/models: Server disconnected")

    monkeypatch.setattr(setup_cli, "check_key", check)
    monkeypatch.setattr(setup_cli, "RETRY_PAUSE_SECONDS", 0.0)
    return tries


def test_setup_tries_once_more_when_the_provider_cannot_be_reached(
    offline_provider: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One dropped connection at the key step is not the end of setup, and nothing is asked twice (DX-10)."""
    tries = _unreachable(monkeypatch, drops=1)
    # provider, key (hidden), model (suggested), agent
    result = CliRunner().invoke(app, ["setup"], input="groq\ngsk_typed_key_000111\n\nopencode\n")
    assert result.exit_code == 0, result.output
    assert tries == ["gsk_typed_key_000111"] * 2
    assert result.output.count("Paste your Groq API key") == 1 and "Try again" not in result.output
    assert load_user_settings().model == "llama-x"


def test_setup_offers_to_retry_when_the_provider_stays_unreachable(
    offline_provider: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tries = _unreachable(monkeypatch, drops=2)
    # provider, key (hidden), "Try again?" (yes is suggested), model (suggested), agent
    result = CliRunner().invoke(app, ["setup"], input="groq\ngsk_typed_key_000111\n\n\nopencode\n")
    shown = " ".join(result.output.split())
    assert result.exit_code == 0, result.output
    assert "could not reach Groq" in shown and "Try again" in shown
    assert len(tries) == 3 and result.output.count("Paste your Groq API key") == 1
    assert load_credentials() == {"GROQ_API_KEY": "gsk_typed_key_000111"}


def test_setup_stops_when_the_person_does_not_want_to_retry(
    offline_provider: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _unreachable(monkeypatch, drops=99)
    result = CliRunner().invoke(app, ["setup"], input="groq\ngsk_typed_key_000111\nn\n")
    shown = " ".join(result.output.split())
    assert result.exit_code == 1
    assert "Nothing was saved" in shown and "your key was not refused" in shown
    assert load_credentials() == {} and load_user_settings().provider is None


def test_setup_with_yes_exits_when_the_provider_cannot_be_reached(
    offline_provider: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tries = _unreachable(monkeypatch, drops=99)
    result = CliRunner().invoke(app, ["setup", "--provider", "groq", "--key", "gsk_x", "--model", "llama-x", "--yes"])
    assert result.exit_code == 1 and "could not reach Groq" in " ".join(result.output.split())
    assert len(tries) == 2 and "Try again" not in result.output  # one more try, then no question
    assert load_credentials() == {}


def test_setup_does_not_retry_a_key_the_provider_refuses(
    offline_provider: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tries = _unreachable(monkeypatch, drops=99, error=DiscoveryError("Groq rejected the key (HTTP 401)."))
    result = CliRunner().invoke(app, ["setup"], input="groq\ngsk_bad\n")
    assert result.exit_code == 1 and "rejected the key" in result.output
    assert len(tries) == 1 and "Try again" not in result.output
    assert load_credentials() == {}


def test_a_dropped_connection_is_told_apart_from_a_refused_key() -> None:
    from contexer.llm.discovery import ProviderUnreachable

    def drop(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    with pytest.raises(ProviderUnreachable, match="could not reach Groq"):
        check_key(provider_spec("groq"), "gsk_x", transport=httpx.MockTransport(drop))
    with pytest.raises(DiscoveryError, match="rejected the key") as refused:
        check_key(provider_spec("groq"), "gsk_x", transport=httpx.MockTransport(lambda request: httpx.Response(401)))
    assert not isinstance(refused.value, ProviderUnreachable)


def test_azure_does_not_report_no_deployments_when_the_connection_dropped() -> None:
    """A dropped connection while listing deployments is not "you have no deployments" (DX-10)."""
    from contexer.llm.discovery import ProviderUnreachable

    def handler(request: httpx.Request) -> httpx.Response:
        if "/deployments" in request.url.path:
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        return httpx.Response(200, json=AZURE_CATALOGUE)

    with pytest.raises(ProviderUnreachable):
        list_models(provider_spec("azure"), "key", AZURE_RESOURCE, transport=httpx.MockTransport(handler))


def test_setup_asks_when_run_interactively(offline_provider: dict[str, Any]) -> None:
    # provider, key (hidden), model (suggested), agent
    result = CliRunner().invoke(app, ["setup"], input="groq\ngsk_typed_key_000111\n\nopencode\n")
    assert result.exit_code == 0, result.output
    assert "llama-x" in result.output and "Paste your Groq API key" in result.output
    assert load_user_settings().model == "llama-x"


def test_setup_asks_for_another_model_when_the_first_does_not_answer(offline_provider: dict[str, Any]) -> None:
    """Asked interactively, a model that does not answer costs one more question, not the whole setup again."""
    offline_provider["refuses"] = {"llama-y"}
    # provider, key (hidden), a model that fails, a model that answers, agent
    result = CliRunner().invoke(app, ["setup"], input="groq\ngsk_typed_key_000111\nllama-y\nllama-x\nopencode\n")
    assert result.exit_code == 0, result.output
    assert offline_provider["tried"] == [("groq", "llama-y"), ("groq", "llama-x")]
    assert "llama-y did not answer" in result.output
    assert result.output.count("Paste your Groq API key") == 1  # the key is not asked for twice
    assert load_user_settings().model == "llama-x"


AZURE_RESOURCE = "https://my-resource.services.ai.azure.com"
DEPLOYMENTS = {
    "data": [
        {"id": "gpt-5.4", "model": "gpt-5.4-2026-03-05", "status": "succeeded", "created_at": 5},
        {"id": "team-deepseek", "model": "DeepSeek-V4.1-Flash-1017", "status": "succeeded", "created_at": 9},
    ]
}
AZURE_CATALOGUE = {"data": [{"id": "dall-e-3-3.0"}, {"id": "whisper-001"}, {"id": "gpt-5.4-2026-03-05"}]}


def test_azure_lists_your_deployments_not_every_model_azure_sells() -> None:
    """Azure's /models is its whole catalogue (image and speech models first); a request needs a deployment name."""
    seen: list[httpx.Request] = []
    routes = {"/openai/deployments": (200, DEPLOYMENTS), "/openai/v1/models": (200, AZURE_CATALOGUE)}
    for typed in (AZURE_RESOURCE, f"{AZURE_RESOURCE}/openai/v1", f"{AZURE_RESOURCE}/openai/v1/responses"):
        found = list_models(provider_spec("azure"), "az-key", typed, transport=_transport(routes, seen))
        assert [(m.id, m.base) for m in found] == [("team-deepseek", "DeepSeek-V4.1-Flash-1017"), ("gpt-5.4", "gpt-5.4-2026-03-05")]
    assert seen[0].url.path == "/openai/deployments" and seen[0].url.params["api-version"]
    # The custom provider pointed at Azure is Azure here too.
    assert [m.id for m in list_models(provider_spec("custom"), "az-key", AZURE_RESOURCE, transport=_transport(routes, seen))] == [
        "team-deepseek", "gpt-5.4",
    ]


def test_azure_suggests_nothing_when_it_will_not_list_deployments_and_still_checks_the_key() -> None:
    seen: list[httpx.Request] = []
    unlisted = {"/openai/deployments": (404, {"error": "Resource not found"}), "/openai/v1/models": (200, AZURE_CATALOGUE)}
    assert list_models(provider_spec("azure"), "az-key", AZURE_RESOURCE, transport=_transport(unlisted, seen)) == []
    rejected = {"/openai/deployments": (401, {}), "/openai/v1/models": (401, {})}
    with pytest.raises(DiscoveryError, match="rejected the key"):
        check_key(provider_spec("azure"), "az-bad", AZURE_RESOURCE, transport=_transport(rejected, seen))


def test_setup_for_azure_asks_for_the_resource_and_a_deployment(offline_provider: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.cli import setup_cli

    for name in ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    listed: list[str] = []

    def deployments(spec: Any, key: Any, url: str) -> list[ModelInfo]:
        listed.append(url)
        return [ModelInfo(id="gpt-5.4", base="gpt-5.4-2026-03-05")]

    monkeypatch.setattr(setup_cli, "list_models", deployments)
    # the resource as the portal shows it, key (hidden), deployment (suggested), agent
    result = CliRunner().invoke(app, ["setup", "--provider", "azure"], input=f"{AZURE_RESOURCE}\naz-key-000111\n\nopencode\n")
    shown = " ".join(result.output.split())
    assert result.exit_code == 0, result.output
    assert "Azure endpoint" in shown and "OpenAI-compatible" not in shown
    assert "deployments" in shown and "gpt-5.4-2026-03-05" in shown  # each deployment with the model it serves
    assert "Deployment" in shown and "drafts the checks" in shown  # what is asked for, and what it will do
    assert listed == [f"{AZURE_RESOURCE}/openai/v1"]
    settings = load_user_settings()
    assert (settings.model, settings.base_url) == ("gpt-5.4", f"{AZURE_RESOURCE}/openai/v1")
    # One key, one model: OpenCode is offered on the deployment that was just proved (DX-9).
    assert (settings.agent, settings.agent_model) == ("opencode", "azure/gpt-5.4")
    assert "OpenCode has no" not in shown


def test_setup_for_azure_with_no_deployment_says_so_and_takes_a_name(offline_provider: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.cli import setup_cli

    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", AZURE_RESOURCE)  # the endpoint is not asked for when it is set
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(setup_cli, "list_models", lambda spec, key, url: [])
    result = CliRunner().invoke(app, ["setup", "--provider", "azure"], input="az-key-000111\nmy-deployment\nopencode\n")
    shown = " ".join(result.output.split())
    assert result.exit_code == 0, result.output
    assert "Azure endpoint" not in shown and "the name you gave the deployment" in shown
    assert load_user_settings().model == "my-deployment"


def test_models_for_azure_reads_the_endpoint_from_its_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.cli import setup_cli

    asked: list[str] = []
    monkeypatch.delenv("CONTEXER_LLM_PROVIDER", raising=False)
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", AZURE_RESOURCE)
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "az-key")
    monkeypatch.setattr(setup_cli, "list_models", lambda spec, key, url: asked.append(url) or [ModelInfo(id="gpt-5.4", base="gpt-5.4-2026-03-05")])
    result = CliRunner().invoke(app, ["models", "--provider", "azure"])
    assert result.exit_code == 0, result.output
    assert asked == [f"{AZURE_RESOURCE}/openai/v1"]
    assert "gpt-5.4-2026-03-05" in result.output and "deployments" in result.output


def test_run_uses_the_agent_from_setup_unless_the_project_or_a_flag_says_otherwise(monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.cli.run_cli import choose_agent
    from contexer.config.project import AgentSettings

    monkeypatch.setenv("CONTEXER_AGENT", "opencode")
    monkeypatch.setenv("CONTEXER_AGENT_MODEL", "groq/llama-x")
    assert choose_agent(AgentSettings(), None, None) == ("opencode", "groq/llama-x")
    assert choose_agent(AgentSettings(name="codex"), None, None) == ("codex", None)  # the project's choice
    assert choose_agent(AgentSettings(), "claude-code", None) == ("claude-code", None)  # the flag
    monkeypatch.delenv("CONTEXER_AGENT")
    assert choose_agent(AgentSettings(), None, None)[0] == "claude-code"  # nothing chosen anywhere


def test_a_run_gives_opencode_the_model_setup_would_have_saved(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """Issue 181: setup on 0.8.0 saved OpenCode with no model for Azure. A run now works the model out by setup's rule."""
    from rich.console import Console

    from contexer.agents import create_agent
    from contexer.cli import setup_cli
    from contexer.cli.run_cli import choose_agent
    from contexer.config.project import AgentSettings
    from tests.opencode_models import AZURE_ROOT, nothing_chosen, saved_by_setup

    nothing_chosen(monkeypatch, tmp_path)
    _, by_setup = setup_cli._choose_agent(Console(quiet=True), provider_spec("azure"), "gpt-5.4", "opencode", None, True)
    saved_by_setup(provider="azure", model="gpt-5.4", base_url=AZURE_ROOT, agent="opencode")  # the file as 0.8.0 wrote it
    assert load_user_settings().agent_model is None
    at_run_time = create_agent(*choose_agent(AgentSettings(), None, None))
    assert at_run_time.model == by_setup == "azure/gpt-5.4"

    # A provider OpenCode does not know: setup says a model is needed, and what happens without one.
    spoken = Console(record=True, width=200)
    assert setup_cli._choose_agent(spoken, provider_spec("ollama"), "qwen3", "opencode", None, True) == ("opencode", None)
    said = spoken.export_text()
    assert "--agent-model provider/model" in said and "will not start" in said


def test_models_lists_the_providers_you_can_bring_a_key_for() -> None:
    result = CliRunner().invoke(app, ["models", "--providers"])
    assert result.exit_code == 0
    for label in ("OpenRouter", "Anthropic", "Groq", "DeepSeek", "Ollama"):
        assert label in result.output


def test_a_draft_names_the_model_that_wrote_it_and_flags_a_fallback(fake_llm) -> None:
    import io

    from rich.console import Console

    from contexer.cli.gate_cli import print_drafted_by
    from contexer.workflow.criteria import GoalAnalyzer

    analyzer = GoalAnalyzer(llm_provider=fake_llm())  # asks for "fake-model"
    out = io.StringIO()
    analyzer.drafted_by = "fake-model"
    print_drafted_by(Console(file=out, width=200), analyzer)
    assert "Drafted by fake-model" in out.getvalue() and "fell back" not in out.getvalue()

    out = io.StringIO()
    analyzer.drafted_by = "dots-studio/dots-3-note-preview:free"  # what OpenRouter served when the default was busy
    print_drafted_by(Console(file=out, width=200), analyzer)
    assert "Drafted by dots-studio/dots-3-note-preview:free" in out.getvalue()
    assert "fake-model was unavailable" in out.getvalue()


def test_setup_offers_chromium_only_when_it_is_missing(monkeypatch) -> None:
    from rich.console import Console

    from contexer.cli import setup_cli

    calls: list[list[str]] = []
    states = iter([(False, "Chromium is not installed."), (True, "Chromium 140.0")])

    async def status() -> tuple[bool, str]:
        return next(states)

    monkeypatch.setattr("contexer.observer.browser.chromium_status", status)
    monkeypatch.setattr(setup_cli.subprocess, "call", lambda argv: calls.append(argv) or 0)
    monkeypatch.setattr(setup_cli.typer, "confirm", lambda *_a, **_k: True)
    assert setup_cli.ensure_browser(Console(record=True), ask=True)
    assert calls == [[setup_cli.sys.executable, "-m", "playwright", "install", "chromium"]]

    states = iter([(False, "Chromium is not installed.")])
    console = Console(record=True)
    assert not setup_cli.ensure_browser(console, ask=False)  # --yes never downloads 150 MB unasked
    assert "contexer setup --browser" in console.export_text()
    assert len(calls) == 1


def test_a_project_env_beats_saved_settings_but_not_exported_variables(tmp_path, monkeypatch) -> None:
    """`contexer run --dir other-project`: that project's .env wins over what `contexer setup` saved."""
    import os

    from contexer.config import user
    from contexer.config.project import load_project_env

    monkeypatch.setattr(user, "_APPLIED", {})
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("CONTEXER_AGENT", raising=False)
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "exported-model")
    user.save_credential("OPENROUTER_API_KEY", "sk-saved")
    user.save_user_settings(user.UserSettings(provider="openrouter", model="saved-model", agent="opencode"))
    user.apply_user_settings()
    assert os.environ["OPENROUTER_API_KEY"] == "sk-saved"
    assert os.environ["CONTEXER_LLM_MODEL"] == "exported-model"  # setup never overrides an export

    project = tmp_path / "other-project"
    project.mkdir()
    (project / ".env").write_text("OPENROUTER_API_KEY=sk-project\nCONTEXER_LLM_MODEL=project-model\n", encoding="utf-8")
    load_project_env(project)
    assert os.environ["OPENROUTER_API_KEY"] == "sk-project"  # the project's own key wins over the saved one
    assert os.environ["CONTEXER_LLM_MODEL"] == "exported-model"  # an exported variable still wins
    assert os.environ["CONTEXER_AGENT"] == "opencode"  # untouched where the project says nothing
