"""REL-12: each run with OpenCode has its own server, unless the person named one.

Seen live on 2026-12-01: two runs at once both used ``127.0.0.1:4096``; the second borrowed the first
run's server and failed when the first run ended and stopped it. Nothing here starts OpenCode: the
process and the health check are faked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import contexer
from contexer.agents import opencode_agent
from contexer.agents.opencode_agent import OpenCodeAgent

DEFAULT = "http://127.0.0.1:4096"


class _Tree:
    def __init__(self) -> None:
        self.killed = False

    def poll(self) -> int | None:
        return None

    def kill(self) -> None:
        self.killed = True


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Fakes: an ``opencode`` on the PATH, a spawn that records its command, and a health check that answers
    for the default port (somebody else's server) and for any server "started" here."""
    commands: list[list[str]] = []
    up = {DEFAULT}

    def spawn(command: list[str], *_a: Any, **_k: Any) -> _Tree:
        commands.append(command)
        up.add(f"http://127.0.0.1:{command[command.index('--port') + 1]}")
        return _Tree()

    monkeypatch.delenv("OPENCODE_SERVER_URL", raising=False)
    monkeypatch.setattr(opencode_agent.shutil, "which", lambda _name: "opencode")
    monkeypatch.setattr(opencode_agent, "spawn_tree", spawn)
    monkeypatch.setattr(opencode_agent, "_healthy", lambda url: url in up)
    return commands


def test_the_tests_import_this_checkout() -> None:
    assert Path(contexer.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1])


def test_a_run_starts_its_own_server_even_when_another_answers_on_the_default_port(started: list[list[str]], tmp_path: Path) -> None:
    agent = OpenCodeAgent(model="azure/some-model")

    adapter = agent._ensure_server(tmp_path)

    assert len(started) == 1
    port = started[0][started[0].index("--port") + 1]
    assert port != "4096" and agent.base_url == f"http://127.0.0.1:{port}"
    assert adapter.client.base_url == agent.base_url


def test_two_runs_at_once_have_two_servers_and_each_stops_only_its_own(started: list[list[str]], tmp_path: Path) -> None:
    first, second = OpenCodeAgent(model="azure/some-model"), OpenCodeAgent(model="azure/some-model")
    first._ensure_server(tmp_path)
    second._ensure_server(tmp_path)

    assert first.base_url != second.base_url and len(started) == 2
    first_tree, second_tree = first._server, second._server
    first.close()
    assert first_tree is not None and second_tree is not None
    assert first_tree.killed and not second_tree.killed  # type: ignore[attr-defined]


def test_a_server_the_person_named_is_used_and_never_stopped(started: list[list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_SERVER_URL", DEFAULT)
    agent = OpenCodeAgent(model="azure/some-model")

    agent._ensure_server(tmp_path)
    agent.close()

    assert started == [] and agent.base_url == DEFAULT


def test_a_url_given_in_code_is_used_as_it_is(started: list[list[str]], tmp_path: Path) -> None:
    agent = OpenCodeAgent(model="azure/some-model", base_url=DEFAULT)
    agent._ensure_server(tmp_path)
    assert started == [] and agent.base_url == DEFAULT


def test_a_named_server_that_is_down_is_started_on_its_own_port(started: list[list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_SERVER_URL", "http://127.0.0.1:5999")
    agent = OpenCodeAgent(model="azure/some-model")
    agent._ensure_server(tmp_path)
    assert [c[c.index("--port") + 1] for c in started] == ["5999"]
