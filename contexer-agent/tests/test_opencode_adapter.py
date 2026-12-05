"""Unit tests for OpenCodeAdapter and CodingAgent abstraction."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from contexer.opencode.adapter import CodingAgent, OpenCodeAdapter
from contexer.opencode.client import OpenCodeClient
from contexer.opencode.models import (
    ExecutionStatus,
    OpenCodeDiffItem,
    OpenCodeHealth,
    OpenCodeMessage,
    OpenCodeMessageInfo,
    OpenCodePart,
    OpenCodeSession,
)


@pytest.fixture
def mock_client() -> MagicMock:
    client = MagicMock(spec=OpenCodeClient)
    client.create_session = AsyncMock()
    client.get_session = AsyncMock()
    client.send_prompt_async = AsyncMock()
    client.get_session_status = AsyncMock()
    client.get_messages = AsyncMock()
    client.get_diff = AsyncMock()
    client.abort = AsyncMock()
    client.health = AsyncMock()
    return client


@pytest.mark.anyio
async def test_adapter_is_coding_agent(mock_client: MagicMock):
    adapter = OpenCodeAdapter(client=mock_client)
    assert isinstance(adapter, CodingAgent)


@pytest.mark.anyio
async def test_adapter_check_health(mock_client: MagicMock):
    mock_client.health.return_value = OpenCodeHealth(healthy=True, version="1.4.3")
    adapter = OpenCodeAdapter(client=mock_client)
    res = await adapter.check_health()
    assert res.healthy is True
    assert res.version == "1.4.3"


@pytest.mark.anyio
async def test_adapter_create_session(mock_client: MagicMock):
    mock_client.create_session.return_value = OpenCodeSession(id="ses_abc", title="my-task")
    adapter = OpenCodeAdapter(client=mock_client)
    session = await adapter.create_session(title="my-task")
    assert session.id == "ses_abc"
    mock_client.create_session.assert_awaited_once_with(title="my-task", directory=None)


@pytest.mark.anyio
async def test_adapter_send_prompt_async_no_wait(mock_client: MagicMock):
    adapter = OpenCodeAdapter(client=mock_client)
    result = await adapter.send_prompt(session_id="ses_abc", prompt="create file", wait=False)
    assert result.status == ExecutionStatus.BUSY
    mock_client.send_prompt_async.assert_awaited_once()


@pytest.mark.anyio
async def test_adapter_send_prompt_success(mock_client: MagicMock):
    mock_client.send_prompt.return_value = OpenCodeMessage(
        info=OpenCodeMessageInfo(id="msg_a", role="assistant"),
        parts=[OpenCodePart(type="text", text="File created successfully.")],
    )
    mock_client.get_diff.return_value = [
        OpenCodeDiffItem(file="contexer_test.txt", patch="+Hello", additions=1, deletions=0)
    ]

    adapter = OpenCodeAdapter(client=mock_client)
    result = await adapter.send_prompt(
        session_id="ses_abc",
        prompt="create file",
        wait=True,
    )

    assert result.status == ExecutionStatus.COMPLETED
    assert result.response_text == "File created successfully."
    assert len(result.diff) == 1
    assert result.diff[0].file == "contexer_test.txt"
    assert result.error is None


@pytest.mark.anyio
async def test_adapter_send_prompt_execution_failure(mock_client: MagicMock):
    mock_client.send_prompt.return_value = OpenCodeMessage(
        info=OpenCodeMessageInfo(
            id="msg_a",
            role="assistant",
            error={"name": "RateLimitError", "data": {"message": "Rate limit exceeded"}},
        ),
        parts=[],
    )
    mock_client.get_diff.return_value = []

    adapter = OpenCodeAdapter(client=mock_client)
    result = await adapter.send_prompt(
        session_id="ses_abc",
        prompt="test",
        wait=True,
    )

    assert result.status == ExecutionStatus.FAILED
    assert "RateLimitError" in (result.error or "")


@pytest.mark.anyio
async def test_adapter_send_prompt_aborted(mock_client: MagicMock):
    mock_client.send_prompt.return_value = OpenCodeMessage(
        info=OpenCodeMessageInfo(
            id="msg_a",
            role="assistant",
            error={"name": "MessageAbortedError", "data": {"message": "Aborted"}},
        ),
        parts=[],
    )
    mock_client.get_diff.return_value = []

    adapter = OpenCodeAdapter(client=mock_client)
    result = await adapter.send_prompt(
        session_id="ses_abc",
        prompt="test",
        wait=True,
    )

    assert result.status == ExecutionStatus.ABORTED
    assert "aborted" in (result.error or "").lower()


@pytest.mark.anyio
async def test_adapter_wait_for_completion_success(mock_client: MagicMock):
    mock_client.get_session_status.side_effect = [
        ExecutionStatus.BUSY,
        ExecutionStatus.IDLE,
    ]
    mock_client.get_messages.return_value = [
        OpenCodeMessage(
            info=OpenCodeMessageInfo(id="msg_a", role="assistant"),
            parts=[OpenCodePart(type="text", text="Polled completion.")],
        )
    ]
    mock_client.get_diff.return_value = []

    adapter = OpenCodeAdapter(client=mock_client)
    result = await adapter.wait_for_completion(session_id="ses_abc", poll_interval=0.01)
    assert result.status == ExecutionStatus.COMPLETED
    assert result.response_text == "Polled completion."


@pytest.mark.anyio
async def test_adapter_wait_for_completion_timeout(mock_client: MagicMock):
    mock_client.get_session_status.return_value = ExecutionStatus.BUSY
    mock_client.get_diff.return_value = []

    adapter = OpenCodeAdapter(client=mock_client)
    result = await adapter.wait_for_completion(
        session_id="ses_abc",
        timeout=0.05,
        poll_interval=0.01,
    )

    assert result.status == ExecutionStatus.FAILED
    assert "timed out" in (result.error or "").lower()


@pytest.mark.anyio
async def test_adapter_abort_call(mock_client: MagicMock):
    mock_client.abort.return_value = True
    adapter = OpenCodeAdapter(client=mock_client)
    aborted = await adapter.abort("ses_abc")
    assert aborted is True
    mock_client.abort.assert_awaited_once_with("ses_abc")


@pytest.mark.anyio
async def test_adapter_model_config_passed(mock_client: MagicMock):
    adapter = OpenCodeAdapter(
        client=mock_client,
        model_provider="opencode",
        model_id="big-pickle",
        agent_name="build",
    )
    mock_client.get_session_status.return_value = ExecutionStatus.IDLE
    mock_client.get_messages.return_value = []
    mock_client.get_diff.return_value = []

    await adapter.send_prompt("ses_abc", "prompt", wait=False)
    mock_client.send_prompt_async.assert_awaited_once_with(
        session_id="ses_abc",
        prompt="prompt",
        model={"providerID": "opencode", "modelID": "big-pickle"},
        agent="build",
    )


def test_the_server_is_started_with_a_rule_that_denies_edits_under_dot_contexer(monkeypatch) -> None:
    import json

    from contexer.agents.opencode_agent import PROTECTED_EDIT_PATTERNS, opencode_env

    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    edit = json.loads(opencode_env()["OPENCODE_CONFIG_CONTENT"])["permission"]["edit"]
    assert list(edit)[0] == "*" and edit["*"] == "allow"  # the last rule that matches wins, so the denials come after
    assert all(edit[pattern] == "deny" for pattern in PROTECTED_EDIT_PATTERNS)
    assert any(".contexer" in pattern for pattern in PROTECTED_EDIT_PATTERNS)


def test_the_deny_rule_is_added_to_a_config_the_user_already_passes(monkeypatch) -> None:
    import json

    from contexer.agents.opencode_agent import PROTECTED_EDIT_PATTERNS, opencode_env

    mine = {"theme": "dark", "permission": {"bash": "ask", "edit": "allow"}}
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", json.dumps(mine))
    merged = json.loads(opencode_env()["OPENCODE_CONFIG_CONTENT"])
    # Their rule for every command is kept in its place, as a deny: nobody can answer an "ask" during a run
    # (tests/test_opencode_permissions.py). The denials for the secret files follow it (SEC-11).
    assert merged["theme"] == "dark" and merged["permission"]["bash"]["*"] == "deny"
    assert list(merged["permission"]["bash"])[0] == "*"
    assert merged["permission"]["edit"][PROTECTED_EDIT_PATTERNS[0]] == "deny"
    # Something that is not JSON is the user's mistake to see: it is passed on untouched.
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", "{not json")
    assert opencode_env()["OPENCODE_CONFIG_CONTENT"] == "{not json"


def test_opencode_is_started_with_rules_that_refuse_the_secret_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """Found in a field test (SEC-11): the coding agent ran `cat .env` and signed in with the test account it
    found there. OpenCode's own rules refuse `.env` to its read tool only, and say nothing of `.dev.vars`."""
    import json

    from contexer.agents.opencode_agent import PROTECTED_EDIT_PATTERNS, opencode_env

    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    config = json.loads(opencode_env()["OPENCODE_CONFIG_CONTENT"])
    permission = config["permission"]

    # The read tool: the path it is asked for, whole. No "*" rule of ours, so the person's own rule for other files stands.
    assert permission["read"]["*.env"] == "deny" and permission["read"]["*.dev.vars"] == "deny"
    assert "*" not in permission["read"]
    # The shell: the file as an argument. Text that only contains ".env" (`grep -rn process.env src`) is not refused.
    assert permission["bash"]["* .env"] == "deny" and permission["bash"]["* */.dev.vars"] == "deny"
    assert "*" not in permission["bash"] and not any(pattern.startswith("*.") for pattern in permission["bash"])
    # What was there before is still there.
    assert permission["edit"]["*"] == "allow" and all(permission["edit"][p] == "deny" for p in PROTECTED_EDIT_PATTERNS)
    assert config["lsp"] is False

    # A person's own rules are kept, and the denials come after them: the last rule that matches wins.
    mine = {"permission": {"bash": "ask", "read": {"*.env": "allow", "*": "allow"}}}
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", json.dumps(mine))
    merged = json.loads(opencode_env()["OPENCODE_CONFIG_CONTENT"])["permission"]
    assert list(merged["bash"])[0] == "*" and merged["bash"]["*"] == "deny" and merged["bash"]["* .env"] == "deny"
    assert list(merged["read"])[0] == "*" and merged["read"]["*.env"] == "deny"


def test_opencode_is_started_without_its_language_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Found in a live run: after its first edit OpenCode waited 45 seconds for a TypeScript server, then
    began downloading and building an ESLint server and never came back. A one-line change took the whole
    15-minute turn, twice. Contexer proves the work in a browser; it does not need the editor's diagnostics."""
    import json

    from contexer.agents.opencode_agent import opencode_env

    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    monkeypatch.delenv("OPENCODE_DISABLE_LSP_DOWNLOAD", raising=False)
    env = opencode_env()
    assert env["OPENCODE_DISABLE_LSP_DOWNLOAD"] == "true"
    assert json.loads(env["OPENCODE_CONFIG_CONTENT"])["lsp"] is False

    # A person who set either themselves keeps what they set.
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", json.dumps({"lsp": {"typescript": {"disabled": False}}}))
    monkeypatch.setenv("OPENCODE_DISABLE_LSP_DOWNLOAD", "false")
    kept = opencode_env()
    assert kept["OPENCODE_DISABLE_LSP_DOWNLOAD"] == "false"
    assert json.loads(kept["OPENCODE_CONFIG_CONTENT"])["lsp"] == {"typescript": {"disabled": False}}


AZURE_ROOT = "https://my-resource.services.ai.azure.com/openai/v1"


def _azure_block(monkeypatch: pytest.MonkeyPatch, model: str | None, **env: str) -> dict | None:
    import json

    from contexer.agents.opencode_agent import opencode_env

    for name in ("OPENCODE_CONFIG_CONTENT", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "CONTEXER_LLM_PROVIDER", "CONTEXER_LLM_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    content = opencode_env(model)["OPENCODE_CONFIG_CONTENT"]
    assert "az-secret-key" not in content  # the key is named, never copied into the configuration
    return (json.loads(content).get("provider") or {}).get("azure")


def test_opencode_is_given_the_azure_deployment_it_is_asked_to_code_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """DX-9: with one Azure key, OpenCode codes on the deployment `contexer setup` proved, with no config file written by hand."""
    expected = {
        "options": {"baseURL": "https://my-resource.services.ai.azure.com/openai", "apiKey": "{env:AZURE_OPENAI_API_KEY}"},
        "models": {"gpt-5.4": {}},
    }
    # The endpoint as the variable holds it, or as setup saved it for the azure provider.
    assert _azure_block(monkeypatch, "azure/gpt-5.4", AZURE_OPENAI_API_KEY="az-secret-key", AZURE_OPENAI_ENDPOINT=AZURE_ROOT) == expected
    assert _azure_block(monkeypatch, "azure/gpt-5.4", AZURE_OPENAI_API_KEY="az-secret-key", AZURE_OPENAI_ENDPOINT="https://my-resource.services.ai.azure.com") == expected
    saved = {"AZURE_OPENAI_API_KEY": "az-secret-key", "CONTEXER_LLM_PROVIDER": "azure", "CONTEXER_LLM_BASE_URL": AZURE_ROOT}
    assert _azure_block(monkeypatch, "azure/gpt-5.4", **saved) == expected


def test_opencode_gets_no_azure_provider_it_was_not_asked_for_or_cannot_be_given(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from contexer.agents.opencode_agent import opencode_env

    azure = {"AZURE_OPENAI_API_KEY": "az-secret-key", "AZURE_OPENAI_ENDPOINT": AZURE_ROOT}
    assert _azure_block(monkeypatch, "openrouter/some-model", **azure) is None  # another provider's model
    assert _azure_block(monkeypatch, None, **azure) is None
    assert _azure_block(monkeypatch, "azure/gpt-5.4", AZURE_OPENAI_API_KEY="az-secret-key") is None  # no endpoint known
    assert _azure_block(monkeypatch, "azure/gpt-5.4", AZURE_OPENAI_ENDPOINT=AZURE_ROOT) is None  # no key
    # Another provider's saved address is not Azure's.
    assert _azure_block(monkeypatch, "azure/gpt-5.4", AZURE_OPENAI_API_KEY="az-secret-key", CONTEXER_LLM_PROVIDER="groq", CONTEXER_LLM_BASE_URL=AZURE_ROOT) is None
    # A person who configured the azure provider themselves keeps exactly what they wrote.
    mine = {"provider": {"azure": {"options": {"resourceName": "mine"}}}}
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "az-secret-key")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", AZURE_ROOT)
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", json.dumps(mine))
    assert json.loads(opencode_env("azure/gpt-5.4")["OPENCODE_CONFIG_CONTENT"])["provider"] == mine["provider"]


# -- the model OpenCode is sent when nobody named one (issue 181) ------------------------------------------


@pytest.fixture
def nobody_chose(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from tests.opencode_models import nothing_chosen

    nothing_chosen(monkeypatch, tmp_path)


def test_with_no_coding_model_saved_opencode_builds_on_contexers_own_azure_deployment(nobody_chose: None) -> None:
    """The settings of the run in issue 181: Azure for Contexer, OpenCode as the coding agent, no model for it.

    That run was sent OpenCode's free model, which answered nothing for 15 minutes. The person had chosen an
    Azure deployment, so that is what OpenCode builds on, and the server is told where the deployment is.
    """
    import json

    from contexer.agents import create_agent
    from contexer.agents.opencode_agent import opencode_env
    from contexer.cli.run_resources import choose_agent
    from contexer.config.project import AgentSettings
    from tests.opencode_models import saved_by_setup

    saved_by_setup(provider="azure", model="gpt-5.4", base_url=AZURE_ROOT, agent="opencode")
    name, model = choose_agent(AgentSettings(), None, None)
    assert (name, model) == ("opencode", None)  # nothing names a coding model
    agent = create_agent(name, model)
    assert agent.model == "azure/gpt-5.4" and agent.describe() == "opencode (azure/gpt-5.4)"
    assert agent.model_source == "contexer"  # type: ignore[attr-defined]
    config = json.loads(opencode_env(agent.model)["OPENCODE_CONFIG_CONTENT"])
    assert config["provider"]["azure"] == {
        "options": {"baseURL": "https://my-resource.services.ai.azure.com/openai", "apiKey": "{env:AZURE_OPENAI_API_KEY}"},
        "models": {"gpt-5.4": {}},
    }


def test_opencode_builds_on_contexers_own_model_for_every_provider_it_knows(nobody_chose: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.agents import create_agent
    from contexer.config.project import CompilerSettings
    from contexer.llm.catalog import provider_spec

    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "groq")
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "llama-x")
    assert create_agent("opencode").model == "groq/llama-x"
    # The rule is the one `contexer setup` saves by, so a run and a saved setting cannot disagree.
    assert provider_spec("groq").opencode_model("llama-x") == "groq/llama-x"
    # A project that names its own model under [compiler] is Contexer's own model there, before what setup saved.
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    project = CompilerSettings(provider="deepseek", model="deepseek-chat")
    assert create_agent("opencode", compiler=project).model == "deepseek/deepseek-chat"
    # A provider whose key is missing is nobody's model: OpenCode could not call it either.
    monkeypatch.delenv("GROQ_API_KEY")
    from contexer.agents.opencode_model import NoCodingModel

    with pytest.raises(NoCodingModel):
        create_agent("opencode")


def test_with_no_model_to_give_it_opencode_is_refused_and_never_falls_back_to_its_free_model(
    nobody_chose: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contexer.agents import create_agent
    from contexer.agents.opencode_model import NoCodingModel

    with pytest.raises(NoCodingModel) as nothing:  # no provider, no key, no model
        create_agent("opencode")
    assert nothing.value.why == "OpenCode has no model to build with: none is named, and Contexer has no model of its own to give it"
    assert "`contexer setup`" in nothing.value.remedy and "--model provider/model" in nothing.value.remedy

    # Contexer's own model is on a provider OpenCode does not know (a local Ollama).
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "qwen3")
    with pytest.raises(NoCodingModel) as unknown:
        create_agent("opencode")
    assert "Ollama (local) · qwen3" in unknown.value.why and "no provider" in unknown.value.why
    assert "--model provider/model" in unknown.value.remedy and "--agent-model provider/model" in unknown.value.remedy
    # The issue flow and the benchmark already say a ValueError and stop; this is one, and it reads as two sentences.
    assert isinstance(unknown.value, ValueError)
    assert str(unknown.value).startswith(f"{unknown.value.why}. Name one with --model provider/model or [agent] model in contexer.toml")

    # A provider with no model id names no model (it used to complete itself with the free model's id).
    monkeypatch.setenv("OPENCODE_MODEL_PROVIDER", "opencode")
    with pytest.raises(NoCodingModel):
        create_agent("opencode")


def test_a_provider_at_an_address_of_its_own_is_not_passed_to_opencode_as_the_stock_one(
    nobody_chose: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found in review before 0.9.1: with OpenAI's name and a local server's or a gateway's address, OpenCode was
    sent `openai/<model>`. It knows nothing of that address, so it would have called OpenAI itself with the
    gateway's key and a model OpenAI does not have, after the drafting was paid for."""
    from contexer.agents import create_agent
    from contexer.agents.opencode_model import NoCodingModel

    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "openai")
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "local-model")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-gateway")
    monkeypatch.setenv("CONTEXER_LLM_BASE_URL", "http://localhost:1234/v1")
    with pytest.raises(NoCodingModel) as moved:
        create_agent("opencode")
    assert "no provider" in moved.value.why and "http://localhost:1234/v1" in moved.value.why

    # The provider at its own address is still passed on.
    monkeypatch.delenv("CONTEXER_LLM_BASE_URL")
    assert create_agent("opencode").model == "openai/local-model"


def test_a_model_that_is_named_is_used_as_given_and_that_includes_the_free_one(nobody_chose: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.agents import create_agent
    from contexer.cli.run_resources import choose_agent
    from contexer.config.project import AgentSettings
    from tests.opencode_models import FREE_MODEL, saved_by_setup

    # Saved by `contexer setup --agent-model`: it wins over Contexer's own Azure deployment.
    saved_by_setup(provider="azure", model="gpt-5.4", base_url=AZURE_ROOT, agent="opencode", agent_model=FREE_MODEL)
    saved = create_agent(*choose_agent(AgentSettings(), None, None))
    assert saved.model == FREE_MODEL and saved.model_source == "named"  # type: ignore[attr-defined]
    # --model, and [agent] model in contexer.toml.
    assert create_agent(*choose_agent(AgentSettings(), None, "groq/llama-x")).model == "groq/llama-x"
    assert create_agent(*choose_agent(AgentSettings(model="xai/grok-x"), None, None)).model == "xai/grok-x"
    # A name with no provider is a model of OpenCode's own, as it always was.
    assert create_agent("opencode", "big-pickle").model == "opencode/big-pickle"

    # The two OPENCODE_* variables, when nothing else names a model.
    monkeypatch.delenv("CONTEXER_AGENT_MODEL")
    monkeypatch.setenv("OPENCODE_MODEL_PROVIDER", "opencode")
    monkeypatch.setenv("OPENCODE_MODEL_ID", "nemotron-3.5-lightning-free")
    by_variables = create_agent(*choose_agent(AgentSettings(), None, None))
    assert by_variables.model == FREE_MODEL and by_variables.model_source == "environment"  # type: ignore[attr-defined]
    monkeypatch.delenv("OPENCODE_MODEL_PROVIDER")
    assert create_agent("opencode").model == FREE_MODEL  # the id alone: OpenCode's own provider


def test_the_words_for_where_the_coding_model_came_from(nobody_chose: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Said in the run's header and by `contexer doctor`, so nobody has to work out why a model was used."""
    from contexer.agents import create_agent
    from contexer.cli.run_resources import choose_agent, model_origin
    from contexer.config.project import AgentSettings
    from tests.opencode_models import saved_by_setup

    def origin(project: AgentSettings = AgentSettings(), flag: str | None = None) -> str:
        return model_origin(create_agent(*choose_agent(project, None, flag)), project, None, flag)

    saved_by_setup(provider="azure", model="gpt-5.4", base_url=AZURE_ROOT, agent="opencode")
    assert origin() == "Contexer's own model, as no coding model is set"
    assert origin(flag="groq/llama-x") == "named with --model"
    assert origin(AgentSettings(model="xai/grok-x")) == "named in contexer.toml ([agent] model)"
    monkeypatch.setenv("CONTEXER_AGENT_MODEL", "groq/llama-x")  # exported, not saved
    assert origin() == "named by CONTEXER_AGENT_MODEL"
    monkeypatch.delenv("CONTEXER_AGENT_MODEL")
    monkeypatch.setenv("OPENCODE_MODEL_ID", "big-pickle")
    assert origin() == "named by OPENCODE_MODEL_PROVIDER and OPENCODE_MODEL_ID"

    monkeypatch.delenv("OPENCODE_MODEL_ID")
    saved_by_setup(provider="azure", model="gpt-5.4", base_url=AZURE_ROOT, agent="opencode", agent_model="azure/gpt-5.4")
    assert origin() == "saved by `contexer setup`"
    # An agent whose model Contexer leaves to it says nothing.
    assert model_origin(create_agent("claude-code"), AgentSettings(), "claude-code", None) == ""

