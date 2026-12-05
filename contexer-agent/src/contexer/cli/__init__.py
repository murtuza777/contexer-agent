"""The ``contexer`` command: a Typer app.

It loads the environment (exported variables, then the nearest ``.env``, then
what ``contexer setup`` saved) and routes to the commands registered in
``gate_cli.register``: setup, demo, doctor, init, run, verify, contract, runs,
restore, replay, issue, models and bench. Those render through ``cli/term.py``.
"""

from __future__ import annotations

import sys
from typing import Any

import typer
from typer.core import TyperGroup

from contexer import __version__


def _configure_terminal_encoding() -> None:
    """Ensure standard streams use UTF-8 with graceful error replacement."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass



class _Commands(TyperGroup):
    """Every command, with one place where a contract that cannot be read is said.

    Most commands read the project's contracts (``run`` and ``test`` to replay or name the others), and a
    file that was cut off, or a ``.contexer`` that is a file, ended each of them in a traceback. Here it is
    the error's own sentence, what to do next, and exit code 3: the gate's "error", not a verdict on the app.
    """

    def invoke(self, ctx: Any) -> Any:
        from contexer.contract import ContractError

        try:
            return super().invoke(ctx)
        except ContractError as exc:
            from rich.console import Console

            from contexer.cli import term

            term.error(Console(stderr=True), "Stopped", str(exc), exc.next_step, 3)
            raise typer.Exit(code=3) from None


# ---------------------------------------------------------------------------
# Typer application
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="contexer",
    cls=_Commands,
    help=(
        "Proof that your coding agent is done: Contexer turns a goal into checks you approve, has your agent "
        "build it, and proves every check in a real browser. New here? Run `contexer setup`, then `contexer demo`."
    ),
    add_completion=False,
    no_args_is_help=True,
    rich_markup_mode="rich",
)


def _version_callback(value: bool) -> None:
    """Print version and exit when --version is passed."""
    if value:
        typer.echo(f"contexer v{__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        help="Show version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """Contexer — an autonomous agent harness for coding agents that owns "done".

    Commands such as ``verify``, ``replay`` and ``contract`` exit with a
    gate code: 0 pass, 1 fail, 2 needs action, 3 error.
    """
    _configure_terminal_encoding()
    from contexer.config.project import load_nearest_env
    from contexer.config.user import apply_user_settings

    # Precedence: exported variables, then the nearest .env, then `contexer setup`.
    load_nearest_env()
    apply_user_settings()


def _register_commands() -> None:
    from contexer.cli.gate_cli import register

    register(app)


_register_commands()


