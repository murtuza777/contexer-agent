"""`[app] reset` runs before every check, so checks don't see each other's server-side data."""

import asyncio
import shutil
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from contexer.appserver import RunningApp
from contexer.appserver.reset import reset_command, run_reset
from contexer.cli import app
from contexer.evidence.rundir import RunDir
from contexer.gate.models import RunResult
from contexer.gate.session import VerificationSession
from tests.test_devserver import _pid_alive

FIXTURE = Path(__file__).resolve().parents[1] / "bench" / "fixtures" / "todo"
PYTHON = f'"{sys.executable}"'  # a path with spaces on many machines, so it must be quoted


def test_reset_command_fills_in_the_running_app() -> None:
    assert reset_command("curl -X POST {url}/api/reset", "http://127.0.0.1:5173/") == (
        "curl -X POST http://127.0.0.1:5173/api/reset"
    )
    assert reset_command("npm run db:reset -- --port {port}", "http://127.0.0.1:5173/") == (
        "npm run db:reset -- --port 5173"
    )


def test_run_reset_reports_success_failure_and_output(tmp_path: Path) -> None:
    (tmp_path / "ok.py").write_text("open('done.txt', 'w').write('1')\n", encoding="utf-8")
    (tmp_path / "bad.py").write_text("print('database is locked'); raise SystemExit(3)\n", encoding="utf-8")
    assert run_reset(f"{PYTHON} ok.py", tmp_path) is None
    assert (tmp_path / "done.txt").read_text() == "1"
    problem = run_reset(f"{PYTHON} bad.py", tmp_path)
    assert problem is not None and "exited with code 3" in problem and "database is locked" in problem


# A command that takes far longer than its limit: it says who it is, sleeps, and says it reached its end.
SLOW = (
    "import os, time\n"
    "open('slow.pid', 'w').write(str(os.getpid()))\n"
    "time.sleep(30)\n"
    "open('finished.txt', 'w').write('1')\n"
)
# `&&` keeps the shell waiting as the parent on every system, so the sleeper is a process the shell started.
SLOW_COMMAND = f"{PYTHON} slow.py && echo done"


def _gone(pid: int, within: float = 10.0) -> bool:
    deadline = time.monotonic() + within
    while _pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    return not _pid_alive(pid)


def test_the_limit_on_a_reset_ends_the_command_and_what_it_started(tmp_path: Path) -> None:
    """Proven on Windows: ``run_reset(timeout=3)`` on a 20 s command answered after 20.3 s, and the command ran
    to its end. The limit killed the shell, the real command held the pipe, and the read had no limit."""
    (tmp_path / "slow.py").write_text(SLOW, encoding="utf-8")

    started = time.monotonic()
    problem = run_reset(SLOW_COMMAND, tmp_path, timeout=3)
    took = time.monotonic() - started

    assert problem == f"`{SLOW_COMMAND}` did not finish within 3s"  # the sentence a person is shown did not change
    assert took < 20, f"the limit was 3s and the answer came after {took:.1f}s"
    assert _gone(int((tmp_path / "slow.pid").read_text())), "the reset command outlived its limit"
    assert not (tmp_path / "finished.txt").exists()


@pytest.mark.anyio
async def test_a_run_that_is_stopped_during_a_reset_ends_the_reset(todo_app: Path) -> None:
    """The reset runs in a worker thread. Cancelling the wait (the first Ctrl+C) left the command running,
    and the process then waited for it before it could end."""
    (todo_app / "slow.py").write_text(SLOW, encoding="utf-8")
    (todo_app / "contexer.toml").write_text(f"[app]\nreset = '{SLOW_COMMAND}'\n", encoding="utf-8")
    running = RunningApp(url="http://127.0.0.1:5173/", kind="static")
    reset = VerificationSession(todo_app, RunDir.create(todo_app)).reset_before_each(running)
    assert reset is not None

    task = asyncio.ensure_future(reset())
    deadline = time.monotonic() + 20
    while not (todo_app / "slow.pid").exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.2)  # the pid is written in full
    pid = int((todo_app / "slow.pid").read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _gone(pid), "the reset command went on after the run was stopped"
    assert not (todo_app / "finished.txt").exists()


@pytest.fixture
def todo_app(tmp_path: Path) -> Path:
    target = tmp_path / "todo"
    shutil.copytree(FIXTURE / "app", target, ignore=shutil.ignore_patterns("runs"))
    return target


def _replay(project: Path) -> tuple[int, RunResult]:
    result = CliRunner().invoke(app, ["replay", "--dir", str(project), "--trace", "off"])
    run = sorted((project / ".contexer" / "runs").iterdir())[-1]
    return result.exit_code, RunResult.model_validate_json((run / "result.json").read_text(encoding="utf-8"))


def test_reset_runs_before_every_check(todo_app: Path) -> None:
    (todo_app / "reset.py").write_text("open('resets.txt', 'a').write('x')\n", encoding="utf-8")
    (todo_app / "contexer.toml").write_text(f"[app]\nreset = '{PYTHON} reset.py'\n", encoding="utf-8")
    code, result = _replay(todo_app)

    assert code == 0, result.decision.reasons
    checks = sum(len(o.verification.criteria_results) for o in result.contracts if o.verification)
    assert (todo_app / "resets.txt").read_text() == "x" * checks


def test_a_failing_reset_blocks_the_checks_without_refuting_them(todo_app: Path) -> None:
    (todo_app / "reset.py").write_text("print('cannot reach the database'); raise SystemExit(1)\n", encoding="utf-8")
    (todo_app / "contexer.toml").write_text(f"[app]\nreset = '{PYTHON} reset.py'\n", encoding="utf-8")
    code, result = _replay(todo_app)

    assert code == 2 and result.decision.outcome == "needs_action"
    assert result.decision.refuted == 0
    assert any("[app] reset" in r and "cannot reach the database" in r for r in result.decision.reasons)
