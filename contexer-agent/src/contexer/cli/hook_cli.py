"""``contexer hook``: the commands a coding agent's own harness runs. People do not run these by hand."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import typer

hook_app = typer.Typer(help="Commands a coding agent's hooks run (written by `contexer init --agent`).", no_args_is_help=True)


@hook_app.callback()
def _hooks() -> None:
    """Commands a coding agent's hooks run (written by `contexer init --agent`)."""


@hook_app.command("stop")
def stop(
    project_dir: Path | None = typer.Option(None, "--dir", "-d", help="Project directory. Default: where the agent works.", file_okay=False),
    max_blocks: int = typer.Option(3, "--max-blocks", min=0, help="How many times in a row the agent is kept working before the stop goes through."),
    agent: str = typer.Option(
        "claude-code", "--agent", help="Whose shape to answer in: claude-code and codex (a hook decision) or opencode (for Contexer's plugin)."
    ),
) -> None:
    """Replay the approved checks when the agent says it is done; keep it working while one fails.

    Reads the hook's JSON on stdin and answers in JSON on stdout, as Claude Code and Codex expect, or, with
    `--agent opencode`, as one object {"refuse", "message", "gave_up"} for Contexer's OpenCode plugin. It
    always exits 0: a check that fails is an answer, and a hook that breaks must not trap the agent.
    """
    from contexer.integrations import stop_hook

    if agent not in stop_hook.OUTPUTS:
        raise typer.BadParameter(f"Choose one of: {', '.join(stop_hook.OUTPUTS)}.", param_hint="--agent")
    raw = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read()
    env_dir = os.environ.get("CLAUDE_PROJECT_DIR", "") if agent == "claude-code" else ""
    out = stop_hook.main(raw, project_dir, cwd_from_env=env_dir, max_blocks=max_blocks, agent=agent)
    if out:
        sys.stdout.write(out + "\n")
