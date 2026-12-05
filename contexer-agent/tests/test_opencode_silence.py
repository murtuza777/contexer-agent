"""A turn in which OpenCode's model sends nothing ends early and says why.

Seen on 2026-12-05: the session was created, nothing arrived for 904 s (no tool call, no text, no file), and
the run ended "Execution timed out after 900.0 seconds" with no word about the model. Now the turn is stopped
once the session has gained nothing for ``[agent] silence_timeout`` seconds, and the error names the model,
the time, and what the server said when it said something (a rate limit, a refused key).

An agent inside a command it announced, and a model that has begun to answer, are not silent.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import contexer.agents.opencode_agent as module
from contexer.agents.base import Progress, TurnWatcher
from contexer.agents.opencode_agent import OpenCodeAgent
from contexer.opencode.models import (
    ExecutionStatus,
    OpenCodeExecutionResult,
    OpenCodeMessage,
    OpenCodeMessageInfo,
    OpenCodePart,
    OpenCodeSessionStatus,
)

pytestmark = pytest.mark.anyio

MODEL = "opencode/nemotron-3.5-lightning-free"
ADVICE = "The model may be rate-limited or not available: try another with --model, or run `contexer setup`."


@pytest.fixture(autouse=True)
def quick_looks(monkeypatch: pytest.MonkeyPatch) -> None:
    original = module._ToolWatch.__init__

    def fast(self: Any, workdir: Path, interval: float = 0.05) -> None:
        original(self, workdir, interval)

    monkeypatch.setattr(module._ToolWatch, "__init__", fast)


def _part(part_id: str, kind: str, **fields: Any) -> OpenCodePart:
    return OpenCodePart.model_validate({"id": part_id, "type": kind, **fields})


def _tool(part_id: str, tool: str, status: str, **params: str) -> OpenCodePart:
    return _part(part_id, "tool", callID=f"call_{part_id}", tool=tool, state={"status": status, "input": params})


class _Server:
    """An `opencode serve` whose turn is written by the test: ``script`` runs as the turn, adding parts and waiting."""

    def __init__(self, script: Any = None, error: dict[str, Any] | None = None) -> None:
        self.parts: list[OpenCodePart] = []
        self.script = script
        self.error = error
        self.status: OpenCodeSessionStatus | None = OpenCodeSessionStatus(type=ExecutionStatus.BUSY)
        self.aborted: list[str] = []
        self.given_up = False
        self.out_of_time = False  # the scripted turn ends at the turn's own time limit

    async def create_session(self, title: str, directory: str) -> SimpleNamespace:
        return SimpleNamespace(id="ses_1")

    async def get_messages(self, session_id: str) -> list[OpenCodeMessage]:
        prompt = OpenCodeMessage(info=OpenCodeMessageInfo(id="msg_0", role="user"), parts=[_part("u1", "text", text="Add delete buttons")])
        return [prompt, OpenCodeMessage(info=OpenCodeMessageInfo(id="msg_1", role="assistant", error=self.error), parts=list(self.parts))]

    async def get_status(self, session_id: str) -> OpenCodeSessionStatus | None:
        return self.status

    async def send_prompt(self, session_id: str, prompt: str, wait: bool, timeout: float) -> OpenCodeExecutionResult:
        try:
            if self.script is not None:
                await self.script(self)
            else:
                await asyncio.sleep(timeout)  # the model never answers
        except asyncio.CancelledError:
            self.given_up = True  # Contexer stopped waiting for the answer
            raise
        if self.script is None or self.out_of_time:
            return OpenCodeExecutionResult(session_id=session_id, status=ExecutionStatus.FAILED, error=f"Execution timed out after {timeout:.1f} seconds.")
        return OpenCodeExecutionResult(session_id=session_id, status=ExecutionStatus.COMPLETED, response_text="Done")

    async def abort(self, session_id: str) -> bool:
        self.aborted.append(session_id)
        return True


def _agent(server: _Server) -> OpenCodeAgent:
    agent = OpenCodeAgent(model=MODEL, start_server=False)
    agent._ensure_server = lambda workdir: server  # type: ignore[method-assign]
    return agent


async def test_a_model_that_sends_nothing_ends_the_turn_early_and_the_error_says_who_and_how_long(tmp_path: Path) -> None:
    server = _Server()
    turn = await asyncio.wait_for(_agent(server).run_turn(tmp_path, "Add delete buttons", timeout=60, silence_timeout=0.3), 10)
    assert turn.status == "failed" and turn.duration_seconds < 5  # not the whole 60 s
    assert re.fullmatch(re.escape(MODEL) + r" sent nothing for \d+s, so the turn was stopped\. " + re.escape(ADVICE), turn.error or ""), turn.error
    assert server.given_up and server.aborted == ["ses_1"]  # and the server is told to stop, so it edits nothing later
    assert turn.session_id == "ses_1" and turn.tool_calls == 0


def test_the_sentence_as_a_person_reads_it() -> None:
    assert module._stopped_silent(MODEL, 240, "") == f"{MODEL} sent nothing for 4m 00s, so the turn was stopped. {ADVICE}"
    assert module._stopped_silent("azure/gpt-5.4", 241.6, "Too Many Requests (retry 6)") == (
        "azure/gpt-5.4 sent nothing for 4m 02s, so the turn was stopped. OpenCode reported: Too Many Requests (retry 6). "
        "Try another model with --model, or run `contexer setup`."
    )


@pytest.mark.parametrize(
    "begun",
    [
        _tool("c1", "bash", "running", command="npm install"),  # a long command the agent announced
        _tool("c1", "write", "pending"),  # the model is writing a call's input: a long file takes minutes
        _part("r1", "reasoning", text="", time={"start": 1}),  # the model is thinking
        _part("t1", "text", text="", time={"start": 1}),  # the model is writing its answer
    ],
    ids=["a running command", "a call being written", "a thought", "a message"],
)
async def test_an_agent_that_is_inside_something_it_began_is_not_silent(tmp_path: Path, begun: OpenCodePart) -> None:
    async def turn(server: _Server) -> None:
        server.parts.append(begun)
        await asyncio.sleep(1.0)  # three times the limit, with nothing new in the session

    server = _Server(turn)
    result = await _agent(server).run_turn(tmp_path, "Add delete buttons", timeout=60, silence_timeout=0.3)
    assert result.status == "completed" and not server.aborted and not server.given_up


async def test_silence_is_counted_from_the_last_thing_the_agent_sent(tmp_path: Path) -> None:
    async def turn(server: _Server) -> None:
        for n in range(4):  # something new every 0.5 s: never 1.5 s without any
            server.parts.append(_tool(f"c{n}", "read", "completed", filePath=str(tmp_path / f"file{n}.js")))
            await asyncio.sleep(0.5)
        server.parts.append(_part("f1", "step-finish", tokens={"input": 900, "output": 100}))
        await asyncio.sleep(60)  # and then the model is gone

    server, seen = _Server(turn), []
    turn_ = await asyncio.wait_for(
        _agent(server).run_turn(tmp_path, "Add delete buttons", timeout=60, silence_timeout=1.5, on_progress=TurnWatcher(seen.append)), 30
    )
    assert turn_.status == "failed" and "sent nothing for" in (turn_.error or "")
    assert turn_.tool_calls == 4 and turn_.tokens == 1000  # what it did before it went quiet is kept
    assert [p.text for p in seen if p.kind == "tool"] == [f"read file{n}.js" for n in range(4)]
    assert turn_.duration_seconds >= 2.0 + 1.5  # the four reads, then the whole limit


async def test_a_limit_of_zero_turns_it_off(tmp_path: Path) -> None:
    server = _Server()
    turn = await _agent(server).run_turn(tmp_path, "Add delete buttons", timeout=0.6, silence_timeout=0)
    assert turn.status == "timeout" and turn.error == "Execution timed out after 0.6 seconds."
    assert not server.given_up


async def test_what_the_server_says_about_a_rate_limit_is_in_the_error(tmp_path: Path) -> None:
    server = _Server()
    server.status = OpenCodeSessionStatus.model_validate({"type": "retry", "attempt": 6, "message": "Too Many Requests", "next": 1765000000000})
    turn = await asyncio.wait_for(_agent(server).run_turn(tmp_path, "Add delete buttons", timeout=60, silence_timeout=0.3), 10)
    assert turn.status == "failed"
    assert re.fullmatch(
        re.escape(MODEL) + r" sent nothing for \d+s, so the turn was stopped\. OpenCode reported: Too Many Requests \(retry 6\)\. "
        r"Try another model with --model, or run `contexer setup`\.",
        turn.error or "",
    ), turn.error

    # The same when the turn's own time limit comes first: not a bare timeout.
    turn = await _agent(server).run_turn(tmp_path, "Add delete buttons", timeout=0.6, silence_timeout=0)
    assert turn.status == "timeout"
    assert turn.error == "Execution timed out after 0.6 seconds. OpenCode reported: Too Many Requests (retry 6)."


async def test_a_rate_limit_the_model_got_past_is_not_blamed_for_a_later_time_limit(tmp_path: Path) -> None:
    async def turn(server: _Server) -> None:
        server.status = OpenCodeSessionStatus.model_validate({"type": "retry", "attempt": 1, "message": "Too Many Requests", "next": 0})
        await asyncio.sleep(0.4)  # one try was refused ...
        server.status = OpenCodeSessionStatus(type=ExecutionStatus.BUSY)
        server.parts.append(_tool("c1", "bash", "running", command="npm test"))  # ... the next one answered, and worked
        await asyncio.sleep(0.4)

    server = _Server(turn)
    server.out_of_time = True
    result = await _agent(server).run_turn(tmp_path, "Add delete buttons", timeout=60, silence_timeout=30)
    assert result.status == "timeout" and result.error == "Execution timed out after 60.0 seconds."


async def test_an_error_on_the_message_is_passed_on_too(tmp_path: Path) -> None:
    refused = {"name": "ProviderAuthError", "data": {"providerID": "azure", "message": "Access denied due to invalid subscription key."}}
    server = _Server(error=refused)
    server.status = None  # idle, as the server leaves a session whose message failed
    turn = await _agent(server).run_turn(tmp_path, "Add delete buttons", timeout=0.6, silence_timeout=0)
    assert turn.error == (
        "Execution timed out after 0.6 seconds. OpenCode reported: ProviderAuthError: Access denied due to invalid subscription key."
    )


async def test_a_server_that_cannot_say_its_status_does_not_break_the_turn(tmp_path: Path) -> None:
    async def turn(server: _Server) -> None:
        await asyncio.sleep(0.3)

    server = _Server(turn)
    server.get_status = None  # type: ignore[method-assign, assignment]  # an older server, or a stand-in without it
    result = await _agent(server).run_turn(tmp_path, "Add delete buttons", timeout=60, silence_timeout=5)
    assert result.status == "completed"


async def test_a_watcher_is_not_told_twice_what_was_said_before_the_silence(tmp_path: Path) -> None:
    async def turn(server: _Server) -> None:
        server.parts.append(_part("t1", "text", text="I'll look at the list first.", time={"start": 1, "end": 2}))
        await asyncio.sleep(30)

    server, seen = _Server(turn), []
    await asyncio.wait_for(
        _agent(server).run_turn(tmp_path, "Add delete buttons", timeout=60, silence_timeout=0.3, on_progress=TurnWatcher(seen.append)), 10
    )
    assert [p for p in seen if p.kind == "message"] == [Progress("message", "I'll look at the list first.")]
