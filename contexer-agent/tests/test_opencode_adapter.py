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

