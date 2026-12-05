"""A coding turn as events: what the agent reports while it works, and a line when it reports nothing.

The run passes on what the adapter tells it (``graph/turn_events.py``), so the view, ``--json`` and
``trace.jsonl`` hold the same facts. A terminal shows a silence from its own clock; a log has no clock, so the
run says it.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from contexer.agents.base import AgentTurn, Progress, tell
from contexer.controller import RunSettings
from contexer.graph import GraphController, turn_events
from contexer.graph.context import RunEvent
from tests.loop_helpers import GOOD_JS, RecordingAgent, contract, copy_todo, fast_runner

pytestmark = pytest.mark.anyio

KEY = "sk-or-v1-0123456789abcdef0123456789abcdef"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return copy_todo(tmp_path)


@pytest.fixture(autouse=True)
def short_silences(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(turn_events, "QUIET_AFTER", 0.2)
    monkeypatch.setattr(turn_events, "QUIET_EVERY", 0.2)
    monkeypatch.setattr(turn_events, "QUIET_TICK", 0.05)


class _Talks(RecordingAgent):
    """Says what a real adapter says, then is silent for a while: first with nothing running, then inside a command."""

    model = "azure/gpt-5.4"

    async def run_turn(self, workdir: Path, prompt: str, **kwargs: Any) -> Any:
        watcher = kwargs["on_progress"]
        tell(watcher, Progress("note", "OpenCode session ses_1 working"))
        tell(watcher, Progress("notice", "OpenCode asked to use C:\\ outside the project: refused"))
        tell(watcher, Progress("busy", "Thinking"))
        tell(watcher, Progress("message", f"I'll fix the count.\n\nThen I run the tests with {KEY}. " + "And more. " * 60))
        tell(watcher, Progress("tool", "edit app.js", tool="edit", target="app.js", running=True, files=1))
        tell(watcher, Progress("idle"))
        tell(watcher, Progress("usage", tokens=1400))
        await asyncio.sleep(0.7)  # the model is waited on, and sends nothing
        tell(watcher, Progress("tool", "bash npm test", tool="bash", target="npm test", running=True, files=1))
        await asyncio.sleep(0.7)  # a long command: the agent said what it is doing
        turn: AgentTurn = await super().run_turn(workdir, prompt, **kwargs)
        return turn.model_copy(update={"tokens": 1400, "tool_calls": 3})


async def test_a_turn_tells_a_watcher_what_the_agent_does_says_and_uses(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    seen: list[RunEvent] = []
    words: list[tuple[str, str]] = []
    outcome = await GraphController(
        project, _Talks([{"app.js": GOOD_JS + "// a\n"}]), RunSettings(max_repair_rounds=0, review=False, plan=False),
        runner=fast_runner(), on_detail=seen.append, on_event=lambda kind, message: words.append((kind, message)),
    ).run(contract(project))  # fmt: skip
    assert outcome.terminal == "succeeded", outcome.reason

    assert next(e for e in seen if e.kind == "attempt-start").data["model"] == "azure/gpt-5.4"
    turn = [e for e in seen if e.kind.startswith("agent")]
    assert [e.kind for e in turn if e.kind != "agent-quiet"] == [
        "agent-note", "agent-notice", "agent-busy", "agent-says", "agent", "agent-idle", "agent-usage", "agent", "agent", "agent-done",
    ]  # fmt: skip
    assert ("agent-notice", "OpenCode asked to use C:\\ outside the project: refused") in words  # a line for a log too
    edit, command, written = (e for e in turn if e.kind == "agent")
    assert edit.message == "edit app.js" and edit.data == {"tool": "edit", "target": "app.js", "running": True, "files": 1}
    assert command.data["target"] == "npm test"
    assert written.message == "Writing app.js" and written.data == {}  # an adapter that sends a line: the event as it always was
    assert next(e for e in turn if e.kind == "agent-usage").data == {"tokens": 1400}

    said = next(e for e in turn if e.kind == "agent-says").message
    assert said.startswith("I'll fix the count. Then I run the tests with ") and "\n" not in said  # one line
    assert KEY not in said and len(said) <= turn_events.QUOTE_CHARS and said.endswith("…")

    # Silence is said while the model is waited on, with who and how long, and not inside the command.
    quiet = [e for e in turn if e.kind == "agent-quiet"]
    assert quiet and all(turn.index(e) < turn.index(command) for e in quiet)
    assert quiet[0].message.startswith("no answer from azure/gpt-5.4 for ") and quiet[0].data["model"] == "azure/gpt-5.4"
    assert quiet[0].data["seconds"] >= 0 and ("agent-quiet", quiet[0].message) in words

    done = next(e for e in turn if e.kind == "agent-done").data
    assert done["tool_calls"] == 3 and done["tokens"] == 1400 and done["files"] == 1

    trace = [json.loads(line) for line in (project / ".contexer" / "runs" / outcome.run_id / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    kinds = [line["event"] for line in trace]
    assert {"agent-says", "agent-busy", "agent-idle", "agent-usage", "agent-quiet"} <= set(kinds)
    assert KEY not in json.dumps(trace)


async def test_an_agent_with_no_model_named_is_called_by_its_name(project: Path) -> None:
    class _Silent(RecordingAgent):
        async def run_turn(self, workdir: Path, prompt: str, **kwargs: Any) -> Any:
            await asyncio.sleep(0.5)
            return await super().run_turn(workdir, prompt, **kwargs)

    seen: list[RunEvent] = []
    await GraphController(
        project, _Silent([{"app.js": GOOD_JS + "// a\n"}]), RunSettings(max_repair_rounds=0, review=False, plan=False),
        runner=fast_runner(), on_detail=seen.append,
    ).run(contract(project))  # fmt: skip
    assert next(e for e in seen if e.kind == "attempt-start").data["model"] is None
    assert next(e for e in seen if e.kind == "agent-quiet").message.startswith("no answer from scripted for ")
    done = next(e for e in seen if e.kind == "agent-done").data
    assert done["tool_calls"] == 1 and done["tokens"] is None  # not reported is not zero
