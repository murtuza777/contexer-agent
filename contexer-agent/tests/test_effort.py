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
from contexer.llm.chat import chat_model, effort_of, effort_refused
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
        # No upper version: measured with tools on an Azure gpt-5.4 deployment, and a refusal is survived (below).
        ("openai", "gpt-5.4", True),
        ("openai", "gpt-5.5", True),
        ("azure", "gpt-5.4", True),
        ("azure", "gpt-5.4-mini", True),
        ("openai", "gpt-6-sol", True),
        ("openai", "gpt-5.1-codex", False),  # not a model the agents' API serves
        ("openai", "gpt-5.2-pro", False),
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


# The Claude models that took an effort when the rule was written (langchain-anthropic 1.7.10's table, and
# claude-mythos-5-2 from the newer one CI installs). The rule has to say yes to each of these.
_CLAUDE_KNOWN_TO_TAKE_EFFORT = {
    "claude-opus-4-5", "claude-opus-4-5-20251101", "claude-opus-4-6", "claude-opus-4-7", "claude-opus-4-8", "claude-opus-5",
    "claude-opus-5-5", "claude-sonnet-4-6", "claude-sonnet-5", "claude-sonnet-5-5", "claude-fable-5", "claude-fable-5-1",
    "claude-mythos-5-2",
}  # fmt: skip


def _against_the_table(table: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(models the rule says yes to and the table says no, models the table says yes to and the rule says no)."""
    false_yes, missed = [], []
    for model, profile in table.items():
        listed = all(level in (profile.get("reasoning_effort_levels") or []) for level in ("low", "medium", "high"))
        said = model_capabilities("anthropic", model).reasoning_effort.value
        if said and not listed:
            false_yes.append(model)
        elif listed and not said:
            missed.append(model)
    return false_yes, missed


def test_the_rule_for_claude_never_says_yes_where_the_installed_librarys_table_says_no() -> None:
    """The rule against the model table of whichever langchain-anthropic is installed.

    One direction is held for every model the table knows: a yes from the rule that the table does
    not back is a refused call for a user, so it fails here. The other direction (the table says
    yes, the rule says no) only costs a setting that is left out, and a newer library learns new
    models all the time: it fails only for the models that existed when the rule was written.
    """
    from langchain_anthropic.data._profiles import _PROFILES

    false_yes, missed = _against_the_table(dict(_PROFILES))
    assert false_yes == []
    assert sorted(set(missed) & _CLAUDE_KNOWN_TO_TAKE_EFFORT) == []


def test_a_newer_library_table_cannot_fail_the_suite_and_a_false_yes_still_does() -> None:
    levels = {"reasoning_effort_levels": ["low", "medium", "high", "xhigh"]}
    # What CI's newer table added, and a model no rule written today can know.
    false_yes, missed = _against_the_table({"claude-mythos-5-2": levels, "claude-mythos-6": levels, "claude-nova-7": levels})
    assert false_yes == [] and missed == ["claude-nova-7"]
    assert not set(missed) & _CLAUDE_KNOWN_TO_TAKE_EFFORT

    assert _against_the_table({"claude-opus-5-5": {}, "claude-haiku-4-5": {}}) == (["claude-opus-5-5"], [])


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


# -- a provider that refuses the effort -------------------------------------------------------------------------

_REFUSAL = {"error": {"message": "Unsupported parameter: 'reasoning_effort' is not supported with this model.", "type": "invalid_request_error", "param": "reasoning_effort"}}  # fmt: skip
_OTHER_400 = {"error": {"message": "Invalid schema for function 'look': 'page' is required.", "type": "invalid_request_error", "param": "tools"}}


def _refusing(refusal: dict[str, Any], named: str) -> tuple[httpx.AsyncClient, list[dict[str, Any]]]:
    """A provider that answers 400 with ``refusal`` to every request that carries ``named``."""
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(400, json=refusal) if named in bodies[-1] else httpx.Response(200, json=_REPLY)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), bodies


@pytest.mark.anyio
async def test_a_refused_effort_is_dropped_the_call_repeated_and_never_sent_again(monkeypatch: pytest.MonkeyPatch) -> None:
    client, bodies = _refusing(_REFUSAL, "reasoning_effort")
    model = chat_model("azure", "gpt-5.4", config=_config(monkeypatch), effort="low", http_async_client=client)
    assert effort_refused(model) is None

    reply = await model.bind_tools([]).ainvoke("hello")  # an agent holds the bound model
    assert reply.text == "ok"
    assert ["reasoning_effort" in body for body in bodies] == [True, False]  # called twice, the second time without it
    assert effort_of(model) is None and effort_refused(model) == "low"

    await model.ainvoke("again")
    assert len(bodies) == 3 and "reasoning_effort" not in bodies[2]  # one refusal is enough: no later call tries it


@pytest.mark.anyio
async def test_openrouters_refusal_of_its_reasoning_field_is_survived_the_same_way(monkeypatch: pytest.MonkeyPatch) -> None:
    refusal = {"error": {"message": "Provider returned error: `reasoning` is not supported by this model", "code": 400}}
    client, bodies = _refusing(refusal, "reasoning")
    model = chat_model("openrouter", "vendor/m", config=_config(monkeypatch), effort="high", http_async_client=client)
    assert (await model.ainvoke("hello")).text == "ok"
    assert ["reasoning" in body for body in bodies] == [True, False]
    assert bodies[1]["provider"] == {"require_parameters": True} and bodies[1]["session_id"] == bodies[0]["session_id"]
    assert effort_of(model) is None and effort_refused(model) == "high"


@pytest.mark.anyio
async def test_a_bad_request_about_something_else_is_raised_and_the_effort_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    import openai

    client, bodies = _refusing(_OTHER_400, "reasoning_effort")
    model = chat_model("openai", "gpt-5", config=_config(monkeypatch), effort="low", http_async_client=client)
    with pytest.raises(openai.BadRequestError, match="Invalid schema"):
        await model.ainvoke("hello")
    assert len(bodies) == 1 and effort_of(model) == "low" and effort_refused(model) is None


@pytest.mark.anyio
async def test_an_error_that_names_the_effort_and_is_not_a_bad_request_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    import openai

    bodies: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(request)
        return httpx.Response(401, json={"error": {"message": "Bad key (reasoning_effort was low)"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    model = chat_model("openai", "gpt-5", config=_config(monkeypatch), effort="low", http_async_client=client)
    with pytest.raises(openai.AuthenticationError):
        await model.ainvoke("hello")
    assert len(bodies) == 1 and effort_of(model) == "low"


def _bad_request(kind: Any, message: str) -> Exception:
    return kind(message, response=httpx.Response(400, request=httpx.Request("POST", "https://provider.example/v1")), body=None)


def test_the_call_that_does_not_wait_survives_a_refusal_too_and_so_does_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    import anthropic
    import openai
    from langchain_anthropic import ChatAnthropic
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_openai import ChatOpenAI

    config = _config(monkeypatch)
    cases = [
        (ChatOpenAI, chat_model("azure", "gpt-5.4", config=config, effort="low"), _bad_request(openai.BadRequestError, "Unknown parameter: 'reasoning_effort'.")),
        (ChatAnthropic, chat_model("anthropic", "claude-opus-5-5", config=config, effort="low"), _bad_request(anthropic.BadRequestError, "output_config.effort: Extra inputs are not permitted")),
    ]  # fmt: skip
    for base, model, refusal in cases:
        sent: list[str | None] = []

        def scripted(self: Any, *_a: Any, _sent: list[str | None] = sent, _refusal: Exception = refusal, **_k: Any) -> ChatResult:
            _sent.append(effort_of(self))
            if _sent[-1]:
                raise _refusal
            return ChatResult(generations=[ChatGeneration(message=AIMessage("ok"))])

        monkeypatch.setattr(base, "_generate", scripted)
        assert model.invoke("hello").text == "ok"
        assert sent == ["low", None] and effort_refused(model) == "low"
        assert model.invoke("again").text == "ok" and sent == ["low", None, None]


def test_a_model_built_with_no_effort_is_the_class_built_today(monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.llm.chat import _anthropic_class, _openai_class

    config = _config(monkeypatch)
    assert type(chat_model("azure", "gpt-5.4", config=config)) is _openai_class(native=True)
    assert type(chat_model("groq", "llama", config=config)) is _openai_class(native=False)
    assert type(chat_model("groq", "llama", config=config, effort="low")) is _openai_class(native=False)  # nothing to send: nothing to drop
    assert type(chat_model("anthropic", "claude-opus-5-5", config=config)) is _anthropic_class()
    assert effort_refused(chat_model("azure", "gpt-5.4", config=config)) is None


# -- the gate: only a model known to take it ------------------------------------------------------------------


def test_build_model_sends_the_effort_only_to_a_model_known_to_take_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_catalogue: None) -> None:
    _config(monkeypatch)
    assert effort_of(build_model(tmp_path, "azure", "gpt-5", effort="low")) == "low"
    assert effort_of(build_model(tmp_path, "openai", "gpt-5-mini", effort="high")) == "high"
    assert effort_of(build_model(tmp_path, "anthropic", "claude-opus-5-5", effort="low")) == "low"
    # Asked for and not sent: no error, and nothing in the request.
    assert effort_of(build_model(tmp_path, "azure", "gpt-5.4", effort="low")) == "low"
    assert effort_of(build_model(tmp_path, "azure", "team-deployment", effort="low")) is None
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
        '[agents.challenger]\nmodel = "team-deployment"\neffort = "low"\n\n'
        '[agents.reviewer]\nprovider = "groq"\nmodel = "llama"\neffort = "high"\n\n'
        '[agents.planner]\nmodel = "gpt-5.1"\n',
    )
    by_area = {f.area: f for f in doctor_cli._agent_findings(project, load_project_config(project))}
    assert set(by_area) == {"Agent triage", "Agent challenger", "Agent reviewer", "Agent planner"}  # only the agents the file names

    triage = by_area["Agent triage"]
    assert triage.status == "ok" and "gpt-5" in triage.detail and "effort low" in triage.detail
    challenger = by_area["Agent challenger"]
    assert challenger.status == "warn" and "team-deployment" in challenger.detail and "not sent" in challenger.detail
    assert "a rule on the model's name" in challenger.detail  # why
    reviewer = by_area["Agent reviewer"]
    assert reviewer.status == "warn" and "llama" in reviewer.detail and "not sent" in reviewer.detail
    planner = by_area["Agent planner"]
    assert planner.status == "ok" and "gpt-5.1" in planner.detail and "effort" not in planner.detail

    assert doctor_cli._agent_findings(tmp_path / "nowhere", load_project_config(tmp_path / "nowhere")) == []
