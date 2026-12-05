"""What a coding agent's adapter passes on during a turn (``agents/base.py: Progress``).

A callback that takes lines is told one line per tool call, as before. A ``TurnWatcher`` is told the rest
too: what the agent said, what it has begun, its counts.
"""

from __future__ import annotations

from contexer.agents.base import Progress, TurnWatcher, span, tell


def test_a_callback_that_takes_lines_is_told_the_tool_calls_and_nothing_else() -> None:
    lines: list[str] = []
    for progress in (
        Progress("note", "OpenCode session ses_1 working"),
        Progress("busy", "Thinking"),
        Progress("message", "I'll fix the counter."),
        Progress("tool", "edit app.js", tool="edit", target="app.js", running=True, files=1),
        Progress("usage", tokens=1200),
        Progress("idle"),
        Progress("notice", "OpenCode asked to use C:\\ outside the project: refused"),
    ):
        tell(lines.append, progress)
    tell(None, Progress("tool", "read app.js"))  # nobody is watching
    # And the two kinds that are lines for a log: the session's id, and what the run did to the turn.
    assert lines == ["OpenCode session ses_1 working", "edit app.js", "OpenCode asked to use C:\\ outside the project: refused"]


def test_a_watcher_is_told_everything_and_a_plain_line_reaches_it_as_a_tool_call() -> None:
    seen: list[Progress] = []
    watcher = TurnWatcher(seen.append)
    tell(watcher, Progress("message", "I'll fix the counter."))
    watcher("Writing app.js")  # an adapter that knows only lines
    assert seen == [Progress("message", "I'll fix the counter."), Progress("tool", "Writing app.js")]
    assert seen[1].files is None and seen[1].tokens is None and seen[1].cost_usd is None  # not reported is not zero


def test_a_length_of_time_reads_as_the_run_view_writes_it() -> None:
    assert [span(s) for s in (4.4, 30, 130, 240, 3725)] == ["4s", "30s", "2m 10s", "4m 00s", "62m 05s"]
