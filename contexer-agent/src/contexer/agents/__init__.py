"""Coding agents Contexer drives (but never trusts for the verdict)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from contexer.agents.base import AgentTurn, CodingAgentAdapter, TurnStatus
from contexer.agents.scripted import ScriptedAgent

if TYPE_CHECKING:
    from contexer.config.project import CompilerSettings

__all__ = ["AgentTurn", "CodingAgentAdapter", "ScriptedAgent", "TurnStatus", "create_agent"]


def create_agent(name: str, model: str | None = None, *, compiler: CompilerSettings | None = None) -> CodingAgentAdapter:
    """Build an adapter by name: ``claude-code``, ``codex``, ``opencode``, or ``scripted`` (turns from a file).

    ``compiler`` is the project's ``[compiler]``. Only OpenCode reads it: with no ``model`` it builds on
    Contexer's own model, and raises ``NoCodingModel`` (a ValueError) when there is none it can use
    (``agents/opencode_model.py``).
    """
    if name in ("claude-code", "claude"):
        from contexer.agents.claude_code import ClaudeCodeAgent

        return ClaudeCodeAgent(model=model)
    if name == "codex":
        from contexer.agents.codex_agent import CodexAgent

        return CodexAgent(model=model)
    if name == "opencode":
        from contexer.agents.opencode_agent import OpenCodeAgent

        return OpenCodeAgent(model=model, compiler=compiler)
    if name == "scripted":
        return ScriptedAgent.from_file(model or "")
    raise ValueError(f"Unknown coding agent '{name}' (choose claude-code, codex or opencode)")
