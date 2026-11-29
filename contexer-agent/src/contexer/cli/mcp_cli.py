"""``contexer mcp``: serve this project's checks to a coding agent over the Model Context Protocol."""

from __future__ import annotations

from pathlib import Path

import typer

from contexer.cli.gate_cli import DirOption


def mcp(project_dir: Path = DirOption) -> None:
    """Serve the approved checks to a coding agent (Claude Code, Codex, OpenCode, Cursor) over MCP, on stdio.

    The agent can read the checks, have them replayed in a browser, and read how the last run ended.
    It cannot approve or edit a check. Add it to an agent with, for Claude Code:
    `claude mcp add contexer -- contexer mcp`.
    """
    # stdout carries the protocol and nothing else, so this command prints nothing itself.
    from contexer.integrations.mcp_server import serve

    if not project_dir.is_dir():
        # An agent's settings that name a folder that is gone would otherwise get a server with nothing in it.
        typer.echo(f"contexer mcp: the folder {project_dir} does not exist.", err=True)
        raise typer.Exit(code=2)
    try:
        serve(project_dir)
    except KeyboardInterrupt:
        raise typer.Exit(code=130) from None
