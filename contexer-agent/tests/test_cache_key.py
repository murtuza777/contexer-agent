"""A cache key on OpenAI and Azure, and what cached input and a cache write cost (COST-6).

No test here reaches a provider. What a model "would send" is read from the request it builds.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from contexer.cli.run_resources import run_budget
from contexer.cli.test_cli import build_model
from contexer.config.project import ProjectConfigError, load_project_config
from contexer.config.settings import ContexerConfig
from contexer.crew import AgentSpec, run_agent
from contexer.crew.base import cache_write_tokens, cached_tokens
from contexer.crew.budget import ANTHROPIC_CACHE_WRITE, Budget
from contexer.llm import capabilities
from contexer.llm.capabilities import Fact, ModelCapabilities
from contexer.llm.catalog import PROVIDERS
from contexer.llm.chat import agent_cache_key, cache_key_of, chat_model, effort_of, effort_refused, project_cache_key
from tests.fakes import ScriptedChatModel, calls

AZURE_ENDPOINT = "https://my-resource.services.ai.azure.com/openai/v1"
_USAGE = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
_REPLY = {
    "id": "x",
    "object": "chat.completion",
    "model": "m",
    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
    "usage": _USAGE,
}
_SUBMIT = {
    "id": "x",
    "object": "chat.completion",
    "model": "m",
    "choices": [
        {
            "index": 0,
            "finish_reason": "tool_calls",
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "submit", "arguments": '{"summary": "fine"}'}}],
            },
        }
    ],
    "usage": _USAGE,
}
_KEY = "prompt_cache_key"
_REFUSAL = {"error": {"message": "Unknown parameter: 'prompt_cache_key'.", "type": "invalid_request_error", "param": "prompt_cache_key"}}
_EFFORT_REFUSAL = {"error": {"message": "Unsupported parameter: 'reasoning_effort' is not supported with this model.", "type": "invalid_request_error"}}


class Report(BaseModel):
    summary: str


def _config(monkeypatch: pytest.MonkeyPatch) -> ContexerConfig:
    """Every provider has a key, and Azure has its endpoint."""
    for spec in PROVIDERS:
        monkeypatch.setenv(spec.key_env, f"key-for-{spec.id}")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", AZURE_ENDPOINT)
    return ContexerConfig(openrouter_api_key="key-for-openrouter", anthropic_api_key="key-for-anthropic", openai_api_key="key-for-openai")


def _provider(reply: dict[str, Any] = _REPLY, refuses: dict[str, dict[str, Any]] | None = None) -> tuple[httpx.AsyncClient, list[dict[str, Any]]]:
    """A provider that answers ``reply``, and 400 with its refusal to a request that carries a name in ``refuses``."""
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        for named, refusal in (refuses or {}).items():
            if named in bodies[-1]:
                return httpx.Response(400, json=refusal)
        return httpx.Response(200, json=reply)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), bodies


@pytest.fixture
def no_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(capabilities, "_catalogue_row", lambda *_a, **_k: None)


# -- the key ---------------------------------------------------------------------------------------------------


def test_the_projects_part_of_the_key_is_stable_says_nothing_of_the_path_and_differs_per_project(tmp_path: Path) -> None:
    one, other = tmp_path / "secret-client-app", tmp_path / "other"
    assert project_cache_key(one) == project_cache_key(one) == project_cache_key(tmp_path / "other" / ".." / "secret-client-app")
    assert project_cache_key(one) != project_cache_key(other)
    assert project_cache_key(one).startswith("contexer-") and "secret" not in project_cache_key(one)
    assert len(project_cache_key(one)) == len("contexer-") + 12


@pytest.mark.anyio
@pytest.mark.parametrize(("provider", "url"), [("openai", "https://api.openai.com/v1"), ("azure", AZURE_ENDPOINT)])
async def test_openai_and_azure_are_sent_the_key_in_the_request_body(monkeypatch: pytest.MonkeyPatch, provider: str, url: str) -> None:
    client, bodies = _provider()
    model = chat_model(provider, "gpt-5.4", config=_config(monkeypatch), cache_key="contexer-abc", http_async_client=client)
    await model.ainvoke("hello")
    assert bodies[0][_KEY] == "contexer-abc" and "extra_body" not in bodies[0]  # top level, where Chat Completions reads it
    assert cache_key_of(model) == "contexer-abc"


@pytest.mark.anyio
@pytest.mark.parametrize("provider", ["groq", "mistral", "ollama", "openrouter"])
async def test_a_provider_that_is_not_openai_or_azure_is_sent_no_key(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    client, bodies = _provider()
    model = chat_model(provider, "some/model", config=_config(monkeypatch), cache_key="contexer-abc", http_async_client=client)
    await model.ainvoke("hello")
    assert _KEY not in bodies[0] and cache_key_of(model) is None


def test_claude_is_sent_no_key_and_no_key_asked_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from langchain_core.messages import HumanMessage

    from contexer.llm.chat import _openai_class

    config = _config(monkeypatch)
    claude: Any = chat_model("anthropic", "claude-opus-5-5", config=config, cache_key="contexer-abc")
    assert _KEY not in claude._get_request_payload([HumanMessage("Go.")]) and cache_key_of(claude) is None
    plain: Any = chat_model("azure", "gpt-5.4", config=config)
    assert type(plain) is _openai_class(native=True) and cache_key_of(plain) is None
    assert _KEY not in plain._get_request_payload([HumanMessage("Go.")])


def test_build_model_gives_the_same_key_on_every_build_for_a_project_and_another_for_another_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_catalogue: None
) -> None:
    _config(monkeypatch)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first, again = build_model(tmp_path / "a", "azure", "gpt-5.4"), build_model(tmp_path / "a", "azure", "gpt-5.4")
    assert cache_key_of(first) == cache_key_of(again) == project_cache_key(tmp_path / "a")
    assert cache_key_of(build_model(tmp_path / "b", "azure", "gpt-5.4")) != cache_key_of(first)
    assert cache_key_of(build_model(tmp_path / "a", "openai", "gpt-5.4", effort="low")) == cache_key_of(first)
    assert cache_key_of(build_model(tmp_path / "a", "groq", "llama")) is None

    # An agent's own key: the same across two builds, another for another agent or another prompt, and short.
    triage = agent_cache_key(first, "triage", "You sort failures.")
    assert triage == agent_cache_key(again, "triage", "You sort failures.") and triage and triage.startswith(f"{cache_key_of(first)}-triage-")
    assert triage != agent_cache_key(first, "reviewer", "You sort failures.")
    assert triage != agent_cache_key(first, "triage", "You sort failures. Carefully.")
    assert len(agent_cache_key(first, "a-very-long-agent-name" * 5, "p") or "") <= 64
    assert agent_cache_key(build_model(tmp_path / "a", "groq", "llama"), "triage", "p") is None
    assert agent_cache_key(ScriptedChatModel(), "triage", "p") is None


@pytest.mark.anyio
async def test_an_agent_sends_its_own_key_with_every_call_the_same_in_the_next_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config(monkeypatch)
    spec = AgentSpec(name="tester", system_prompt="You test web apps.", output_schema=Report)
    sent: list[str] = []
    for run in ("one", "two"):  # two runs: two model objects, as two commands build them
        client, bodies = _provider(_SUBMIT)
        model = chat_model("azure", "gpt-5.4", config=config, cache_key="contexer-abc", http_async_client=client)
        result = await run_agent(spec, model, [], "Test the shop.", run_dir=tmp_path / run)
        assert result.status == "ok"
        sent.append(bodies[0][_KEY])
    assert sent[0] == sent[1] and sent[0].startswith("contexer-abc-tester-")

    client, bodies = _provider(_SUBMIT)
    model = chat_model("azure", "gpt-5.4", config=config, cache_key="contexer-abc", http_async_client=client)
    other = AgentSpec(name="reviewer", system_prompt="You test web apps.", output_schema=Report)
    await run_agent(other, model, [], "Test the shop.", run_dir=tmp_path / "three")
    assert bodies[0][_KEY] != sent[0]

    # A model with no key (another provider, a test's script) is called as before.
    scripted = ScriptedChatModel(calls(("submit", {"summary": "fine"})))
    await run_agent(spec, scripted, [], "Test the shop.", run_dir=tmp_path / "four")
    assert _KEY not in scripted.options[0]


# -- a provider that refuses the key ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_refused_key_is_dropped_the_call_repeated_and_never_sent_again(monkeypatch: pytest.MonkeyPatch) -> None:
    client, bodies = _provider(refuses={_KEY: _REFUSAL})
    model = chat_model("azure", "gpt-5.4", config=_config(monkeypatch), cache_key="contexer-abc", http_async_client=client)
    reply = await model.bind_tools([]).ainvoke("hello")
    assert reply.text == "ok"
    assert [_KEY in body for body in bodies] == [True, False]  # called twice, the second time without it
    assert cache_key_of(model) is None

    await model.ainvoke("again")
    assert len(bodies) == 3 and _KEY not in bodies[2]


@pytest.mark.anyio
async def test_an_agents_own_key_is_dropped_the_same_way_and_the_agent_goes_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, bodies = _provider(_SUBMIT, refuses={_KEY: _REFUSAL})
    model = chat_model("azure", "gpt-5.4", config=_config(monkeypatch), cache_key="contexer-abc", http_async_client=client)
    spec = AgentSpec(name="tester", system_prompt="You test web apps.", output_schema=Report)
    result = await run_agent(spec, model, [], "Test the shop.", run_dir=tmp_path / "one")
    assert result.status == "ok" and [_KEY in body for body in bodies] == [True, False]
    await run_agent(spec, model, [], "Test the shop.", run_dir=tmp_path / "two")
    assert len(bodies) == 3 and _KEY not in bodies[2]  # the same model object: the agent asks it, and sends none


@pytest.mark.anyio
async def test_a_provider_that_refuses_the_effort_and_then_the_key_is_survived_by_one_mechanism(monkeypatch: pytest.MonkeyPatch) -> None:
    client, bodies = _provider(refuses={"reasoning_effort": _EFFORT_REFUSAL, _KEY: _REFUSAL})
    model = chat_model("azure", "gpt-5.4", config=_config(monkeypatch), effort="low", cache_key="contexer-abc", http_async_client=client)
    assert (await model.ainvoke("hello")).text == "ok"
    assert [("reasoning_effort" in body, _KEY in body) for body in bodies] == [(True, True), (False, True), (False, False)]
    assert effort_of(model) is None and effort_refused(model) == "low" and cache_key_of(model) is None


@pytest.mark.anyio
async def test_a_refused_effort_leaves_the_key_and_another_bad_request_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    import openai

    config = _config(monkeypatch)
    client, bodies = _provider(refuses={"reasoning_effort": _EFFORT_REFUSAL})
    model = chat_model("azure", "gpt-5.4", config=config, effort="low", cache_key="contexer-abc", http_async_client=client)
    await model.ainvoke("hello")
    assert bodies[1][_KEY] == "contexer-abc" and cache_key_of(model) == "contexer-abc" and effort_refused(model) == "low"

    other = {"error": {"message": "Invalid schema for function 'look': 'page' is required.", "type": "invalid_request_error"}}
    client, bodies = _provider(refuses={_KEY: other})
    model = chat_model("azure", "gpt-5.4", config=config, cache_key="contexer-abc", http_async_client=client)
    with pytest.raises(openai.BadRequestError, match="Invalid schema"):
        await model.ainvoke("hello")
    assert len(bodies) == 1 and cache_key_of(model) == "contexer-abc"


# -- [agents] cached_input_usd_per_mtok ------------------------------------------------------------------------


def _project(tmp_path: Path, text: str) -> Path:
    (tmp_path / "contexer.toml").write_text(text, encoding="utf-8")
    return tmp_path


def test_the_cached_rate_is_read_beside_the_pair_and_reaches_the_runs_budget(tmp_path: Path) -> None:
    text = "[agents]\ninput_usd_per_mtok = 2.5\noutput_usd_per_mtok = 15.0\ncached_input_usd_per_mtok = 0.25\n"
    config = load_project_config(_project(tmp_path, text))
    assert config.agents.cached_input_usd_per_mtok == 0.25
    assert run_budget(config).cached_input_usd_per_mtok == 0.25
    assert run_budget(load_project_config(tmp_path / "nowhere")).cached_input_usd_per_mtok is None
    with pytest.raises(ProjectConfigError, match="cached_input_usd_per_mtok"):
        load_project_config(_project(tmp_path, "[agents]\ncached_input_usd_per_mtok = -1\n"))


def test_a_bill_with_the_cached_rate_set_is_lower_and_without_it_cached_input_costs_what_input_costs() -> None:
    pair = Budget(input_usd_per_mtok=2.0, output_usd_per_mtok=10.0)
    with_rate = Budget(input_usd_per_mtok=2.0, output_usd_per_mtok=10.0, cached_input_usd_per_mtok=0.2)
    assert pair.price(1_000_000, 100_000, cached_in=800_000) == pytest.approx(2.0 + 1.0)  # unchanged: priced as input
    assert with_rate.price(1_000_000, 100_000, cached_in=800_000) == pytest.approx(0.2 * 2.0 + 0.8 * 0.2 + 1.0)
    assert with_rate.price(1_000_000, 100_000) == pair.price(1_000_000, 100_000)  # nothing cached: the same bill


def _listed(monkeypatch: pytest.MonkeyPatch, name: str, provider: str, cached_usd: float | None = None) -> Any:
    """A model under ``name`` at ``provider`` whose record charges 10 in, 20 out and ``cached_usd`` for cached input."""
    record = ModelCapabilities(
        provider=provider,
        model=name,
        input_usd_per_mtok=Fact(10.0, "catalogue"),
        output_usd_per_mtok=Fact(20.0, "catalogue"),
        cached_input_usd_per_mtok=Fact(cached_usd, "catalogue" if cached_usd is not None else "assumed"),
    )
    monkeypatch.setitem(capabilities._BUILT, (name, ""), record)
    return ScriptedChatModel(model_name=name)


def test_the_projects_cached_rate_wins_over_the_records_and_alone_it_prices_only_the_cached_part(monkeypatch: pytest.MonkeyPatch) -> None:
    caching = _listed(monkeypatch, "caching-model", "somewhere", 1.0)
    alone = Budget(cached_input_usd_per_mtok=0.5)  # no pair: input and output at the record's prices
    assert alone.price(1_000_000, 0, caching, cached_in=800_000) == pytest.approx(0.2 * 10.0 + 0.8 * 0.5)
    assert alone.price(1_000_000, 0, ScriptedChatModel()) is None  # a cached rate alone is not a price for a model with none


# -- a cache write, and no token charged twice -------------------------------------------------------------------


def _usage(reply: AIMessage, **details: Any) -> AIMessage:
    usage: Any = {**(reply.usage_metadata or {}), "input_token_details": details}
    return reply.model_copy(update={"usage_metadata": usage})


def test_a_cache_write_is_read_where_langchain_puts_it_for_each_provider() -> None:
    reply = calls(("submit", {"summary": "fine"}), tokens=(1000, 10))
    assert cache_write_tokens(reply) is None  # the provider did not say
    assert cache_write_tokens(_usage(reply, cache_read=800, cache_creation=100)) == 100  # OpenAI's cache_write_tokens
    # langchain-anthropic moves a write to the key of its lifetime and sets the plain one to 0.
    assert cache_write_tokens(_usage(reply, cache_read=0, cache_creation=0, ephemeral_5m_input_tokens=700, ephemeral_1h_input_tokens=0)) == 700
    assert cache_write_tokens(_usage(reply, cache_read=800, cache_creation=0)) == 0
    assert cache_write_tokens(_usage(reply, cache_creation=True)) is None


def test_a_cache_write_costs_more_than_input_on_anthropic_and_what_input_costs_where_no_price_is_known(monkeypatch: pytest.MonkeyPatch) -> None:
    claude = _listed(monkeypatch, "claude-model", "anthropic", 1.0)
    azure = _listed(monkeypatch, "azure-model", "azure", 1.0)
    assert ANTHROPIC_CACHE_WRITE == 1.25
    # 1,000,000 in: 200,000 read from the cache, 300,000 written to it, 500,000 neither.
    assert Budget().price(1_000_000, 0, claude, cached_in=200_000, cache_write=300_000) == pytest.approx(0.5 * 10.0 + 0.2 * 1.0 + 0.3 * 12.5)
    assert Budget().price(1_000_000, 0, azure, cached_in=200_000, cache_write=300_000) == pytest.approx(0.8 * 10.0 + 0.2 * 1.0)
    # The project's pair is the input price for every model; what a write costs beside it is still the provider's rule.
    rated = Budget(input_usd_per_mtok=2.0, output_usd_per_mtok=10.0)
    assert rated.price(1_000_000, 0, claude, cache_write=300_000) == pytest.approx(0.7 * 2.0 + 0.3 * 2.5)
    assert rated.price(1_000_000, 0, azure, cache_write=300_000) == pytest.approx(2.0)
    assert rated.price(1_000_000, 0, cache_write=300_000) == pytest.approx(2.0)  # no model named: as input


def test_no_input_token_is_charged_twice_whatever_the_provider_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    claude = _listed(monkeypatch, "claude-model", "anthropic", 1.0)
    budget = Budget()
    # Every token is priced once: the bill never exceeds all of the input at the dearest of the three prices.
    assert budget.price(1_000, 0, claude, cached_in=1_000, cache_write=1_000) == pytest.approx(1_000 * 1.0 / 1_000_000)
    assert budget.price(1_000, 0, claude, cached_in=600, cache_write=900) == pytest.approx((600 * 1.0 + 400 * 12.5) / 1_000_000)
    assert budget.price(1_000, 0, claude, cached_in=-5, cache_write=-5) == pytest.approx(1_000 * 10.0 / 1_000_000)
    assert budget.spend(1_000, 0, model=claude, cached_in=200, cache_write=300) == pytest.approx((500 * 10.0 + 200 * 1.0 + 300 * 12.5) / 1_000_000)
    assert budget.tokens_in == 1_000  # read and written tokens are part of the input, not on top of it


def test_langchain_counts_cached_and_written_tokens_inside_input_tokens_for_openai_and_anthropic() -> None:
    """What ``Budget.price`` relies on when it subtracts them: pinned against the installed libraries."""
    from anthropic.types import Usage
    from langchain_anthropic.chat_models import _create_usage_metadata as anthropic_usage
    from langchain_openai.chat_models.base import _create_usage_metadata as openai_usage

    openai = openai_usage({"prompt_tokens": 1000, "completion_tokens": 10, "total_tokens": 1010, "prompt_tokens_details": {"cached_tokens": 800, "cache_write_tokens": 100}})  # fmt: skip
    reply = AIMessage(content="", usage_metadata=openai)
    assert (openai["input_tokens"], cached_tokens(reply), cache_write_tokens(reply)) == (1000, 800, 100)

    # Anthropic's own input_tokens leaves both out; langchain-anthropic adds them back.
    claude = anthropic_usage(Usage(input_tokens=100, output_tokens=10, cache_read_input_tokens=800, cache_creation_input_tokens=100))
    reply = AIMessage(content="", usage_metadata=claude)
    assert (claude["input_tokens"], cached_tokens(reply), cache_write_tokens(reply)) == (1000, 800, 100)


@pytest.mark.anyio
async def test_an_agents_cache_write_reaches_the_bill_and_the_trace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.crew.transcript import read_transcript
    from contexer.evidence.rundir import TRACE_FILE

    _listed(monkeypatch, "claude-model", "anthropic", 1.0)
    reply = _usage(calls(("submit", {"summary": "fine"}), tokens=(1000, 10)), cache_read=200, cache_creation=0, ephemeral_5m_input_tokens=300)
    model = ScriptedChatModel(reply, model_name="claude-model")
    budget = Budget()
    spec = AgentSpec(name="tester", system_prompt="You test web apps.", output_schema=Report)
    result = await run_agent(spec, model, [], "Test the shop.", run_dir=tmp_path, budget=budget)

    cost = (500 * 10.0 + 200 * 1.0 + 300 * 12.5 + 10 * 20.0) / 1_000_000
    assert result.cost_usd == pytest.approx(cost) and budget.cost_usd == pytest.approx(cost)
    [traced] = [line for line in read_transcript(tmp_path / TRACE_FILE) if line["event"] == "model"]
    assert traced["contexer.cost_usd"] == pytest.approx(cost)
    assert traced["gen_ai.usage.cache_creation.input_tokens"] == 300
