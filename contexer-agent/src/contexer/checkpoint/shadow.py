"""Per-attempt snapshots in a private git repository.

The snapshot repository lives at ``.contexer/shadow.git`` with the project as
its work tree, so it:

* works for directories that are not git repositories at all;
* never touches the user's own ``.git``, branches, index or stash;
* captures edits however they were made (agent tools, shell commands,
  package installs), because it reads the files, not an agent's log.

Restoring never deletes ignored files (``.env``, ``node_modules``): they are
never part of a snapshot. Files created after the snapshot that are *not*
ignored are removed, which is what makes a revert a real revert.
"""

from __future__ import annotations

import contextlib
import fnmatch
import os
import re
import subprocess
from pathlib import Path

from contexer.procutil import REPOSITORY_TOKENS, run_to_the_end

SHADOW_DIR = Path(".contexer") / "shadow.git"

# Files that hold a project's secrets, by name, as git ignore patterns. The one list: what is kept out of a
# snapshot, what the coding agent is not shown in the list of files, and what OpenCode is told to refuse.
SECRET_FILES = (".env", ".env.local", ".env.*.local", ".dev.vars")
# Folders that a coding agent's own tools write into a project, at any depth. None is the agent's work, and each
# can hold what a signed-in page showed, so none reaches a snapshot, a diff, a revert or a hand-over.
TOOL_LEFTOVERS = (
    ".playwright-mcp",  # the Playwright MCP server: page-*.yml (the page as text) and console-*.log. Seen pushed to a public repository
    "playwright-report",  # Playwright's test runner: an HTML report with the screenshots and traces in it
    "test-results",  # Playwright's test runner: traces, screenshots and videos of each test
)
# Not here: .opencode/. `contexer init --agent opencode` writes .opencode/plugins/contexer.js, which is the project's to commit.

# Heavy or generated directories that should never be snapshotted, even in a
# project with no .gitignore of its own.
DEFAULT_EXCLUDES = (
    "/.contexer/",
    "node_modules/",
    ".next/",
    ".nuxt/",
    ".svelte-kit/",
    ".turbo/",
    ".vercel/",
    ".cache/",
    "dist/",
    "coverage/",
    ".venv/",
    "venv/",
    "__pycache__/",
    "*.log",
    # Files that hold secrets or local data. A project with no .gitignore still must not lose them on a revert,
    # and they must never reach a diff, a prompt or a pull request.
    *SECRET_FILES,
    "*.db",
    "*.sqlite",
    "*.sqlite3",
    *(f"{folder}/" for folder in TOOL_LEFTOVERS),
)
# Paths git ignored at some snapshot of this project. Once here, a path stays out of every later snapshot.
_FROZEN_FILE = "contexer-frozen"
_MAX_FROZEN = 5000
# There once the person's own repository has been asked what it ignores (``_freeze_ignored``).
_ASKED_FILE = "contexer-asked-repository"
# What a run may be called where its snapshots are listed or dropped: one ref-name component, nothing git reads as a pattern.
_RUN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_PRUNE_PROGRAM = "gc.recentObjectsHook"

_IDENTITY = {
    "GIT_AUTHOR_NAME": "contexer",
    "GIT_AUTHOR_EMAIL": "contexer@localhost",
    "GIT_COMMITTER_NAME": "contexer",
    "GIT_COMMITTER_EMAIL": "contexer@localhost",
}


class SnapshotError(Exception):
    """A git operation on the snapshot repository failed."""


def is_secret_file(name: str) -> bool:
    """True when a file of this name holds secrets (``SECRET_FILES``). ``.env.example`` does not."""
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_FILES)


def left_out(name: str) -> bool:
    """True when ``DEFAULT_EXCLUDES`` covers ``name``: a secret, local data, or a folder of installed code.

    ``name`` is a path in the project with forward slashes. The one reading of the list outside git: what
    the Intent agent is not shown of the reset command's files, and what a check may not upload.
    """
    # Compared in lower case: on Windows and macOS `.ENV` opens `.env`.
    *folders, file = name.lower().split("/")
    for pattern in DEFAULT_EXCLUDES:
        wanted = pattern.strip("/").lower()
        if pattern.endswith("/"):
            within = folders[:1] if pattern.startswith("/") else folders
            if any(fnmatch.fnmatchcase(folder, wanted) for folder in within):
                return True
        elif any(fnmatch.fnmatchcase(part, wanted) for part in (*folders, file)):
            return True
    return False


def unsafe_work_tree(path: str | Path) -> str | None:
    """Why ``path`` must not be snapshotted, if it must not: a home folder or a drive root holds far
    more than an app, and a snapshot would copy all of it."""
    resolved = Path(path).resolve()
    if resolved == Path(resolved.anchor):
        return f"{resolved} is the root of a drive"
    if resolved == Path.home().resolve():
        return f"{resolved} is your home folder"
    return None


class ShadowRepo:
    """Snapshots and restores one project directory."""

    def __init__(self, project_dir: str | Path) -> None:
        self.work_tree = Path(project_dir).resolve()
        self.git_dir = self.work_tree / SHADOW_DIR

    # -- public API ---------------------------------------------------------------

    def snapshot(self, ref: str | None = None, message: str = "contexer snapshot") -> str:
        """Record the current files; return the snapshot's commit id."""
        self._ensure()
        self._stage()
        tree = self._git("write-tree").strip()
        commit = self._git("commit-tree", tree, "-m", message).strip()
        if ref:
            self._git("update-ref", f"refs/contexer/{ref}", commit)
        return commit

    def tree(self) -> str:
        """The id of the current files as a tree: the same files give the same id. Records no snapshot."""
        self._ensure()
        self._stage()
        return self._git("write-tree").strip()

    def restore(self, commit: str) -> None:
        """Make the work tree match ``commit`` (ignored files are left alone)."""
        self._ensure()
        # Index the current state first so files created since the snapshot
        # are known to git and get removed by the reset.
        self._stage()
        self._git("read-tree", "-u", "--reset", commit)

    def resolve(self, ref: str) -> str | None:
        """The commit a snapshot ref (``<run>/<n>``) points to, if it exists."""
        if not (self.git_dir / "HEAD").is_file():
            return None
        try:
            return self._git("rev-parse", "--verify", "--quiet", f"refs/contexer/{ref}^{{commit}}").strip() or None
        except SnapshotError:
            return None

    def changed_paths(self, a: str, b: str) -> list[str]:
        out = self._git("diff", "--no-ext-diff", "--no-textconv", "--name-only", "--no-renames", a, b)
        return [line for line in out.splitlines() if line]

    def read_file(self, commit: str, path: str, max_bytes: int = 1_000_000) -> str | None:
        """The text of ``path`` as snapshot ``commit`` recorded it; None when it was not a file there, or is larger.

        For what must be read as it was before a coding agent's turn, whatever the agent wrote since.
        A link is not followed: the snapshot holds where it points, not a file.
        """
        try:
            listed = self._git("ls-tree", "-l", commit, "--", path).strip()
            mode, kind, blob, size = listed.split("\t")[0].split()
            if kind != "blob" or mode not in ("100644", "100755") or int(size) > max_bytes:
                return None
            return self._git("cat-file", "blob", blob)
        except (SnapshotError, ValueError):
            return None

    def diff(self, a: str, b: str, max_chars: int = 200_000) -> str:
        text = self._git("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--stat", "--patch", a, b)
        return cut_diff(text, max_chars)

    def run_refs(self, run: str) -> list[str]:
        """The snapshots one run owns, as ``<run>/<name>``. A run is named exactly: never a pattern, never a path."""
        if not _RUN_NAME.fullmatch(run):
            raise SnapshotError(f"'{run}' is not the name of a run")
        if not (self.git_dir / "HEAD").is_file():
            return []
        prefix = f"refs/contexer/{run}/"
        listed = self._git("for-each-ref", "--format=%(refname)", prefix).splitlines()
        return sorted(ref.removeprefix("refs/contexer/") for ref in listed if ref.startswith(prefix))

    def drop_run(self, run: str) -> int:
        """Forget one run's snapshots; return how many there were. The space comes back at the next :meth:`collect`."""
        refs = self.run_refs(run)
        for ref in refs:
            self._git("update-ref", "-d", f"refs/contexer/{ref}")
        return len(refs)

    def collect(self) -> None:
        """Delete what no remaining snapshot needs. ``gc.auto`` is 0, so nothing else ever does this."""
        if not (self.git_dir / "HEAD").is_file():
            return
        # `gc.recentObjectsHook` names a program that git starts while pruning, and no command-line setting
        # turns it off. Contexer never sets it, so one found in this repository's config was planted: remove it.
        if self._configured(_PRUNE_PROGRAM):
            with contextlib.suppress(SnapshotError):
                self._git("config", "--local", "--unset-all", _PRUNE_PROGRAM)
            if self._configured(_PRUNE_PROGRAM):
                raise SnapshotError(f"{_PRUNE_PROGRAM} is set in your git configuration; nothing was collected")
        self._git("gc", "--prune=now", "--quiet")

    def _configured(self, key: str) -> bool:
        try:
            return bool(self._git("config", "--get-all", key).strip())
        except SnapshotError:  # git config exits 1 for a key that is not set
            return False

    # -- internals ----------------------------------------------------------------

    def _ensure(self) -> None:
        if (self.git_dir / "HEAD").is_file():
            return
        unsafe = unsafe_work_tree(self.work_tree)
        if unsafe:
            raise SnapshotError(f"{unsafe}; run Contexer in your app's folder")
        from contexer.contract.store import ensure_contexer_dir

        ensure_contexer_dir(self.work_tree)  # keeps shadow.git out of the user's repo
        self._git("init", "--quiet")
        # Byte-exact snapshots: no line-ending conversion on restore.
        self._git("config", "core.autocrlf", "false")
        self._git("config", "core.safecrlf", "false")
        self._git("config", "core.longpaths", "true")
        self._git("config", "gc.auto", "0")
        exclude = self.git_dir / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("\n".join(DEFAULT_EXCLUDES) + "\n", encoding="utf-8")

    def _freeze_ignored(self) -> None:
        """Keep out of this and every later snapshot whatever git ignores right now.

        The shadow repository reads the project's own ``.gitignore``. A coding agent can edit that file,
        and without this, a path it un-ignores (``.env``, a data folder) would be snapshotted: its
        contents would enter the diff, the prompts and a pull request, and a revert to an earlier
        snapshot would delete it from disk. The first snapshot of a run is taken before the agent
        starts, so what the person ignored is frozen then, and the list only grows.
        """
        info = self.git_dir / "info"
        frozen_file = info / _FROZEN_FILE
        known = frozenset(frozen_file.read_text(encoding="utf-8").splitlines()) if frozen_file.is_file() else frozenset()
        self._refresh_excludes(known)
        listed = self._git("ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z")
        now = {_as_pattern(path) for path in listed.split("\0") if path}
        above = self._ignored_by_repository()
        now |= {_as_pattern(path) for path in above or ()}
        if not (now <= known or len(known) >= _MAX_FROZEN):
            frozen = sorted(known | now)[:_MAX_FROZEN]
            frozen_file.write_text("\n".join(frozen) + "\n", encoding="utf-8")
            (info / "exclude").write_text("\n".join([*DEFAULT_EXCLUDES, *frozen]) + "\n", encoding="utf-8")
        if above is not None and not (info / _ASKED_FILE).is_file():
            # A snapshot repository made before the person's repository was asked may hold these files already.
            # Forgotten once, not deleted: a file the run itself made and then ignored stays in its snapshots.
            for start in range(0, len(above), 200):
                named = [f":(literal){path}" for path in above[start : start + 200]]
                self._git("rm", "--cached", "-r", "--force", "--quiet", "--ignore-unmatch", "--", *named)
            (info / _ASKED_FILE).write_text("", encoding="utf-8")

    def _ignored_by_repository(self) -> list[str] | None:
        """What the person's own repository ignores in the project folder; None when there is none to ask.

        The snapshot repository reads the ignore files inside the project and no others. In a project that
        is a folder of a larger repository, the ``.gitignore`` above it and that repository's
        ``.git/info/exclude`` were never seen. Seen with a build folder and a local secrets file ignored at
        the top: both were in the run's diff, went to a model with it, and stopped the hand-over at `git add`.

        None too when the project folder itself is ignored there (a demo in a scratch folder): git has
        no answer for that, and the repository's rules say nothing about the files inside.
        """
        listed = self._ask_repository("ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z")
        if listed is None:
            return None
        paths = [path for path in listed.split("\0") if path and not path.startswith(".contexer/")]
        folders = [path for path in paths if path.endswith("/")]
        # Git names a folder too when every file in it is ignored one by one, and then names those files as
        # well. Only a folder that a rule names is left out whole: a file the agent adds to the other is the run's.
        by_rule = set((self._ask_repository("check-ignore", "--stdin", "-z", given="\0".join(folders)) or "").split("\0")) if folders else set()
        return [
            path
            for path in paths
            if not path.endswith("/") or path in by_rule or not any(other != path and other.startswith(path) for other in paths)
        ]

    def _ask_repository(self, *args: str, given: str | None = None) -> str | None:
        """What git prints in the person's own repository, which is only read; None when it fails or there is none.

        The coding agent can write to that repository's settings, so no program they name is started
        (``_NO_PROGRAMS``), and the repository's tokens are not in the environment.
        """
        env = {name: value for name, value in os.environ.items() if name not in REPOSITORY_TOKENS}
        try:
            proc = run_to_the_end(
                ["git", *_NO_PROGRAMS, *args],
                cwd=self.work_tree,
                env=env,
                input=given,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return proc.stdout if proc.returncode == 0 else None

    def _stage(self) -> None:
        """Put the files as they are now into the index, except what is left out."""
        self._freeze_ignored()
        self._git("add", "--all", "--", ".")

    def _refresh_excludes(self, known: frozenset[str]) -> None:
        """Give a snapshot repository that an earlier version made the list of today (``DEFAULT_EXCLUDES``).

        The list is written when the repository is made, and the project a leak was found in already had one.
        What an earlier run recorded in a folder that is now left out is forgotten, not deleted: the files
        stay on disk, and no later diff or revert sees them.
        """
        exclude = self.git_dir / "info" / "exclude"
        try:
            lines = exclude.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        if lines[: len(DEFAULT_EXCLUDES)] == list(DEFAULT_EXCLUDES):
            return
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("\n".join([*DEFAULT_EXCLUDES, *sorted(known)]) + "\n", encoding="utf-8")
        inside = [f":(glob)**/{folder}/**" for folder in TOOL_LEFTOVERS]
        self._git("rm", "--cached", "-r", "--force", "--quiet", "--ignore-unmatch", "--", *inside)

    def _git(self, *args: str) -> str:
        env = dict(os.environ)
        env.update(_IDENTITY)
        env["GIT_DIR"] = str(self.git_dir)
        env["GIT_WORK_TREE"] = str(self.work_tree)
        env.pop("GIT_INDEX_FILE", None)
        try:
            # Ctrl+C in the terminal must not end a git that is putting files back (procutil.run_to_the_end).
            proc = run_to_the_end(
                ["git", *_NO_PROGRAMS, *args],
                cwd=self.work_tree,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SnapshotError(f"git {args[0]} failed: {exc}") from exc
        if proc.returncode != 0:
            raise SnapshotError(f"git {' '.join(args[:2])} failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return proc.stdout


_FILE_START = re.compile(r"^diff --git ", re.MULTILINE)
_NEW_PATH = re.compile(r"^\+\+\+ b/(.+?)\t?$", re.MULTILINE)
_OLD_PATH = re.compile(r"^--- a/(.+?)\t?$", re.MULTILINE)
_HEADER_PATH = re.compile(r"^diff --git a/.+? b/(.+)$", re.MULTILINE)
# A file named by what failed is shown in part when it does not fit whole, if at least this much room is left.
_MIN_PART = 400
_MAX_NAMED = 20


def cut_diff(diff: str, max_chars: int, mentioned_in: str = "") -> str:
    """``diff`` in about ``max_chars``, cut by file, and saying which files are missing.

    A diff cut at a character count keeps whatever git listed first, which is the alphabet's choice and
    often a lock file. Here the files whose names appear in ``mentioned_in`` (the page's errors, the
    server log, the steps that failed) come first, then the rest from the smallest up, each whole. A
    mentioned file that does not fit is shown in part. A diff that fits is returned as it is.
    """
    if len(diff) <= max_chars:
        return diff
    starts = [match.start() for match in _FILE_START.finditer(diff)]
    if not starts:
        return diff[:max_chars] + "\n... (cut short)\n"
    files = [(_changed_path(diff[a:b]), diff[a:b]) for a, b in zip(starts, [*starts[1:], len(diff)], strict=True)]
    mentioned = mentioned_in.replace("\\", "/")
    first = [item for item in files if _mentions(mentioned, item[0])]
    rest = sorted((item for item in files if item not in first), key=lambda item: len(item[1]))
    kept = [diff[: starts[0]][: max_chars // 4]]  # the --stat list of everything that changed
    room = max_chars - len(kept[0])
    left_out: list[str] = []
    cut_short: list[str] = []
    ordered = [*first, *rest]
    for position, (path, text) in enumerate(ordered):
        if len(text) <= room:
            kept.append(text)
            room -= len(text)
        elif position < len(first) and room >= _MIN_PART:
            # Half of what is left, so that the files after it are not all lost to one.
            part = room if position == len(ordered) - 1 else room // 2
            kept.append(text[:part].rstrip("\n") + "\n")
            room -= part
            cut_short.append(path)
        else:
            left_out.append(path)
    notes = [f"{label}: {_named(paths)}" for label, paths in (("cut short", cut_short), ("left out to fit", left_out)) if paths]
    return "".join(kept) + f"... ({'; '.join(notes)})\n"


def _changed_path(section: str) -> str:
    for pattern in (_NEW_PATH, _OLD_PATH, _HEADER_PATH):
        match = pattern.search(section)
        if match:
            return match.group(1).strip().strip('"')
    return "a file"


def _mentions(text: str, path: str) -> bool:
    """True when ``text`` names the file: by its path, or by its file name standing on its own."""
    if not text or not path:
        return False
    name = path.rsplit("/", 1)[-1]
    return path in text or re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", text) is not None


def _named(paths: list[str]) -> str:
    unique = list(dict.fromkeys(paths))
    more = f" and {len(unique) - _MAX_NAMED} more" if len(unique) > _MAX_NAMED else ""
    return ", ".join(unique[:_MAX_NAMED]) + more


# The snapshot repository is a folder in the project, so the coding agent can write to it. These settings, given
# on the command line, win over anything written into its config: no hook, no file-system monitor and
# no signing program is ever started by a snapshot, a diff or a restore.
_NO_PROGRAMS = (
    "-c", f"core.hooksPath={os.devnull}",
    "-c", "core.fsmonitor=false",
    "-c", "commit.gpgSign=false",
    "-c", "core.pager=cat",
)  # fmt: skip


def _as_pattern(path: str) -> str:
    """One path, as git printed it, as an ignore pattern that matches that path and nothing else."""
    escaped = "".join(f"\\{char}" if char in "\\*?[]" else char for char in path)
    if escaped.endswith(" "):
        escaped = escaped[:-1] + "\\ "
    return "/" + escaped
