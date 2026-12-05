"""Child processes that are always stopped together with everything they spawn.

Dev servers and coding agents both start process trees (npm → node → workers,
claude → shells → tools). Stopping only the top process leaves the rest
running, holding ports and files. On Windows each tree goes into a
kill-on-close Job Object; on POSIX it gets its own session and is signalled
as a process group.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from contexer.appserver.winjob import KillOnCloseJob


_CMD = ["cmd.exe", "/d", "/s", "/c"]


def popen_args(argv: list[str]) -> list[str] | str:
    """What to hand ``Popen`` for ``argv``.

    ``cmd.exe /c`` parses its own command line, and ``subprocess`` would escape
    quotes inside a shell command as ``\\"``, which cmd does not understand, so
    a command such as ``"C:\\Program Files\\nodejs\\node.exe" server.js`` failed.
    With ``/s`` cmd strips one pair of outer quotes and runs the rest verbatim.
    """
    if sys.platform == "win32" and len(argv) == len(_CMD) + 1 and argv[: len(_CMD)] == _CMD:
        return f'{" ".join(_CMD)} "{argv[-1]}"'
    return argv


# Variables a hosting agent session sets for its own plumbing, or to tell tools an agent is driving.
# Contexer is often started from a coding agent's terminal; what it starts is not that session.
AGENT_SESSION_PREFIXES = ("CLAUDE_CODE_", "CLAUDE_AGENT_SDK_")
AGENT_SESSION_VARS = frozenset({"CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_PREVIEW_CLASSIFIER_FLOOR", "AI_AGENT"})


# Contexer's own tracing (crew/transcript.py). The app under test has no use for where Contexer sends its traces.
TRACING_PREFIX = "LANGFUSE_"


# Contexer pushes and opens the pull request itself. Nothing it starts needs a way into the repository: not
# the coding agent, and not the code that agent wrote (install scripts, the dev server, the reset command).
# Text from an issue reaches the agent's prompt, and in Actions these tokens can push and comment.
REPOSITORY_TOKENS = frozenset(
    {
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "CONTEXER_GITHUB_TOKEN",
        "ACTIONS_RUNTIME_TOKEN",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
        "ACTIONS_ID_TOKEN_REQUEST_URL",
    }
)


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for the app's own processes: the person's, without agent-session markers or repository tokens.

    The app runs code a coding agent just wrote (install scripts, the dev server, the reset command). It does not
    get what only Contexer was given: the keys and choices ``contexer setup`` saved, and the ``LANGFUSE_*`` tracing
    settings. A variable the person exported, or one the project's ``.env`` sets, still reaches it, model keys
    and ``[auth]`` credentials included. ``extra`` is what the project sets on purpose (``[app] env``) and is
    applied last.
    """
    from contexer.config.user import from_user_settings

    env = {
        name: value
        for name, value in without_agent_session(dict(os.environ)).items()
        if name not in REPOSITORY_TOKENS and not name.startswith(TRACING_PREFIX) and not from_user_settings(name)
    }
    env.update(extra or {})
    return env


def without_agent_session(env: dict[str, str]) -> dict[str, str]:
    """``env`` as a person's own terminal would have it: no markers of a hosting agent session."""
    return {
        name: value
        for name, value in env.items()
        if name not in AGENT_SESSION_VARS and not name.startswith(AGENT_SESSION_PREFIXES)
    }


class ProcessTree:
    """A ``Popen`` plus whatever is needed to stop its descendants."""

    def __init__(self, proc: subprocess.Popen[bytes], job: KillOnCloseJob | None) -> None:
        self.proc = proc
        self._job = job
        self._lock = threading.Lock()  # Ctrl+C may stop a tree while its worker thread is stopping it

    @property
    def pid(self) -> int:
        return self.proc.pid

    def poll(self) -> int | None:
        return self.proc.poll()

    def contains(self, pid: int) -> bool | None:
        """Whether ``pid`` is a process this tree started; ``None`` where that cannot be asked."""
        if sys.platform == "win32":
            job = self._job
            return job.contains(pid) if job is not None else None
        try:
            return os.getsid(pid) == self.proc.pid  # every tree is started as a session of its own
        except ProcessLookupError:
            return False
        except OSError:
            return None

    def kill(self, grace: float = 10.0) -> None:
        """Stop the whole tree; safe to call more than once, and from more than one thread."""
        with self._lock:
            self._kill(grace)

    def _kill(self, grace: float) -> None:
        proc = self.proc
        if proc.poll() is None:
            if sys.platform == "win32":
                if self._job is not None:
                    self._job.terminate()
                else:
                    subprocess.run(
                        ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
            else:
                _signal_group(proc.pid, signal.SIGTERM)
            over = time.monotonic() + grace
            try:
                proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                if sys.platform != "win32":
                    _signal_group(proc.pid, signal.SIGKILL)
                proc.kill()
                proc.wait(timeout=5)
            else:
                # A shell or npm ends at the first signal; what it started may handle that signal and go on.
                _end_group(proc.pid, over)
        if self._job is not None:
            self._job.close()
            self._job = None


def spawn_tree(
    argv: list[str],
    cwd: str | Path,
    env: dict[str, str] | None = None,
    *,
    stdin: Any = subprocess.DEVNULL,
) -> ProcessTree:
    """Start ``argv`` with merged stdout/stderr piped, in its own killable tree."""
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        # Start suspended: a process created before the job is attached stays outside it
        # forever, and cmd.exe can start its child (node → opencode serve) in that instant.
        kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW | _CREATE_SUSPENDED
        )
    else:
        kwargs["start_new_session"] = True
    proc: subprocess.Popen[bytes] = subprocess.Popen(  # pyright: ignore[reportAssignmentType]
        popen_args(argv),
        cwd=str(cwd),
        env=env,
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **kwargs,
    )
    job = None
    if sys.platform == "win32":
        try:
            job = _assign_to_job(proc)
        finally:
            _resume(proc)
    return ProcessTree(proc, job)


def run_tree(
    argv: list[str],
    cwd: str | Path,
    env: dict[str, str] | None = None,
    *,
    timeout: float,
    started: list[ProcessTree] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """``subprocess.run`` for a command that starts others: at the limit the whole tree is ended.

    ``subprocess.run(timeout=)`` kills the one process it started. Through a shell or npm's launcher the
    real command is a grandchild: on Windows it holds the pipe and ``run`` then reads to the command's end
    with no limit, and on POSIX it goes on running behind the caller. Here the limit ends everything the
    command started, and ``subprocess.TimeoutExpired`` carries what was printed until then.

    ``started`` is given the tree as soon as it runs, so a caller that stops waiting can end it.
    """
    tree = spawn_tree(argv, cwd, env)
    if started is not None:
        started.append(tree)
    try:
        output, _ = tree.proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        tree.kill(grace=3)
        try:
            output, _ = tree.proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            output = b""
        raise subprocess.TimeoutExpired(argv, timeout, output=output) from None
    finally:
        tree.kill(grace=1)
    return subprocess.CompletedProcess(argv, tree.proc.returncode, output or b"")


_CREATE_SUSPENDED = 0x00000004


def outside_ctrl_c() -> dict[str, Any]:
    """The keyword arguments that start a child where the terminal's Ctrl+C does not reach it.

    A terminal sends Ctrl+C to every process in its foreground group, not only to Contexer. On Windows a
    process group of its own has Ctrl+C turned off; on POSIX a session of its own has no terminal at all,
    so such a child can never ask a question there either.
    """
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def run_to_the_end(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """``subprocess.run`` for a command that Ctrl+C must not cut short: a git that is writing files or an index.

    Seen with a real press during a restore of 3,000 files: git died with it, 729 files were put back and
    2,271 were not. The command is started outside the terminal's Ctrl+C (``outside_ctrl_c``). Where the
    press raises KeyboardInterrupt in Python, that is raised once the command has ended: ``subprocess.run``
    would kill the child first, and a git that is killed leaves its ``index.lock`` behind. The command's own
    ``timeout`` still bounds it.
    """
    result: list[subprocess.CompletedProcess[Any]] = []
    failure: list[BaseException] = []

    def work() -> None:
        try:
            result.append(subprocess.run(argv, **outside_ctrl_c(), **kwargs))
        except BaseException as exc:  # handed to the caller as it is, a timeout included
            failure.append(exc)

    worker = threading.Thread(target=work, name="contexer-command", daemon=True)
    worker.start()
    pressed: KeyboardInterrupt | None = None
    while worker.is_alive():
        try:
            worker.join()
        except KeyboardInterrupt as exc:
            pressed = exc
    if pressed is not None:
        raise pressed
    if failure:
        raise failure[0]
    return result[0]


def _resume(proc: subprocess.Popen[bytes]) -> None:
    """Resume a process created suspended (subprocess keeps only its process handle, not the thread's)."""
    if sys.platform != "win32":  # only Windows starts the process suspended
        return
    import ctypes

    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
    status = ntdll.NtResumeProcess(ctypes.c_void_p(int(proc._handle)))  # type: ignore[attr-defined]
    if status != 0:
        proc.kill()
        raise OSError(f"could not resume the child process (NTSTATUS {status:#x})")


def _assign_to_job(proc: subprocess.Popen[bytes]) -> KillOnCloseJob | None:
    try:
        from contexer.appserver.winjob import KillOnCloseJob

        job = KillOnCloseJob()
        job.assign(int(proc._handle))  # type: ignore[attr-defined]
        return job
    except OSError:
        return None  # ProcessTree.kill falls back to taskkill /T


def _end_group(pid: int, over: float) -> None:
    """Give what is left of the process group until ``over`` (the end of the grace) to end, then SIGKILL it.

    Returns as soon as the group is empty, so stopping a tree that ends by itself takes no longer than
    before. Without this the grace ended when the top process did, and the rest was never killed.
    """
    if sys.platform == "win32":  # the job object ends every process of the tree at once
        return
    while time.monotonic() < over:
        try:
            os.killpg(pid, 0)  # signal 0 only asks whether the group still has a process
        except ProcessLookupError:
            return
        except PermissionError:
            pass
        time.sleep(0.05)
    _signal_group(pid, signal.SIGKILL)


def _signal_group(pid: int, sig: int) -> None:
    if sys.platform == "win32":  # process groups are signalled on POSIX; Windows uses the job object
        return
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass
