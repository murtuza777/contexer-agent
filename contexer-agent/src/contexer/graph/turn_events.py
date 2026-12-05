"""A coding turn as events: what the agent reports while it works, and a line when it reports nothing.

"Agent working" and a clock read the same for a turn that goes well and for a model that never answers.
The adapter says what its agent's own stream says (``agents/base.py: Progress``); here that becomes run
events, so the view, ``--json`` and ``trace.jsonl`` hold the same facts:

* ``agent``: a tool call began. The message is the call's line; the data has ``tool`` and ``target`` when
  the adapter knows them, and ``running`` when it will say that the call is over.
* ``agent-busy``: the model has begun something that is not a tool call yet ("Thinking").
* ``agent-idle``: what was running or begun is over; the next thing is the model's to send.
* ``agent-says``: one line of what the agent said.
* ``agent-usage``: only the counts changed.
* ``agent-note``: a line for a log (the agent's session id).
* ``agent-notice``: something done to the turn that a person should see (a permission that was refused).
* ``agent-quiet``: the agent has sent nothing for a while, with ``model`` and ``seconds``.

``files``, ``tokens`` and ``cost_usd`` ride on any of the first five when the agent's stream has them.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from contexer.agents.base import CodingAgentAdapter, Progress, TurnWatcher, span
from contexer.crew.transcript import Masker
from contexer.graph.context import RunContext

# Seconds with nothing from the coding agent before the run says so, and between two such lines after that.
QUIET_AFTER = 30.0
QUIET_EVERY = 30.0
# How often the silence is measured.
QUIET_TICK = 5.0
# What the agent said, kept to one line of this length: enough to follow it, not its whole answer.
QUOTE_CHARS = 300


class TurnEvents:
    """Passes on what the coding agent reports during one turn, and says when it has reported nothing.

    A terminal shows a silence from its own clock (``cli/runview.py``). A CI log and ``--json`` have no
    clock, so the run says it: after ``QUIET_AFTER`` seconds, then every ``QUIET_EVERY`` while it lasts.
    Nothing is said while the agent is inside a call it announced, or the model has begun to answer: a
    long command is not a silent model.
    """

    def __init__(self, ctx: RunContext, coder: CodingAgentAdapter) -> None:
        self.ctx = ctx
        # Who is waited on: the model when Contexer chose one, else the agent by its name.
        self.model = coder.model or coder.name
        self.watcher = TurnWatcher(self.tell)
        # What the agent says can quote a page or a file; the secrets the run knows are not passed on.
        self._mask = Masker(ctx.secrets()).text
        self._heard = time.monotonic()
        self._busy = False

    def tell(self, progress: Progress) -> None:
        """One thing the agent reported. Called from the adapter, for Claude Code and Codex on its reader thread."""
        self._heard = time.monotonic()
        counts: dict[str, Any] = {
            name: value
            for name, value in (("files", progress.files), ("tokens", progress.tokens), ("cost_usd", progress.cost_usd))
            if value is not None
        }
        if progress.kind == "tool":
            # A call that is not running was over when it was reported; one that began before it may still run.
            self._busy = self._busy or progress.running
            # A command line can hold a key or a password, and `--plain` prints every call: masked like the rest.
            target = self._mask(progress.target) if progress.target else ""
            call: dict[str, Any] = {name: value for name, value in (("tool", progress.tool), ("target", target)) if value}
            if progress.running:
                call["running"] = True
            self.ctx.event("agent", self._mask(progress.text), **call, **counts)
        elif progress.kind == "busy":
            self._busy = True
            self.ctx.event("agent-busy", self._mask(progress.text), **counts)
        elif progress.kind == "idle":
            self._busy = False
            self.ctx.detail("agent-idle", **counts)
        elif progress.kind == "message":
            said = " ".join(self._mask(progress.text).split())
            if len(said) > QUOTE_CHARS:
                said = said[: QUOTE_CHARS - 1].rstrip() + "…"
            if said:
                self.ctx.event("agent-says", said, **counts)
        elif progress.kind == "usage":
            if counts:
                self.ctx.detail("agent-usage", **counts)
        elif progress.text:
            self.ctx.event("agent-notice" if progress.kind == "notice" else "agent-note", self._mask(progress.text))

    async def say_when_quiet(self) -> None:
        """Runs beside the turn, and is cancelled when the turn ends."""
        said = 0.0  # how long the silence had lasted when it was last said
        while True:
            await asyncio.sleep(QUIET_TICK)
            quiet = time.monotonic() - self._heard
            if self._busy or quiet < QUIET_AFTER:
                said = 0.0
            elif quiet - said >= QUIET_EVERY:
                said = quiet
                self.ctx.event("agent-quiet", f"no answer from {self.model} for {span(quiet)}", seconds=round(quiet), model=self.model)
