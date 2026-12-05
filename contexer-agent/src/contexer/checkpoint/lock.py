"""One run at a time in a project.

Two runs in one folder share the snapshot repository and the files. One
run's revert would wipe what the other's coding agent is writing. The lock
is a file with the process id of the run that holds it and the time that
process started; a lock whose process is gone, or whose id now belongs to a
process that started at another time, is taken over. The file is created
with an exclusive open, so of two runs that start at the same moment exactly
one gets it.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

LOCK_FILE = Path(".contexer") / "run.lock"


class RunLocked(Exception):
    """Another run is working in this project."""


@contextlib.contextmanager
def run_lock(project_dir: str | Path, run: str = "") -> Iterator[None]:
    """Hold the project's run lock for the length of the block. Raises :class:`RunLocked` if a live run has it."""
    path = Path(project_dir).resolve() / LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    _take(path, json.dumps({"pid": os.getpid(), "run": run, "started": _started(os.getpid())}))
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


# A lock file that cannot be read and is younger than this is being written by a run that is starting.
_BEING_WRITTEN_SECONDS = 10.0


def _take(path: Path, body: str) -> None:
    """Create the lock file, or raise :class:`RunLocked`. Creating it is the test: there is no look-then-write."""
    for _ in range(2):
        try:
            handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            holder = _holder(path)
            if holder is not None and _still_running(holder):
                raise RunLocked(
                    f"run {holder.get('run') or '(unnamed)'} is already working in this project (process {_pid(holder)}). "
                    "Wait for it, or stop it with Ctrl+C in its terminal."
                ) from None
            if holder is None and _young(path):
                raise RunLocked("another run is starting in this project at this moment. Wait for it, or try again.") from None
            # Left by a process that is gone. Remove it only if it is still the file that was judged.
            if _holder(path) == holder:
                with contextlib.suppress(OSError):
                    path.unlink()
            continue
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(body)
        return
    raise RunLocked("another run took this project's lock at the same moment. Wait for it, or try again.")


def _young(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < _BEING_WRITTEN_SECONDS
    except OSError:
        return False


def _pid(holder: dict[str, object]) -> int:
    try:
        return int(str(holder.get("pid") or 0))
    except ValueError:
        return 0


def _holder(path: Path) -> dict[str, object] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _still_running(holder: dict[str, object]) -> bool:
    """Whether the process that wrote the lock is still the one running under its id.

    A killed run leaves its lock, and the system gives the id to the next program that starts: the id alone
    then refused every run for as long as that program lived. The lock also says when its process started,
    and a process under the same id that started at another time is not the holder. A lock without that
    (an older version wrote it), or a system that cannot say, is judged by the id alone, as before.
    """
    pid = _pid(holder)
    if not _alive(pid):
        return False
    recorded = holder.get("started")
    if not recorded:
        return True
    now = _started(pid)
    return now is None or now == recorded


def _started(pid: int) -> str | None:
    """When the process ``pid`` started, as text that is the same each time it is asked; ``None`` if it cannot be told.

    Two processes that get the same id one after the other differ in this. Windows gives the creation time,
    Linux the start in clock ticks since this boot (with the boot's id), and elsewhere ``ps`` is asked, in
    one fixed language and time zone so that two terminals get the same words.
    """
    if pid <= 0:
        return None
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
                if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in (created, ended, kernel, user))):
                    return None
                return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
            finally:
                kernel32.CloseHandle(handle)
        if sys.platform.startswith("linux"):
            # The command's name is in brackets and may itself hold spaces and brackets; the start is the 20th field after it.
            fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()
            try:
                boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
            except OSError:
                boot = ""
            return f"{boot}:{fields[19]}"
        shown = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=10,
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
        )
        return " ".join(shown.stdout.split()) or None if shown.returncode == 0 else None
    except (OSError, IndexError, ValueError, subprocess.SubprocessError):
        return None


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        # os.kill(pid, 0) would END the process on Windows; ask for its exit code instead.
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
