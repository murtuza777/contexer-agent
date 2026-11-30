"""The interface every coding agent is driven through.

Contexer rents the coding agent: it hands it a prompt and a working
directory, and gets back what the agent *says* happened. That self-report is
recorded but never trusted as a pass — the verdict comes from Contexer's own
checks against the running app, and the diff from Contexer's own snapshots.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from contexer.procutil import ProcessTree

TurnStatus = Literal["completed", "failed", "timeout", "budget_exceeded", "cancelled"]

# Progress callback: short human-readable lines ("Editing src/App.tsx").
ProgressFn = Callable[[str], None]


class AgentTurn(BaseModel):
    """What one agent turn reported. Informational; never a verdict."""

    status: TurnStatus
    session_id: str | None = None
    summary: str = ""
    error: str | None = None
    cost_usd: float | None = None
    duration_seconds: float = 0.0
    num_turns: int | None = None
    tool_calls: int = 0
    files_touched: list[str] = Field(default_factory=list)
    permission_denials: list[str] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "completed"


class CodingAgentAdapter(ABC):
    """Runs one turn of a coding agent in a project directory."""

    name: str = "agent"
    # Whether a turn says what it cost. Where it does not, a dollar budget cannot be enforced and is refused.
    reports_cost: bool = True
    # The model the adapter tells its agent to use. None: the agent's own default, which Contexer does not know.
    model: str | None = None
    # Whether Contexer chooses the agent's model (it passes one on each turn). Only then can a run switch
    # to a second model; an adapter that does not say so is taken not to.
    sets_model: bool = False
    _in_flight: set[ProcessTree] | None = None

    @abstractmethod
    async def run_turn(
        self,
        workdir: Path,
        prompt: str,
        *,
        session_id: str | None = None,
        timeout: float = 900.0,
        budget_usd: float | None = None,
        on_progress: ProgressFn | None = None,
    ) -> AgentTurn:
        """Run ``prompt``; continue ``session_id`` if given, else start fresh."""

    def describe(self) -> str:
        return self.name

    def close(self) -> None:
        """Release anything the adapter started (servers, sessions)."""
        self.stop()

    def stop(self) -> None:
        """Kill any turn still running, so the agent cannot keep editing files after Contexer stops."""
        for tree in list(self._in_flight or ()):
            tree.kill(grace=2)

    def _track(self, tree: ProcessTree) -> None:
        if self._in_flight is None:
            self._in_flight = set()
        self._in_flight.add(tree)

    def _untrack(self, tree: ProcessTree) -> None:
        if self._in_flight is not None:
            self._in_flight.discard(tree)
