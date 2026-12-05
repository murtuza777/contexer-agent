"""Nothing OpenCode would ask a person may wait for an answer during a run.

Seen on 2026-12-05 on OpenCode 1.4.3: the model searched from the root of the drive (`glob` with the path `/`),
OpenCode asked whether it may leave the project (`external_directory`, patterns `["C:\\*"]`), and nobody was
there to answer. The session stayed busy until Contexer's time limit and the run said only "timed out".

Three layers, each tested here:

* the configuration the server is started with refuses what OpenCode asks about by default, and turns an
  ``ask`` in the person's own configuration into ``deny`` for the run;
* while a turn runs, a request that is pending all the same is refused, and the turn's progress says so;
* a turn that ends at a limit with a request still pending names it.

The shapes are the server's own (1.4.3: ``server/routes/permission.ts``, ``permission/index.ts``).
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from contexer.agents.base import Progress, TurnWatcher
from contexer.agents.opencode_agent import opencode_env
from contexer.opencode.adapter import OpenCodeAdapter
from contexer.opencode.client import OpenCodeClient
from contexer.opencode.exceptions import OpenCodeAPIError
from contexer.opencode.models import OpenCodePermission
from tests.test_opencode_silence import _agent, _Server, _tool, quick_looks  # noqa: F401  (the fixture: quick looks at the session)

# The request as the server listed it on 2026-12-05, ids shortened.
ASKED = {
    "id": "per_1",
    "permission": "external_directory",
    "patterns": ["C:\\*"],
    "always": ["C:\\*"],
    "metadata": {"filepath": "C:\\", "parentDir": "C:\\"},
    "sessionID": "ses_1",
    "tool": {"messageID": "msg_1", "callID": "call_c1"},
}
WAITING = "OpenCode was waiting for a permission nobody could give: external_directory C:\\*"


# -- the configuration the server is started with --------------------------------------------------------


def _permission(monkeypatch: pytest.MonkeyPatch, mine: dict[str, Any] | None = None) -> dict[str, Any]:
    if mine is None:
        monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    else:
        monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", json.dumps(mine))
    return json.loads(opencode_env()["OPENCODE_CONFIG_CONTENT"])["permission"]


def test_what_opencode_asks_about_by_default_is_refused_for_a_run(monkeypatch: pytest.MonkeyPatch) -> None:
    permission = _permission(monkeypatch)
    assert permission["external_directory"] == "deny"  # a path outside the project
    assert permission["doom_loop"] == "deny"  # the same call three times
    assert permission["question"] == "deny"  # the tool that asks the person something
    # OpenCode asks before it reads an env file. The ones Contexer does not already refuse are refused too.
    read = permission["read"]
    assert read["*.env"] == "deny" and read["*.env.*"] == "deny" and read["*.env.example"] == "allow"
    assert list(read).index("*.env.*") < list(read).index("*.env.example")  # the last rule that matches wins
    assert "ask" not in json.dumps(permission)


def test_what_a_person_allowed_stays_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _permission(monkeypatch, {"permission": {"external_directory": "allow"}})["external_directory"] == "allow"

    rules = _permission(monkeypatch, {"permission": {"external_directory": {"~/shared/**": "allow"}, "doom_loop": "allow"}})
    # Their folder is still allowed; every other path, which OpenCode would have asked about, is refused first.
    assert rules["external_directory"] == {"*": "deny", "~/shared/**": "allow"}
    assert list(rules["external_directory"]) == ["*", "~/shared/**"] and rules["doom_loop"] == "allow"

    # One word for every permission is the short form of a rule for "*": nothing of theirs is left to ask.
    everything = _permission(monkeypatch, {"permission": "allow"})
    assert everything["*"] == "allow" and "external_directory" not in everything and "doom_loop" not in everything
    assert everything["question"] == "deny"  # a question waits for a person however it is allowed


def test_an_ask_in_a_persons_own_configuration_is_a_deny_for_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    mine = {
        "permission": {
            "external_directory": "ask",
            "webfetch": "ask",
            "bash": {"*": "ask", "git status*": "allow", "git push*": "deny"},
            "question": "allow",
        },
        "agent": {"build": {"permission": {"edit": "ask", "bash": {"npm publish*": "ask"}}}, "review": {"mode": "subagent"}},
    }
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", json.dumps(mine))
    config = json.loads(opencode_env()["OPENCODE_CONFIG_CONTENT"])
    permission = config["permission"]
    assert permission["external_directory"] == "deny" and permission["webfetch"] == "deny" and permission["question"] == "deny"
    assert permission["bash"]["*"] == "deny" and permission["bash"]["git status*"] == "allow" and permission["bash"]["git push*"] == "deny"
    assert permission["doom_loop"] == "deny"  # they said nothing about it
    # An agent's own rules win over these, so an ask there is turned too.
    assert config["agent"]["build"]["permission"] == {"edit": "deny", "bash": {"npm publish*": "deny"}}
    assert config["agent"]["review"] == {"mode": "subagent"}
    assert '"ask"' not in json.dumps(config)

    assert _permission(monkeypatch, {"permission": "ask"})["*"] == "deny"
    assert _permission(monkeypatch, {"permission": {"*": "ask", "read": "allow"}})["*"] == "deny"


# -- the two calls ---------------------------------------------------------------------------------------


def _client(handler: Any) -> OpenCodeClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://mock-opencode:4096")
    return OpenCodeClient(base_url="http://mock-opencode:4096", client=http)


@pytest.mark.anyio
async def test_the_client_lists_the_pending_requests_and_refuses_one() -> None:
    seen: list[tuple[str, str, dict[str, str], Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, dict(request.url.params), body))
        if request.method == "GET":
            return httpx.Response(200, json=[ASKED, {**ASKED, "id": "per_2", "sessionID": "ses_other"}])
        return httpx.Response(200, json=True)

    adapter = OpenCodeAdapter(client=_client(handler))
    pending = await adapter.pending_permissions("ses_1", directory="C:\\work\\app")
    assert [(r.id, r.permission, r.patterns) for r in pending] == [("per_1", "external_directory", ["C:\\*"])]  # this session's only
    assert pending[0].metadata["filepath"] == "C:\\"
    assert await adapter.refuse_permission("per_1", "Stay inside the project.", directory="C:\\work\\app") is True
    assert seen == [
        ("GET", "/permission", {"directory": "C:\\work\\app"}, None),
        ("POST", "/permission/per_1/reply", {"directory": "C:\\work\\app"}, {"reply": "reject", "message": "Stay inside the project."}),
    ]


@pytest.mark.anyio
async def test_a_server_without_the_calls_is_an_error_the_caller_can_catch() -> None:
    client = _client(lambda request: httpx.Response(404, text="Not Found"))
    with pytest.raises(OpenCodeAPIError):
        await client.list_permissions()
    with pytest.raises(OpenCodeAPIError):
        await client.reply_permission("per_1", "reject")


# -- while a turn runs -----------------------------------------------------------------------------------


class _Asks(_Server):
    """A server whose turn waits on a permission request, as `GET /permission` lists it."""

    def __init__(self, script: Any = None, answers: bool = True) -> None:
        super().__init__(script)
        self.pending: list[OpenCodePermission] = []
        self.refused: list[tuple[str, str, str | None]] = []
        self.answers = answers  # False: the reply call fails, so the request stays

    async def pending_permissions(self, session_id: str, directory: str | None = None) -> list[OpenCodePermission]:
        return [r for r in self.pending if r.sessionID == session_id]

    async def refuse_permission(self, request_id: str, message: str = "", directory: str | None = None) -> bool:
        if not self.answers:
            raise OpenCodeAPIError("OpenCode API error (500): boom", status_code=500, response_body="boom")
        self.refused.append((request_id, message, directory))
        self.pending = [r for r in self.pending if r.id != request_id]
        return True


async def _searches_the_drive(server: _Asks) -> None:
    server.parts.append(_tool("c1", "glob", "running", pattern="**/notes.txt", path="/"))
    server.pending.append(OpenCodePermission.model_validate(ASKED))
    server.pending.append(OpenCodePermission.model_validate({**ASKED, "id": "per_9", "sessionID": "ses_other"}))
    for _ in range(200):  # the tool waits for the answer
        if not any(r.id == "per_1" for r in server.pending):
            break
        await asyncio.sleep(0.02)
    else:
        await asyncio.sleep(60)
    server.parts[-1] = _tool("c1", "glob", "error", pattern="**/notes.txt", path="/")
    await asyncio.sleep(0.15)


@pytest.mark.anyio
async def test_a_request_nobody_can_answer_is_refused_and_the_turn_says_so(tmp_path: Path) -> None:
    server, seen, lines = _Asks(_searches_the_drive), [], []
    turn = await asyncio.wait_for(_agent(server).run_turn(tmp_path, "Append a line", timeout=60, on_progress=TurnWatcher(seen.append)), 20)
    assert turn.status == "completed" and turn.error is None  # the turn went on: it did not wait for the time limit

    [(request_id, message, directory)] = server.refused
    assert request_id == "per_1" and directory == str(tmp_path.resolve())
    assert message  # a reason goes with it: OpenCode ends the turn on a refusal that has none (session/processor.ts)
    assert [r.id for r in server.pending] == ["per_9"]  # another session's request is not this run's to answer
    said = "OpenCode asked to use C:\\ outside the project: refused"
    assert [p for p in seen if p.kind == "notice"] == [Progress("notice", said)]  # once, not at every look

    # A callback that takes lines is told too.
    server = _Asks(_searches_the_drive)
    await asyncio.wait_for(_agent(server).run_turn(tmp_path, "Append a line", timeout=60, on_progress=lines.append), 20)
    assert said in lines


@pytest.mark.anyio
async def test_a_turn_that_runs_out_of_time_with_a_request_pending_names_it(tmp_path: Path) -> None:
    async def turn(server: _Asks) -> None:
        server.parts.append(_tool("c1", "glob", "running", pattern="**/notes.txt", path="/"))
        server.pending.append(OpenCodePermission.model_validate(ASKED))
        await asyncio.sleep(0.6)

    server, seen = _Asks(turn, answers=False), []
    server.out_of_time = True
    result = await _agent(server).run_turn(tmp_path, "Append a line", timeout=60, silence_timeout=0, on_progress=TurnWatcher(seen.append))
    assert result.status == "timeout"
    assert result.error == f"Execution timed out after 60.0 seconds. {WAITING}."
    assert not [p for p in seen if p.kind == "notice"]  # nothing was refused, so nothing says it was


@pytest.mark.anyio
async def test_a_request_that_cannot_be_refused_ends_a_quiet_turn_as_the_reason_not_as_silence(tmp_path: Path) -> None:
    async def turn(server: _Asks) -> None:
        server.parts.append(_tool("c1", "glob", "running", pattern="**/notes.txt", path="/"))
        server.pending.append(OpenCodePermission.model_validate(ASKED))
        await asyncio.sleep(60)

    server = _Asks(turn, answers=False)
    result = await asyncio.wait_for(_agent(server).run_turn(tmp_path, "Append a line", timeout=60, silence_timeout=0.4), 20)
    assert result.status == "failed" and result.duration_seconds < 10  # a running call alone would have waited for `timeout`
    assert re.fullmatch(re.escape(WAITING) + r", so the turn was stopped after \d+s\.", result.error or ""), result.error
    assert "sent nothing" not in (result.error or "") and server.aborted == ["ses_1"]


@pytest.mark.anyio
async def test_a_server_that_cannot_list_its_requests_does_not_break_the_turn(tmp_path: Path) -> None:
    async def turn(server: _Asks) -> None:
        server.parts.append(_tool("c1", "bash", "running", command="npm test"))
        await asyncio.sleep(0.4)
        server.parts[-1] = _tool("c1", "bash", "completed", command="npm test")

    server = _Asks(turn)

    async def broken(session_id: str, directory: str | None = None) -> list[OpenCodePermission]:
        raise OpenCodeAPIError("OpenCode API error (404): Not Found", status_code=404, response_body="Not Found")

    server.pending_permissions = broken  # type: ignore[method-assign]
    result = await _agent(server).run_turn(tmp_path, "Run the tests", timeout=60, silence_timeout=5)
    assert result.status == "completed" and result.tool_calls == 1
