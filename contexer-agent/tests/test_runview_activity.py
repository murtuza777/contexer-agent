"""The run view while the coding agent works: what it is doing, what it said, its counts, and how long it has been quiet.

"Agent working" and a clock read the same for a turn that goes well and for a model that never answers. The
view is given the agent's own events (``graph/turn_events.py``) and shows them: in the block that is
redrawn, and with ``--plain`` as lines.
"""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any

import pytest
from rich.console import Console

from contexer.cli import runview, term
from contexer.cli.runview import RunView
from contexer.graph.context import RunEvent

CHECKS = [{"id": "add", "description": "Adding a task shows it in the list", "executable": True}]
MODEL = "azure/gpt-5.4"
SAID = "I'll add a delete button to every row and wire it to the store, then run the tests to see that the count follows."


@pytest.fixture(autouse=True)
def unicode_marks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(term, "_encodable", lambda char: True)  # the marks a UTF-8 terminal gets


def _view(width: int = 80, **options: Any) -> tuple[RunView, Console]:
    console = Console(record=True, width=width, force_terminal=False, color_system=None)
    return RunView(console, **options), console


def _send(view: RunView, kind: str, message: str = "", at: float = 0.0, **data: Any) -> None:
    view.handle(RunEvent(kind, message, data, at))


def _block(view: RunView, now: float, width: int = 80) -> list[str]:
    block = Console(record=True, width=width, force_terminal=False, color_system=None)
    block.print(view.live_block(now=now))
    return [line.rstrip() for line in block.export_text().splitlines() if line.strip()]


def _start(view: RunView, at: float = 0.0) -> None:
    _send(view, "checks", contract_id="todo", goal="A todo list", checks=CHECKS, earlier_checks=0)
    _send(view, "attempt-start", at=at, n=1, doing="implementing", fresh=False, agent=f"opencode ({MODEL})", model=MODEL)


def _four_calls(view: RunView) -> None:
    _send(view, "agent", "read src/app.js", at=3, tool="read", target="src/app.js")
    _send(view, "agent", "grep remaining", at=5, tool="grep", target="remaining")
    _send(view, "agent", "edit src/app.js", at=9, tool="edit", target="src/app.js", files=1)
    _send(view, "agent", "bash npm test", at=12, tool="bash", target="npm test", running=True, files=1)


def test_the_block_says_what_the_agent_is_doing_now_and_the_calls_before_it() -> None:
    view, _ = _view()
    _start(view)
    _four_calls(view)
    lines = _block(view, 20.0)

    status = next(line for line in lines if "Agent working" in line)
    assert "0:20" in status and "4 tool calls" in status and "1 file changed" in status
    at = lines.index(status)
    assert lines[at + 1 : at + 4] == ["    Search for remaining", "    Edit src/app.js", "  › Run npm test"]
    assert not any("Read src/app.js" in line for line in lines)  # the fourth one back has left the block
    assert all(len(line) <= 80 for line in lines)


def test_a_call_that_is_still_running_shows_how_long_and_a_finished_one_is_no_longer_marked() -> None:
    view, _ = _view()
    _start(view)
    _four_calls(view)
    assert "  › Run npm test · 2m 10s" in _block(view, 142.0)
    assert not any("no answer" in line for line in _block(view, 142.0))  # a long command is not a silent model

    _send(view, "agent-idle", at=150)
    lines = _block(view, 152.0)
    assert "    Run npm test" in lines and not any(line.startswith("  ›") for line in lines)


def test_a_call_that_ended_while_another_still_runs_goes_before_it() -> None:
    view, _ = _view()
    _start(view)
    _send(view, "agent", "bash npm install", at=3, tool="bash", target="npm install", running=True)
    _send(view, "agent", "read package.json", at=5, tool="read", target="package.json")  # began and ended meanwhile
    lines = _block(view, 60.0)
    at = lines.index("    Read package.json")
    assert lines[at + 1] == "  › Run npm install · 57s" and sum("npm install" in line for line in lines) == 1
    assert not any("no answer" in line for line in lines)  # the install is still what the agent is inside


def test_what_the_model_has_begun_is_the_current_line_and_is_not_counted_as_a_call() -> None:
    view, _ = _view()
    _start(view)
    _send(view, "agent", "read src/app.js", at=3, tool="read", target="src/app.js")
    _send(view, "agent-busy", "Thinking", at=4)
    lines = _block(view, 50.0)
    assert "    Read src/app.js" in lines and "  › Thinking · 46s" in lines
    assert "1 tool call" in next(line for line in lines if "Agent working" in line)
    assert not any("no answer" in line for line in lines)


def test_the_agents_last_message_is_one_quoted_line_cut_to_the_width() -> None:
    view, _ = _view()
    _start(view)
    _send(view, "agent-says", SAID, at=4)
    lines = _block(view, 6.0)
    quote = next(line for line in lines if line.lstrip().startswith('"'))
    assert quote.startswith('    "I\'ll add a delete button') and quote.endswith('…"') and len(quote) <= 80
    assert sum(SAID[:20] in line for line in lines) == 1

    _send(view, "agent-says", "Done.", at=8)
    assert '    "Done."' in _block(view, 9.0)  # the latest one, whole when it fits


def test_tokens_and_cost_are_shown_when_the_agent_reports_them_and_not_at_all_when_it_does_not() -> None:
    view, _ = _view()
    _start(view)
    _send(view, "agent", "read src/app.js", at=3, tool="read", target="src/app.js")
    status = next(line for line in _block(view, 5.0) if "Agent working" in line)
    assert "token" not in status and "$" not in status and "file" not in status  # nothing is said, not "0 tokens"

    _send(view, "agent-usage", at=6, tokens=12_431)
    assert "12.4k tokens" in next(line for line in _block(view, 7.0) if "Agent working" in line)
    _send(view, "agent-usage", at=8, tokens=2_160_000, cost_usd=0.31)
    status = next(line for line in _block(view, 9.0) if "Agent working" in line)
    assert "2.2M tokens" in status and "$0.31" in status


def test_silence_is_said_after_half_a_minute_and_is_a_warning_after_three() -> None:
    view, _ = _view()
    _start(view)
    _send(view, "agent", "read src/app.js", at=10, tool="read", target="src/app.js")
    assert not any("no answer" in line for line in _block(view, 39.0))  # 29 s: between two calls, nothing to say
    assert f"    no answer from {MODEL} for 2m 10s" in _block(view, 140.0)
    assert f"  ! no answer from {MODEL} for 3m 20s" in _block(view, 210.0)  # the mark of a warning, with or without colour

    _send(view, "agent-says", "Still here.", at=215)  # anything the agent sends ends the silence
    assert not any("no answer" in line for line in _block(view, 220.0))


def test_a_model_that_never_answers_is_said_from_the_start_of_the_turn() -> None:
    view, _ = _view()
    _start(view, at=40.0)
    lines = _block(view, 280.0)
    assert f"  ! no answer from {MODEL} for 4m 00s" in lines
    assert "Agent working · 4:00" in next(line for line in lines if "Agent working" in line)


def test_an_agent_with_no_model_named_is_called_by_its_own_name() -> None:
    view, _ = _view()
    _send(view, "attempt-start", n=1, doing="implementing", fresh=False, agent="claude-code")
    assert "    no answer from claude-code for 45s" in _block(view, 45.0)


def test_the_line_that_stays_has_the_calls_and_the_tokens_of_the_turn() -> None:
    view, console = _view()
    _start(view)
    _four_calls(view)
    _send(view, "agent-usage", at=14, tokens=12_431)
    _send(view, "agent-done", "x", at=76, n=1, status="completed", seconds=76.0, cost_usd=1.06, files=1, spent_usd=1.06, tool_calls=4, tokens=12_431)
    assert "  1 file changed · 4 tool calls · 12.4k tokens · 1m 16s · $1.06" in console.export_text().splitlines()

    lines = _block(view, 80.0)  # the turn is over: none of it is left in the block
    assert not any("npm test" in line or "tool call" in line or "token" in line for line in lines)


def test_a_turn_that_did_not_complete_says_why_on_the_screen() -> None:
    """Found in review before 0.9.1: the reason was in the trace and in run.json, and the screen said only "failed"."""
    view, console = _view()
    _start(view)
    why = "azure/gpt-5.4 sent nothing for 4m 00s, so the turn was stopped. OpenCode reported: Too Many Requests (retry 6)."
    _send(view, "agent-done", "x", at=250, n=1, status="failed", seconds=250.0, cost_usd=None, files=2, spent_usd=0.0, tool_calls=3, error=why)
    shown = " ".join(console.export_text().split())
    assert "failed · 2 files changed · 3 tool calls · 4m 10s" in shown
    assert "sent nothing for 4m 00s" in shown and "Too Many Requests" in shown


def test_a_turn_that_reported_no_tokens_has_none_on_its_line() -> None:
    view, console = _view()
    _start(view)
    _send(view, "agent", "Writing app.js", at=1)  # an agent that sends a line and nothing else
    _send(view, "agent-done", "x", at=23, n=1, status="completed", seconds=23.0, cost_usd=None, files=1, spent_usd=0.0)
    assert "  1 file changed · 1 tool call · 23s" in console.export_text().splitlines()


def test_a_plain_run_prints_them_as_lines() -> None:
    out = io.StringIO()
    view = RunView(term.plain_console(out))
    _start(view)
    _four_calls(view)
    _send(view, "agent-says", SAID, at=13)
    _send(view, "agent-busy", "Thinking", at=14)  # a state, not a fact for a log
    _send(view, "agent-idle", at=15)
    _send(view, "agent-usage", at=15, tokens=12_431)
    _send(view, "agent-quiet", f"no answer from {MODEL} for 30s", at=45, seconds=30, model=MODEL)
    _send(view, "agent-quiet", f"no answer from {MODEL} for 3m 00s", at=195, seconds=180, model=MODEL)
    _send(view, "agent-done", "x", at=200, n=1, status="completed", seconds=200.0, cost_usd=None, files=1, spent_usd=0.0, tool_calls=4, tokens=12_431)
    assert view._live is None
    assert [line for line in out.getvalue().splitlines() if line.strip()] == [
        f"> Attempt 1, implementing with opencode ({MODEL})",
        "    Read src/app.js",
        "    Search for remaining",
        "    Edit src/app.js",
        "    Run npm test",
        f'    "{SAID}"',
        f"    no answer from {MODEL} for 30s",
        f"  warning: no answer from {MODEL} for 3m 00s",
        "  1 file changed, 4 tool calls, 12.4k tokens, 3m 20s",
    ]


def test_without_a_terminal_the_silence_is_a_line_and_the_calls_stay_out_of_the_log() -> None:
    view, console = _view()  # a pipe without --plain: nothing is redrawn, so the block cannot say it
    _start(view)
    _send(view, "agent", "read src/app.js", at=3, tool="read", target="src/app.js")
    _send(view, "agent-quiet", f"no answer from {MODEL} for 30s", at=33, seconds=30, model=MODEL)
    text = console.export_text()
    assert f"no answer from {MODEL} for 30s" in text and "Read src/app.js" not in text


def test_what_the_run_did_to_the_turn_is_a_line_that_stays() -> None:
    said = "OpenCode asked to use C:\\ outside the project: refused"
    view, console = _view()
    _start(view)
    _send(view, "agent", "glob **/notes.txt", at=3, tool="glob", target="**/notes.txt", running=True)
    _send(view, "agent-notice", said, at=5)
    assert f"  ! {said}" in console.export_text().splitlines()  # with the mark of a warning: the agent tried to leave the project
    assert "  › Find **/notes.txt" in _block(view, 6.0)  # and the call it is inside is still the one shown

    out = io.StringIO()
    plain = RunView(term.plain_console(out))
    _start(plain)
    _send(plain, "agent-notice", said, at=5)
    assert f"  warning: {said}" in out.getvalue().splitlines()


def test_the_clocks_of_a_resumed_run_keep_moving(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(runview, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    view, _ = _view()
    _start(view, at=500.0)  # the run had used 500 s before this process began
    clock[0] += 60
    assert f"    no answer from {MODEL} for 1m 00s" in _block(view, view._elapsed())
