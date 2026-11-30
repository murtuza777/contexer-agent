"""How hard an agent's model thinks is a setting (MOD-6): ``[agents] effort`` and ``[agents.<name>] effort``.

No test here reaches a provider. What a model "would send" is read from the request it builds.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from contexer.cli import doctor_cli
from contexer.cli.run_cli import crew_models
from contexer.cli.test_cli import build_model
from contexer.config.project import CREW_AGENTS, ProjectConfigError, load_project_config
from contexer.config.settings import ContexerConfig
from contexer.llm import capabilities
from contexer.llm.capabilities import model_capabilities
from contexer.llm.catalog import PROVIDERS
from contexer.llm.chat import chat_model, effort_of
from contexer.llm.discovery import ModelInfo

AZURE_ENDPOINT = "https://my-resource.services.ai.azure.com/openai/v1"
_REPLY = {
    "id": "x",
    "object": "chat.completion",
    "model": "m",
    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}


def _project(tmp_path: Path, text: str) -> Path:
    (tmp_path / "contexer.toml").write_text(text, encoding="utf-8")
    return tmp_path


def _config(monkeypatch: pytest.MonkeyPatch) -> ContexerConfig:
    """Every provider has a key, and Azure has its endpoint."""
    for spec in PROVIDERS:
        monkeypatch.setenv(spec.key_env, f"key-for-{spec.id}")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", AZURE_ENDPOINT)
    return ContexerConfig(openrouter_api_key="key-for-openrouter", anthropic_api_key="key-for-anthropic", openai_api_key="key-for-openai")


def _recorded() -> tuple[httpx.AsyncClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_REPLY)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


@pytest.fixture
def no_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    """No provider's model list is read: every record comes from what Contexer itself knows."""
    monkeypatch.setattr(capabilities, "_catalogue_row", lambda *_a, **_k: None)


# -- contexer.toml ----------------------------------------------------------------------------------------


def test_effort_is_read_per_agent_and_the_agents_table_gives_the_default(tmp_path: Path) -> None:
    config = load_project_config(_project(tmp_path, '[agents]\neffort = "medium"\n\n[agents.triage]\neffort = "low"\n'))
    assert config.agents.effort_for("triage") == "low"  # the agent's own wins
    assert config.agents.effort_for("reviewer") == "medium"

    only_one = load_project_config(_project(tmp_path, '[agents.challenger]\neffort = "high"\n'))
    assert only_one.agents.effort_for("challenger") == "high" and only_one.agents.effort_for("triage") is None
    assert all(load_project_config(tmp_path / "nowhere").agents.effort_for(name) is None for name in CREW_AGENTS)


@pytest.mark.parametrize("text", ['[agents]\neffort = "max"\n', '[agents.triage]\neffort = "Low"\n', "[agents.triage]\neffort = 2\n"])
def test_a_wrong_effort_is_refused_when_the_project_is_read_and_the_message_names_the_values(tmp_path: Path, text: str) -> None:
    with pytest.raises(ProjectConfigError) as refused:
        load_project_config(_project(tmp_path, text))
    said = str(refused.value)
    assert "effort" in said and all(value in said for value in ("'low'", "'medium'", "'high'"))


# -- which models take it -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "model", "takes"),
    [
        ("openai", "gpt-5", True),
        ("openai", "gpt-5-mini", True),
        ("openai", "gpt-5.2-2025-12-11", True),  # a dated snapshot of a model that takes it
        ("openai", "o4-mini", True),
        ("azure", "gpt-5.1", True),  # a deployment named after its model
        ("azure", "team-deployment", False),  # a name that says nothing
        ("openai", "gpt-4o", False),
        ("openai", "gpt-5-chat-latest", False),
        # From GPT-5.4 on Chat Completions refuses tool calls with an effort, and the agents call tools.
        ("openai", "gpt-5.4", False),
        ("azure", "gpt-5.4-mini", False),
        ("openai", "gpt-6-sol", False),
        ("anthropic", "claude-opus-5-5", True),
        ("anthropic", "claude-sonnet-4-6", True),
        ("anthropic", "claude-haiku-4-5", False),
        ("anthropic", "claude-sonnet-4-5-20250929", False),
        ("groq", "llama-3.3-70b", False),
        ("ollama", "qwen3", False),
    ],
)
def test_which_models_take_an_effort_is_a_rule_on_the_provider_and_the_name(no_catalogue: None, provider: str, model: str, takes: bool) -> None:
    fact = model_capabilities(provider, model, api_key="k", base_url=AZURE_ENDPOINT if provider == "azure" else None).reasoning_effort
    assert fact.value is takes
    assert fact.source == "assumed"  # a rule, never called a measurement


def test_an_openai_name_behind_another_endpoint_is_not_assumed_to_take_it(no_catalogue: None) -> None:
    assert not model_capabilities("openai", "gpt-5", api_key="k", base_url="https://gateway.example/v1").reasoning_effort.value
    assert not model_capabilities("custom", "gpt-5", api_key="k", base_url="https://gateway.example/v1").reasoning_effort.value
    # The custom provider pointed at Azure is Azure, as it is when the model is built.
    assert model_capabilities("custom", "gpt-5", api_key="k", base_url=AZURE_ENDPOINT).reasoning_effort.value


def test_the_rule_for_claude_agrees_with_the_installed_librarys_model_table() -> None:
    from langchain_anthropic.data._profiles import _PROFILES

    for model, profile in _PROFILES.items():
        listed = all(level in (profile.get("reasoning_effort_levels") or []) for level in ("low", "medium", "high"))
        assert model_capabilities("anthropic", model).reasoning_effort.value is listed, model


def test_openrouter_says_which_models_take_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def row(parameters: list[str]) -> Any:
        return lambda *_a, **_k: ModelInfo(id="vendor/m", tools=True, raw={"id": "vendor/m", "supported_parameters": parameters})

    monkeypatch.setattr(capabilities, "_catalogue_row", row(["tools", "reasoning", "include_reasoning"]))
    fact = model_capabilities("openrouter", "vendor/m").reasoning_effort
    assert (fact.value, fact.source) == (True, "catalogue")
    monkeypatch.setattr(capabilities, "_catalogue_row", row(["tools", "max_tokens"]))
    fact = model_capabilities("openrouter", "vendor/m").reasoning_effort
    assert (fact.value, fact.source) == (False, "catalogue")
    monkeypatch.setattr(capabilities, "_catalogue_row", lambda *_a, **_k: None)  # the list could not be read
    assert not model_capabilities("openrouter", "vendor/m").reasoning_effort.value


# -- what a built model would send ----------------------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize(("provider", "url"), [("openai", "https://api.openai.com/v1"), ("azure", AZURE_ENDPOINT)])
async def test_openai_and_azure_are_sent_reasoning_effort(monkeypatch: pytest.MonkeyPatch, provider: str, url: str) -> None:
    client, requests = _recorded()
    model = chat_model(provider, "gpt-5", config=_config(monkeypatch), effort="low", http_async_client=client)
    await model.ainvoke("hello")
    assert str(requests[0].url) == f"{url}/chat/completions"
    assert json.loads(requests[0].content)["reasoning_effort"] == "low"
    assert effort_of(model) == "low"


@pytest.mark.anyio
async def test_openrouter_is_sent_its_reasoning_field_beside_what_it_already_gets(monkeypatch: pytest.MonkeyPatch) -> None:
    client, requests = _recorded()
    model = chat_model("openrouter", "vendor/m", config=_config(monkeypatch), effort="medium", http_async_client=client)
    await model.ainvoke("hello")
    body = json.loads(requests[0].content)
    assert body["reasoning"] == {"effort": "medium"} and "reasoning_effort" not in body
    assert body["provider"] == {"require_parameters": True} and body["session_id"]
    assert effort_of(model) == "medium"


def test_claude_is_sent_the_effort_and_thinking_is_not_switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from langchain_core.messages import HumanMessage

    model: Any = chat_model("anthropic", "claude-opus-5-5", config=_config(monkeypatch), effort="low")
    payload = model._get_request_payload([HumanMessage("Go.")])
    assert payload["output_config"] == {"effort": "low"}
    assert "thinking" not in payload  # only the effort is set: nothing else about the request changes
    assert effort_of(model) == "low"


@pytest.mark.anyio
@pytest.mark.parametrize("provider", ["groq", "mistral", "ollama", "google"])
async def test_a_provider_with_no_known_parameter_is_sent_nothing(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    client, requests = _recorded()
    model = chat_model(provider, "some-model", config=_config(monkeypatch), effort="low", http_async_client=client)
    await model.ainvoke("hello")
    body = json.loads(requests[0].content)
    assert not {"reasoning_effort", "reasoning", "output_config"} & set(body)
    assert effort_of(model) is None


@pytest.mark.parametrize(("provider", "model"), [("openai", "gpt-5"), ("azure", "gpt-5"), ("openrouter", "vendor/m"), ("groq", "llama")])
def test_with_no_setting_the_model_is_the_one_built_today(monkeypatch: pytest.MonkeyPatch, provider: str, model: str) -> None:
    config = _config(monkeypatch)
    plain: Any = chat_model(provider, model, config=config)
    unset: Any = chat_model(provider, model, config=config, effort=None)
    assert effort_of(plain) is None and plain.reasoning_effort is None
    session = {"session_id"}  # OpenRouter: a new id per model object, as before
    assert plain.model_dump(exclude={"extra_body"}) == unset.model_dump(exclude={"extra_body"})
    assert {k: v for k, v in (plain.extra_body or {}).items() if k not in session} == {
        k: v for k, v in (unset.extra_body or {}).items() if k not in session
    }
    assert "reasoning" not in (plain.extra_body or {})


def test_with_no_setting_claude_is_sent_no_output_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from langchain_core.messages import HumanMessage

    model: Any = chat_model("anthropic", "claude-opus-5-5", config=_config(monkeypatch))
    assert model.output_config is None and effort_of(model) is None
    assert "output_config" not in model._get_request_payload([HumanMessage("Go.")])


# -- the gate: only a model known to take it ------------------------------------------------------------------


def test_build_model_sends_the_effort_only_to_a_model_known_to_take_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_catalogue: None) -> None:
    _config(monkeypatch)
    assert effort_of(build_model(tmp_path, "azure", "gpt-5", effort="low")) == "low"
    assert effort_of(build_model(tmp_path, "openai", "gpt-5-mini", effort="high")) == "high"
    assert effort_of(build_model(tmp_path, "anthropic", "claude-opus-5-5", effort="low")) == "low"
    # Asked for and not sent: no error, and nothing in the request.
    assert effort_of(build_model(tmp_path, "azure", "gpt-5.4", effort="low")) is None
    assert effort_of(build_model(tmp_path, "groq", "llama", effort="low")) is None
    assert effort_of(build_model(tmp_path, "anthropic", "claude-haiku-4-5", effort="low")) is None
    assert effort_of(build_model(tmp_path, "azure", "gpt-5")) is None  # not asked for


def test_an_agent_with_an_effort_gets_its_own_model_and_the_others_are_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[tuple[str | None, str | None, dict[str, Any]]] = []

    def fake_build(_project: Path, provider: str | None = None, model: str | None = None, **more: Any) -> Any:
        built.append((provider, model, more))
        return f"model:{provider}:{model}:{more.get('effort')}"

    monkeypatch.setattr("contexer.cli.test_cli.build_model", fake_build)
    project = _project(
        tmp_path,
        '[agents.triage]\neffort = "low"\n\n[agents.reviewer]\nmodel = "small-model"\neffort = "medium"\n\n[agents.planner]\nmodel = "small-model"\n',
    )
    models = crew_models(project, load_project_config(project), default_provider="azure")
    assert set(models) == {"triage", "reviewer", "planner"}
    assert sorted(built, key=str) == sorted(
        [
            (None, None, {"effort": "low"}),  # no model named: the default model, with the effort
            ("azure", "small-model", {"effort": "medium"}),
            ("azure", "small-model", {}),  # no effort: called exactly as before
        ],
        key=str,
    )

    built.clear()
    everyone = _project(tmp_path, '[agents]\neffort = "high"\n\n[agents.triage]\neffort = "low"\n')
    models = crew_models(everyone, load_project_config(everyone), default_provider="azure", agents=("triage", "diagnoser"))
    assert models == {"triage": "model:None:None:low", "diagnoser": "model:None:None:high"}


# -- contexer doctor ------------------------------------------------------------------------------------------


def test_doctor_shows_the_effort_beside_each_agents_model_and_says_when_it_is_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_catalogue: None
) -> None:
    _config(monkeypatch)
    project = _project(
        tmp_path,
        '[compiler]\nprovider = "azure"\nmodel = "gpt-5"\n\n'
        '[agents.triage]\neffort = "low"\n\n'
        '[agents.challenger]\nmodel = "gpt-5.4-mini"\neffort = "low"\n\n'
        '[agents.reviewer]\nprovider = "groq"\nmodel = "llama"\neffort = "high"\n\n'
        '[agents.planner]\nmodel = "gpt-5.1"\n',
    )
    by_area = {f.area: f for f in doctor_cli._agent_findings(project, load_project_config(project))}
    assert set(by_area) == {"Agent triage", "Agent challenger", "Agent reviewer", "Agent planner"}  # only the agents the file names

    triage = by_area["Agent triage"]
    assert triage.status == "ok" and "gpt-5" in triage.detail and "effort low" in triage.detail
    challenger = by_area["Agent challenger"]
    assert challenger.status == "warn" and "gpt-5.4-mini" in challenger.detail and "not sent" in challenger.detail
    assert "Chat Completions" in challenger.detail  # why
    reviewer = by_area["Agent reviewer"]
    assert reviewer.status == "warn" and "llama" in reviewer.detail and "not sent" in reviewer.detail
    planner = by_area["Agent planner"]
    assert planner.status == "ok" and "gpt-5.1" in planner.detail and "effort" not in planner.detail

    assert doctor_cli._agent_findings(tmp_path / "nowhere", load_project_config(tmp_path / "nowhere")) == []
