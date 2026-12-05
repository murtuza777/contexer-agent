"""Ctrl+C in the terminal and the git that Contexer starts: the snapshot store's, and the hand-off's.

A terminal sends Ctrl+C to every process in its foreground group, so a git that Contexer started there
dies with the press, whatever Contexer's own handler does with it. Seen with a real console event during
a restore of 3,000 files: 729 put back, 2,271 left as the attempt wrote them.
"""

import _thread
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import contexer
from contexer import procutil
from contexer.checkpoint.shadow import ShadowRepo
from contexer.github import handoff

NEW_GROUP = 0x00000200  # CREATE_NEW_PROCESS_GROUP, which only Windows' subprocess module names
ON = {"win32": {"creationflags": NEW_GROUP}, "linux": {"start_new_session": True}, "darwin": {"start_new_session": True}}


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every ``subprocess.run`` is recorded with its keyword arguments, and starts nothing."""
    seen: list[dict[str, Any]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        seen.append({"argv": argv, **kwargs})
        return subprocess.CompletedProcess(argv, 0, stdout="" if kwargs.get("text") else b"", stderr="" if kwargs.get("text") else b"")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", NEW_GROUP, raising=False)
    return seen


def _as_if_on(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(procutil, "sys", SimpleNamespace(platform=platform))


def _outside(call: dict[str, Any]) -> dict[str, Any]:
    return {name: call[name] for name in ("creationflags", "start_new_session") if name in call}


@pytest.mark.parametrize("platform", sorted(ON))
def test_the_snapshot_stores_git_is_started_outside_the_terminals_ctrl_c(
    platform: str, started: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _as_if_on(monkeypatch, platform)

    ShadowRepo(tmp_path)._git("read-tree", "-u", "--reset", "HEAD")

    assert len(started) == 1 and started[0]["argv"][0] == "git" and "read-tree" in started[0]["argv"]
    assert _outside(started[0]) == ON[platform]
    assert started[0]["timeout"] == 300  # still bounded


@pytest.mark.parametrize("platform", sorted(ON))
def test_the_hand_offs_git_in_the_checkout_is_started_outside_the_terminals_ctrl_c(
    platform: str, started: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _as_if_on(monkeypatch, platform)

    handoff._run_git(tmp_path, ("add", "--all", "--", "app.js"), 120)
    handoff._git_in(tmp_path, b"data", "hash-object", "-w", "--stdin")
    handoff._git_raw(tmp_path, "read-tree", "HEAD", index=tmp_path / "index")

    assert [call["argv"][0] for call in started] == ["git", "git", "git"]
    assert [_outside(call) for call in started] == [ON[platform]] * 3
    assert all(call["env"]["GIT_TERMINAL_PROMPT"] == "0" for call in started)  # and none of them asks on a terminal


@pytest.mark.parametrize("platform", sorted(ON))
def test_git_that_talks_to_the_remote_keeps_the_terminal(
    platform: str, started: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A push over ssh may ask for the key's passphrase, and ssh asks on the terminal. A push that Ctrl+C
    ends loses nothing: the commit is on the local branch, and the hand-over says to push it."""
    _as_if_on(monkeypatch, platform)

    handoff._run_git(tmp_path, ("push", "--quiet", "origin", "contexer/x"), 180, tokens=True)

    assert len(started) == 1 and _outside(started[0]) == {}


def test_a_ctrl_c_that_python_raises_waits_for_the_command_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """Where Ctrl+C raises KeyboardInterrupt (the hand-off, `contexer restore`), ``subprocess.run`` kills
    its child before it lets the exception out. A git killed that way cannot remove its ``index.lock``."""
    ended: list[float] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        time.sleep(0.5)
        ended.append(time.monotonic())
        return subprocess.CompletedProcess(argv, 0, stdout="done", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    press = threading.Timer(0.1, _thread.interrupt_main)  # the press, as Python's own handler takes it
    press.start()

    try:
        with pytest.raises(KeyboardInterrupt):
            procutil.run_to_the_end(["git", "read-tree"], timeout=30)
            time.sleep(2)  # only reached when the press was late: it is raised here, still after the command
    finally:
        press.cancel()  # a press after this test would stop pytest itself
        press.join()

    assert len(ended) == 1 and time.monotonic() >= ended[0]


def test_what_the_command_returned_or_raised_comes_back_as_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "slow" in argv:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 3, stdout="out", stderr="err")

    monkeypatch.setattr(subprocess, "run", run)

    done = procutil.run_to_the_end(["git", "status"], timeout=5, text=True)
    assert (done.returncode, done.stdout, done.stderr) == (3, "out", "err")
    with pytest.raises(subprocess.TimeoutExpired):
        procutil.run_to_the_end(["git", "slow"], timeout=5)


# -- a real press, on a console of its own (Windows) ------------------------------------------------------

FILES = 300
# Runs on a console of its own, so the presses reach nothing but this script and the git it starts.
# Ctrl+C is pressed every 20 ms for as long as the restore runs: every git of the restore is running at a press.
_CHILD = r"""
import ctypes, json, signal, sys, threading, time
from pathlib import Path

from contexer.checkpoint.shadow import ShadowRepo, SnapshotError

project, report, files = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])


def write_all(version):
    for i in range(files):
        (project / "src" / f"file{i}.txt").write_text(f"version {version} line {i}\n" * 20, encoding="utf-8")


def at_version(version):
    return sum(1 for i in range(files) if (project / "src" / f"file{i}.txt").read_text(encoding="utf-8").startswith(f"version {version}"))


kernel32 = ctypes.windll.kernel32
kernel32.SetConsoleCtrlHandler(None, 0)  # a terminal starts a program with Ctrl+C on; whatever started this may have turned it off
(project / "src").mkdir(parents=True)
write_all("A")
shadow = ShadowRepo(project)
found = shadow.snapshot("run/0", "the project as it was")
write_all("B")
shadow.snapshot("run/1", "attempt 1")

presses = []
signal.signal(signal.SIGINT, lambda *_: presses.append(1))  # as the run's own handler does once a stop is under way
over = threading.Event()


def press():
    while not over.is_set():
        kernel32.GenerateConsoleCtrlEvent(0, 0)  # CTRL_C_EVENT, to every process on this console
        time.sleep(0.02)


pressing = threading.Thread(target=press, daemon=True)
pressing.start()
error = ""
try:
    shadow.restore(found)  # what the stop does: graph/endings.py
except SnapshotError as exc:
    error = str(exc)[:300]
over.set()
pressing.join()
time.sleep(0.3)
lock = project / ".contexer" / "shadow.git" / "index.lock"
report.write_text(json.dumps({"error": error, "put_back": at_version("A"), "presses": len(presses), "lock": lock.exists()}), encoding="utf-8")
"""


@pytest.mark.skipif(sys.platform != "win32", reason="a console Ctrl+C event is Windows'; the arguments are tested for every system above")
def test_ctrl_c_on_the_console_during_a_restore_leaves_every_file_put_back(tmp_path: Path) -> None:
    script, report, errors = tmp_path / "child.py", tmp_path / "report.json", tmp_path / "child.err"
    script.write_text(_CHILD, encoding="utf-8")
    info = subprocess.STARTUPINFO()  # type: ignore[attr-defined]
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW  # type: ignore[attr-defined]
    info.wShowWindow = 0  # hidden
    env = {**os.environ, "PYTHONPATH": str(Path(contexer.__file__).resolve().parents[1])}
    with errors.open("w", encoding="utf-8") as out:
        subprocess.run(
            [sys.executable, str(script), str(tmp_path / "project"), str(report), str(FILES)],
            creationflags=subprocess.CREATE_NEW_CONSOLE,  # type: ignore[attr-defined]
            startupinfo=info, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env,
            timeout=120,  # a restore of 300 files takes about a second; this only keeps a hang out of the suite
        )  # fmt: skip
    assert report.is_file(), errors.read_text(encoding="utf-8")[-1500:]
    seen = json.loads(report.read_text(encoding="utf-8"))
    if not seen["presses"]:
        pytest.skip("this machine gave the child no console to press Ctrl+C on")

    assert seen["error"] == ""
    assert seen["put_back"] == FILES
    assert not seen["lock"]
