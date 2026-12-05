"""What a person sees while ``contexer run`` works.

Two things are drawn from the same events (``graph/context.py: RunEvent``).

**Lines that stay.** One for each attempt, one for what the agent did, one
for the verdict, and under a verdict the checks that did not hold with what
the browser saw. They are printed once and never redrawn, so they read the
same in a terminal, in a CI log and pasted into an issue. The agent's tool
calls are not among them unless ``verbose``: forty lines of "Read file" push
the one line that matters off the screen.

**A block that is redrawn in place**, in a terminal only: the plan of the run
with the step it is at, every check with its state, what is happening now,
and the time and money so far next to their ceilings. It answers what a
person looking up from other work wants to know: is it still going, on what,
how far is it, what has it cost.

**While the coding agent works** the block also says, from the agent's own
events (``graph/turn_events.py``): the tool call it is at and the ones
before it, the last thing it said, its counts so far, and how long it has
sent nothing once that is more than a pause. A timer alone reads the same for
a turn that goes well and for a model that never answers. With ``--plain``
there is no block, so the same facts are lines.

The counts are the ones the agent reports: tool calls always, files, tokens
and cost when its stream has them, and nothing in their place when it does
not. Nothing says how full a model's context is, so the block does not either.

Same rules as the rest of the terminal output (``term.py``): no boxes,
colour for meaning only, one set of marks.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.markup import escape
from rich.padding import Padding
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

from contexer.cli import term
from contexer.graph.context import RunEvent

# Checks shown one per line before the rest are counted; the ones that failed always come first.
MAX_CHECK_LINES = 12
# Failed checks listed under a verdict in the lines that stay.
MAX_FAILED_LINES = 6
_STATE_MARK = {"verified": "pass", "refuted": "fail", "unverified": "open"}
_STATE_WORD = {"verified": "", "refuted": "", "unverified": "could not be checked"}
# The plan of a run. The hand-off happens after the last event, when the block is gone.
STEPS = ("draft", "approve", "build", "prove", "review", "hand off")
# The agent's tool calls in the block: the one it is at and the ones before it.
MAX_CALL_LINES = 3
# Seconds with nothing from the agent before the block says so (less is a pause between two calls),
# and before it says so as a warning. A call that is still running shows its age from the same moment.
QUIET_AFTER = 30.0
QUIET_WARN_AFTER = 180.0
# A tool call in a few words: the agent's name for its tool, as what it does. A tool that is not
# listed keeps its own name.
_CALL_WORDS = {
    "read": "Read",
    "edit": "Edit",
    "multiedit": "Edit",
    "notebookedit": "Edit",
    "patch": "Edit",
    "apply_patch": "Edit",
    "write": "Write",
    "delete": "Delete",
    "bash": "Run",
    "shell": "Run",
    "glob": "Find",
    "grep": "Search for",
    "ls": "List",
    "list": "List",
    "webfetch": "Fetch",
    "websearch": "Search the web for",
    "todowrite": "Update the to-do list",
    "task": "Start a helper",
}


class RunView:
    """Turns a run's events into the lines that stay and the block that is redrawn."""

    def __init__(
        self,
        console: Console,
        *,
        verbose: bool = False,
        project: Path | None = None,
        drafts: bool = False,
        max_attempts: int | None = None,
        budget_usd: float | None = None,
    ) -> None:
        self.console = console
        self.verbose = verbose
        # A run that drafts its checks begins at the first step; one on approved checks begins at build.
        self.step = "draft" if drafts else "build"
        # The ceilings said before the run: the coding agent's turns, and its budget when one is set.
        self.max_attempts = max_attempts
        self.budget_usd = budget_usd
        # Paths in tool calls are shown from here: `Edit src/app.js`, not the whole way from the drive.
        self._roots = _roots(project)
        self.checks: list[dict[str, Any]] = []
        self.earlier_checks = 0
        # Verdicts of the last attempt that was checked, by check id.
        self.verdicts: dict[str, dict[str, Any]] = {}
        self.attempt = 0
        self.doing = ""
        self.activity = ""
        self.activity_since = 0.0
        self.spent_usd = 0.0
        self._turn(None)
        self._started = time.monotonic()
        # How far the run's clock is ahead of this view's: the time a resumed run had used before.
        self._ahead = 0.0
        self._live: Live | None = None
        # One spinner for the whole run: a new one at every redraw would always show its first frame.
        self._spinner = Spinner("dots", style="dim")

    # -- events ---------------------------------------------------------------------------------

    def handle(self, event: RunEvent) -> None:
        self._ahead = max(self._ahead, event.at - (time.monotonic() - self._started))
        data = event.data
        kind = event.kind
        if kind == "checks":
            self.checks = list(data.get("checks") or [])
            self.earlier_checks = int(data.get("earlier_checks") or 0)
            self.verdicts = {}
        elif kind == "attempt-start":
            self.attempt = int(data.get("n") or 0)
            self.doing = str(data.get("doing") or "")
            self.step = "build"
            agent = str(data.get("agent") or "the agent")
            # Who is waited on while nothing arrives: the model when one is named, else the agent.
            self._turn(event.at, waited_on=str(data.get("model") or agent.split(" (")[0]))
            fresh = " in a fresh session" if data.get("fresh") else ""
            self._line()
            self._line(f"{term.mark('info')} [bold]Attempt {self.attempt}[/] [dim]·[/] {escape(self.doing)}{fresh} with {escape(agent)}")
            self._now("Agent working", event.at)
        elif kind.startswith("agent") and kind != "agent-done":
            self._agent(event)
        elif kind == "agent-done":
            cost = data.get("cost_usd")
            self.spent_usd = float(data.get("spent_usd") or 0.0)  # the run's total so far, this turn included
            files = int(data.get("files") or 0)
            # The turn's own count of its calls and tokens; an event without them (an older run) has the view's.
            calls = int(data["tool_calls"]) if data.get("tool_calls") is not None else self.tool_calls
            tokens = data.get("tokens") or self.tokens
            parts = [f"{files} file{'' if files == 1 else 's'} changed", f"{calls} tool call{'' if calls == 1 else 's'}"]
            if tokens:
                parts.append(f"{_count(int(tokens))} tokens")
            parts.append(term.duration(float(data.get("seconds") or 0.0)))
            if cost:
                parts.append(f"${float(cost):.2f}")
            if data.get("status") not in (None, "completed"):
                parts.insert(0, f"[yellow]{escape(str(data.get('status')))}[/]")
            self._line("  " + " [dim]·[/] ".join(parts))
            if data.get("status") not in (None, "completed") and data.get("error"):
                # Why the turn did not complete: it was in the trace and in run.json, and not on the screen.
                self._line(f"  {term.mark('warn')} {escape(str(data['error']))}")
            self._turn(None)  # the turn is over; what runs next is not the agent
            self._now("", event.at)
        elif kind == "phase" and data.get("proving"):
            self.step = "prove"
            self._now(f"Proving {data['proving']} checks in Chromium", event.at)
        elif kind == "phase-quiet":
            self._now(event.message, event.at)
            if not self.console.is_terminal:
                self._line(f"  [dim]{escape(event.message)}[/]")
        elif kind == "verdict":
            self._verdict(data)
            if data.get("outcome") == "pass":
                self.step = "review"  # what follows a pass; a repair the review asks for begins a new attempt
            self._now("", event.at)
        elif kind in ("strategy", "revert", "review") and event.message:
            self._line(f"  {term.mark('warn')} {escape(event.message)}")
        elif kind == "approved":
            self.step = "build"
            self._line(f"{term.mark('pass')} {escape(event.message)}")
        elif kind == "app" and event.message:
            self._line(f"  [dim]{escape(event.message)}[/]")
        elif kind == "end":
            self.step = "hand off"
            self.stop()
        self._refresh()

    def _turn(self, at: float | None, waited_on: str = "") -> None:
        """A coding turn begins ``at`` seconds into the run, or (None) no turn is running: nothing of the last one is kept."""
        self.turn_since = at
        self.waited_on = waited_on
        self.tool_calls = 0
        # The turn's tool calls as the block words them, the last few.
        self.calls: list[str] = []
        # What the agent is inside or has begun, and since when: a call while that runs (then it is the
        # last of ``calls``), or "Thinking". Empty when the next thing is the model's to send.
        self.busy = ""
        self.busy_since = 0.0
        self.in_call = False
        self.said = ""
        self.heard_at = at or 0.0
        # Counts the agent reported for the turn so far. None: it has not said, which is not zero.
        self.files: int | None = None
        self.tokens: int | None = None
        self.turn_cost: float | None = None

    def _agent(self, event: RunEvent) -> None:
        """Something the coding agent reported during its turn (``graph/turn_events.py`` lists the kinds)."""
        data, kind = event.data, event.kind
        if kind == "agent-quiet":
            # The run's own line about a silence, for a log. In a terminal the block says it, from its clock.
            if not self.console.is_terminal:
                warn = float(data.get("seconds") or 0.0) >= QUIET_WARN_AFTER
                self._line(f"  {term.mark('warn')} {escape(event.message)}" if warn else f"    [dim]{escape(event.message)}[/]")
            return
        if kind == "agent-note":
            if self.verbose:
                self._line(f"    [dim]{escape(event.message)}[/]")
            return
        if kind == "agent-notice":
            # What was done to the turn, which the agent's own events do not say: a line that stays.
            self._line(f"  {term.mark('warn')} {escape(event.message)}")
            return
        self.heard_at = event.at
        if data.get("files") is not None:
            self.files = int(data["files"])
        if data.get("tokens") is not None:
            self.tokens = int(data["tokens"])
        if data.get("cost_usd") is not None:
            self.turn_cost = float(data["cost_usd"])
        log = term.is_plain(self.console)  # --plain has no block: what the agent does and says is a line
        if kind == "agent":
            self.tool_calls += 1
            call = self._call(event.message, data)
            if data.get("running"):
                self.calls.append(call)
                self.busy, self.busy_since, self.in_call = call, event.at, True
            elif self.in_call:
                self.calls.insert(len(self.calls) - 1, call)  # over already: it goes before the one that still runs
            else:
                self.calls.append(call)
            del self.calls[:-MAX_CALL_LINES]
            if self.verbose:
                self._line(f"    [dim]{escape(self._local(event.message))}[/]")
            elif log:
                self._line(f"    [dim]{escape(call)}[/]")
        elif kind == "agent-busy":
            self.busy, self.busy_since, self.in_call = event.message, event.at, False
        elif kind == "agent-idle":
            self.busy, self.in_call = "", False
        elif kind == "agent-says":
            self.said = event.message
            if log:
                self._line(f'    [dim]"{escape(self.said)}"[/]')

    def _call(self, line: str, data: dict[str, Any]) -> str:
        """A tool call in a few words, ``Run npm test``: from the tool and its target when the event has them, else its line."""
        tool = str(data.get("tool") or "")
        if not tool:
            return self._local(line)
        target = " ".join(self._local(str(data.get("target") or "")).split())
        return f"{_CALL_WORDS.get(tool.lower(), tool)} {target}".strip()

    def _verdict(self, data: dict[str, Any]) -> None:
        rows = list(data.get("checks") or [])
        self.verdicts = {str(row.get("id")): row for row in rows}
        proven = sum(1 for row in rows if row.get("verdict") == "verified")
        failed = sum(1 for row in rows if row.get("verdict") == "refuted")
        unchecked = len(rows) - proven - failed
        passed = data.get("outcome") == "pass"
        parts = [f"{proven} of {len(rows)} checks proven"]
        if failed:
            parts.append(f"{failed} failed")
        if unchecked:
            parts.append(f"{unchecked} could not be checked")
        broke = int(data.get("others_failing") or 0)
        # Earlier checks that failed before the run began: not counted, and said on every verdict, a pass too.
        stale = int(data.get("stale") or 0)
        if broke:
            parts.append(f"[red]{broke} earlier check{'' if broke == 1 else 's'} broke[/]")
        if stale:
            parts.append(f"[yellow]{stale} earlier check{' was' if stale == 1 else 's were'} already failing before this change[/]")
        if not broke and not stale and self.earlier_checks:
            parts.append(f"{self.earlier_checks} earlier checks still pass")
        style = "green" if passed else "red" if (failed or broke) else "yellow"
        self._line(f"  {term.mark('pass' if passed else 'fail' if (failed or broke) else 'open')} [{style}]{parts[0]}[/]" + "".join(f" [dim]·[/] {p}" for p in parts[1:]))
        described = {str(c.get("id")): str(c.get("description") or c.get("id")) for c in self.checks}
        wrong = [row for row in rows if row.get("verdict") != "verified"]
        table = Table.grid()
        table.add_column(width=2, no_wrap=True)
        table.add_column(overflow="fold")
        for row in wrong[:MAX_FAILED_LINES]:
            mark = term.mark(_STATE_MARK.get(str(row.get("verdict")), "open"))
            why = str(row.get("evidence") or "").strip()
            name = escape(described.get(str(row.get("id")), str(row.get("id"))))
            if term.is_plain(self.console):  # --plain: a check and what the browser saw are one line
                self._line(f"      {mark} {name}" + (f": {escape(' '.join(why.split()))}" if why else ""))
                continue
            table.add_row(mark, name + (f"\n[dim]{escape(why)}[/]" if why else ""))
        if table.row_count:
            self.console.print(Padding(table, (0, 0, 0, 6), expand=False), highlight=False)
        if len(wrong) > MAX_FAILED_LINES:
            self._line(f"      [dim]and {len(wrong) - MAX_FAILED_LINES} more; all of them are in the report[/]")
        for found in list(data.get("regressions") or [])[:MAX_FAILED_LINES]:
            self._line(f"      {term.mark('fail')} Regression: {escape(str(found.get('check')))}, broken in attempt {found.get('attempt')}")

    def _local(self, text: str) -> str:
        for root in self._roots:
            if root in text:
                # What is left is a path inside the project: written one way on every system.
                text = text.replace(root, "").replace("\\", "/")
        return text

    # -- the lines that stay --------------------------------------------------------------------

    def _line(self, markup: str = "") -> None:
        self.console.print(markup, highlight=False, soft_wrap=False)

    # -- the block that is redrawn ------------------------------------------------------------------

    def _now(self, activity: str, at: float) -> None:
        self.activity, self.activity_since = activity, at

    def start(self) -> None:
        """Begin drawing the live block. Does nothing where there is no terminal (CI, a pipe)."""
        if self._live is None and self.console.is_terminal:
            self._live = Live(_Block(self), console=self.console, refresh_per_second=8, transient=True)
            self._live.start()

    def stop(self) -> None:
        """Take the live block away, for a question to the person or at the end. ``handle`` brings it back."""
        if self._live is not None:
            self._live.stop()
            self._live = None

    def _refresh(self) -> None:
        if self._live is None and self.activity:  # before the first attempt too: drafting and planning take time
            self.start()

    def _elapsed(self) -> float:
        """Seconds into the run, by the run's own clock: a resumed run begins where the earlier one stopped."""
        return time.monotonic() - self._started + self._ahead

    def live_block(self, now: float | None = None) -> RenderableType:
        """The block as it would be drawn ``now`` seconds into the run."""
        now = self._elapsed() if now is None else now
        width = max(30, self.console.width)
        lines: list[RenderableType] = [self._plan_line(width)]
        if self.attempt:
            head = Text(f"Attempt {self.attempt}", style="bold", no_wrap=True, overflow="ellipsis")
            if self.max_attempts:
                head.append(f" of at most {self.max_attempts}", style="dim")
            if self.doing:
                head.append(f" · {self.doing}", style="dim")
            lines.append(head)

        shown, hidden = self._ordered_checks()
        for check in shown:
            lines.append(self._check_line(check, width))
        if hidden:
            lines.append(Text(f"  … and {hidden} more", style="dim", no_wrap=True, overflow="ellipsis"))

        if self.activity:
            since = int(max(0.0, now - self.activity_since))
            status = Text(self.activity)
            status.append(f" · {since // 60}:{since % 60:02d}", style="dim")
            for count in self._counts():
                status.append(f" · {count}", style="dim")
            status.no_wrap, status.overflow = True, "ellipsis"
            status.truncate(width - 4, overflow="ellipsis")
            if self.console.is_terminal:
                self._spinner.update(text=status)
                lines.append(self._spinner)
            else:
                lines.append(Text("  ") + status)
            if self.turn_since is not None:
                lines.extend(self._turn_lines(now, width))

        foot = Text(f"  {term.duration(now)}", style="dim", no_wrap=True, overflow="ellipsis")
        if self.spent_usd:  # never $0.00: an agent that reports no cost has not spent nothing
            foot.append(f" · ${self.spent_usd:.2f}")
            if self.budget_usd:
                foot.append(f" of ${self.budget_usd:.2f}")
        lines.append(foot)
        return Group(*lines)

    def _counts(self) -> list[str]:
        """The turn's counts so far, for the status line: only the ones the agent has reported."""
        counts: list[str] = []
        if self.tool_calls:
            counts.append(f"{self.tool_calls} tool call{'' if self.tool_calls == 1 else 's'}")
        if self.files:
            counts.append(f"{self.files} file{'' if self.files == 1 else 's'} changed")
        if self.tokens:
            counts.append(f"{_count(self.tokens)} tokens")
        if self.turn_cost:
            counts.append(f"${self.turn_cost:.2f}")
        return counts

    def _turn_lines(self, now: float, width: int) -> list[Text]:
        """Under the status line of a coding turn: its last calls, the one it is at, what it said, and its silence.

        ``    Read src/app.js``
        ``  › Run npm test · 45s``
        ``    "I'll add a delete button to every row…"``

        And when nothing is running and nothing has arrived for a while, as the last line:
        ``    no answer from azure/gpt-5.4 for 2m 10s``, with the mark of a warning after three minutes.
        """
        lines: list[Text] = []
        # The call it is inside is the marked line; a thought takes the place of the oldest call.
        before = self.calls[:-1] if self.in_call else self.calls[-(MAX_CALL_LINES - 1) :] if self.busy else self.calls
        lines.extend(Text(f"    {call}", style="dim") for call in before)
        if self.busy:
            char, style = term.plain_mark("info")
            line = Text()  # no style of its own: what the agent is at is the one line here that is not dim
            line.append(f"  {char} ", style=style)
            line.append(self.busy)
            age = now - self.busy_since
            if age >= QUIET_AFTER:  # under that every call would carry a clock
                line.append(f" · {term.duration(age)}", style="dim")
            lines.append(line)
        if self.said:
            lines.append(Text(f'    "{_cut(self.said, max(10, width - 6))}"', style="dim"))  # the indent and the two marks
        quiet = now - self.heard_at
        if not self.busy and quiet >= QUIET_AFTER:
            text = f"no answer from {self.waited_on} for {term.duration(quiet)}"
            if quiet >= QUIET_WARN_AFTER:
                char, style = term.plain_mark("warn")
                lines.append(Text(f"  {char} {text}", style=style))
            else:
                lines.append(Text(f"    {text}", style="dim"))
        for line in lines:
            line.no_wrap, line.overflow = True, "ellipsis"
            line.truncate(width, overflow="ellipsis")
        return lines

    def _plan_line(self, width: int) -> Text:
        """``✓ draft  ✓ approve  › build  · prove  · review  · hand off``: done, the step it is at, to come."""
        at = STEPS.index(self.step)
        line = Text(no_wrap=True, overflow="ellipsis")
        for index, step in enumerate(STEPS):
            char, style = term.plain_mark("pass" if index < at else "info" if index == at else "todo")
            line.append("  " if index else "")
            line.append(f"{char} ", style="bold" if index == at else style)
            line.append(step, style="bold" if index == at else "dim")
        line.truncate(width, overflow="ellipsis")
        return line

    def _ordered_checks(self) -> tuple[list[dict[str, Any]], int]:
        """The checks to list, the ones that did not hold first, and how many are left out."""
        order = {"refuted": 0, "unverified": 1}
        ranked = sorted(self.checks, key=lambda c: order.get(str(self.verdicts.get(str(c.get("id")), {}).get("verdict")), 2))
        return ranked[:MAX_CHECK_LINES], max(0, len(ranked) - MAX_CHECK_LINES)

    def _check_line(self, check: dict[str, Any], width: int) -> Text:
        row = self.verdicts.get(str(check.get("id")))
        verdict = str(row.get("verdict")) if row else ""
        char, style = term.plain_mark(_STATE_MARK.get(verdict, "open") if verdict else "todo")
        line = Text(f"  {char} ", style=style)
        why = _short_reason(str(row.get("evidence") or "")) if row and verdict != "verified" else ""
        name = str(check.get("description") or check.get("id"))
        room = max(20, int(width * 0.55)) if why else width  # a failing check keeps room for why it failed
        if len(name) > room:
            name = name[: room - 1].rstrip() + "…"
        line.append(name, style="" if verdict != "verified" else "dim")
        if why:
            line.append(f"  {why}", style="dim")
        line.no_wrap, line.overflow = True, "ellipsis"
        line.truncate(width, overflow="ellipsis")
        return line


class _Block:
    """Asks the view for its block at every refresh, so the clocks move while nothing else happens."""

    def __init__(self, view: RunView) -> None:
        self.view = view

    def __rich__(self) -> RenderableType:
        return self.view.live_block()


def _cut(text: str, room: int) -> str:
    """``text`` in ``room`` characters: whole when it fits, else cut after a word, with an ellipsis."""
    if len(text) <= room:
        return text
    head = text[: room - 1]
    if not text[room - 1].isspace() and " " in head[-20:]:
        head = head.rsplit(" ", 1)[0]  # not in the middle of a word
    return head.rstrip(" ,;:.") + "…"


def _count(n: int) -> str:
    """``950``, ``12.4k``, ``2.2M``: a count of tokens, short enough for a status line."""
    if n < 1000:
        return str(n)
    return f"{n / 1000:.1f}k" if n < 999_950 else f"{n / 1_000_000:.1f}M"


def _short_reason(evidence: str) -> str:
    """What the browser saw, short enough to sit next to a check: the part after "got" when there is one."""
    text = " ".join(evidence.split())
    head, found, tail = text.rpartition(", got ")
    return f"got {tail}" if found and tail else text


def _roots(project: Path | None) -> list[str]:
    """The project folder as an agent may write it, with either kind of slash, longest first."""
    if project is None:
        return []
    base = str(project.resolve())
    forms = {base + "\\", base.replace("\\", "/") + "/", base + "/"}
    return sorted(forms, key=len, reverse=True)
