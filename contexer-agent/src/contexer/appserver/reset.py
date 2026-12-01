"""``[app] reset``: put the app's server-side data back before each check.

Every check gets a fresh browser, but they all talk to the same running app,
so data one check saves on the server (a message, an order, a user) is still
there for the next. A reset command, such as ``npm run db:reset`` or
``curl -X POST {url}/api/test/reset``, makes each check start from the same
data. It must leave the ``[auth]`` test account in place.
"""

from __future__ import annotations

import re
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urlparse

from contexer.appserver.detect import shell_argv
from contexer.checkpoint.shadow import DEFAULT_EXCLUDES
from contexer.procutil import child_env, popen_args

RESET_TIMEOUT_SECONDS = 120.0


def reset_command(template: str, url: str) -> str:
    """Fill ``{url}`` (no trailing slash) and ``{port}`` from the running app."""
    port = urlparse(url).port
    return template.replace("{url}", url.rstrip("/")).replace("{port}", str(port or ""))


# How much of a file the reset command names is shown to the Intent agent, and of how many files.
START_DATA_CHARS = 4000
START_DATA_FILES = 2
_WORD = re.compile(r"""[^\s"'=<>|;&()]+""")


def starting_data(project: Path, template: str | None) -> str:
    """The reset command and the files in the project it names: the data every check starts from.

    Seen in a field test: the goal quoted sentences with the values of the seeded test account
    ("HbA1c of 6.1 % ..."), the seed file was named in ``[app] reset``, and the Intent agent, never shown
    it, wrote the sentences as templates no check could expect. A word of the command is read as a file
    only when it is an existing file under the project, and never when the snapshots leave it out as a
    secret or as local data (``.env``, ``*.db``; ``checkpoint/shadow.py``). The command is not run here.
    """
    command = (template or "").strip()
    if not command:
        return ""
    parts = [
        "Before every check the project runs this command to put the app's data back, so what it loads is "
        "the data every check starts from:",
        f"  {command}",
    ]
    for name, path in _named_files(Path(project), command)[:START_DATA_FILES]:
        try:
            text = path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            continue
        if "\x00" in text:  # not a text file
            continue
        cut = f"\n[cut: the first {START_DATA_CHARS} of {len(text)} characters]" if len(text) > START_DATA_CHARS else ""
        parts += ["", f"{name}, which the command names:", text[:START_DATA_CHARS].rstrip() + cut]
    return "\n".join(parts)


def _named_files(project: Path, command: str) -> list[tuple[str, Path]]:
    """The words of ``command`` that are files inside ``project``, as (path in the project, file)."""
    root = project.resolve()
    found: dict[str, Path] = {}
    for word in _WORD.findall(command):
        if ":" in word[2:]:  # past a drive letter a colon names a stream of a file on Windows, or it is no path
            continue
        try:
            path = (root / word).resolve()
            inside = path.is_relative_to(root) and path.is_file()
        except (OSError, ValueError):  # a word no path can be made of
            continue
        if not inside:
            continue
        name = path.relative_to(root).as_posix()
        if not _left_out(name):
            found.setdefault(name, path)
    return list(found.items())


def _left_out(name: str) -> bool:
    """True when the snapshots' default excludes cover ``name``: a secret, local data, or a folder of installed code."""
    # Compared in lower case: on Windows and macOS `.ENV` opens `.env`.
    *folders, file = name.lower().split("/")
    for pattern in DEFAULT_EXCLUDES:
        wanted = pattern.strip("/").lower()
        if pattern.endswith("/"):
            within = folders[:1] if pattern.startswith("/") else folders
            if any(fnmatchcase(folder, wanted) for folder in within):
                return True
        elif any(fnmatchcase(part, wanted) for part in (*folders, file)):
            return True
    return False


def run_reset(
    command: str,
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout: float = RESET_TIMEOUT_SECONDS,
) -> str | None:
    """Run the reset command; ``None`` when it succeeded, else why it did not."""
    try:
        proc = subprocess.run(
            popen_args(shell_argv(command)),
            cwd=str(cwd),
            env=child_env(env),  # the command is the project's, the code it runs may be the agent's
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"`{command}` did not finish within {timeout:.0f}s"
    except OSError as exc:
        return f"`{command}` could not start: {exc}"
    if proc.returncode != 0:
        tail = proc.stdout.decode("utf-8", errors="replace").strip()[-300:]
        return f"`{command}` exited with code {proc.returncode}" + (f": {tail}" if tail else "")
    return None
