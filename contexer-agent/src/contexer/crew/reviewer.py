"""The Reviewer: the diff is read before a person sees it.

A browser check proves what a user can see. It does not see a key pasted into
the source, a test that was switched off, or wrong logic on a path no check
walks. The review looks at the diff for those, from three sources that are
kept apart:

* ``prescan``: code reads the diff for a short list of patterns (a secret, a
  focused or skipped test, a deleted test file, removed assertions, a removed
  confirmation or validation, leftover debug code). No model.
  ``dependency_notes`` adds what a package registry says about each package
  the change adds to a manifest, and ``scope_notes`` the changed files that
  the goal and the plan never named.
* ``run_commands``: code runs the project's own ``test``, ``lint`` and
  ``typecheck`` scripts, with a time limit, and notes the ones that fail,
  the ones that did not finish and the ones that could not be run.
* the Reviewer agent: a model reads the diff and the code around it with
  read-only tools and writes what it thinks is wrong.

What code saw is ``backed``. What the model wrote is advice: it is shown to
the person, and it never changes a verdict. It starts a repair in one case:
a second call (the Prover, ``ask_for_tests``) wrote a unit test for the
note, code ran that test with the project's own test script and saw it
fail on an assertion (``crew/proofs.py``, ``prove_notes``), and a third
call that can only say no (the Referee, ``referee_tests``) did not find
that the goal leaves the test's expectation open. After the repair the same test is run
again (``settle_proofs``): it is kept when it passes, and dropped otherwise.
Nothing here can make a run pass or fail; the checks do that.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from contexer.checkpoint.shadow import cut_diff
from contexer.crew import proofs
from contexer.crew.base import AgentResult, AgentSpec, run_agent
from contexer.crew.budget import Budget
from contexer.crew.context_sources import ContextSource, context_section, stated_line
from contexer.crew.dependencies import Lookup, dependency_findings, registry_lookup
from contexer.crew.diagnoser import project_tools
from contexer.crew.proofs import Proof
from contexer.crew.untrusted import untrusted
from contexer.procutil import spawn_tree, without_agent_session

Severity = Literal["low", "medium", "high"]
Category = Literal["security", "tests", "debug", "logic", "convention", "other"]
Source = Literal["scan", "command", "reviewer"]
CommandStatus = Literal["passed", "failed", "timed_out", "not_run"]

MAX_NOTES = 20
MAX_EXPLANATION_CHARS = 500
# Seconds one project command may take; `[review] command_timeout` in contexer.toml changes it. It was 180
# until a run on a real app (2026-12-02): a suite of 250 vitest tests that takes 157 s on that laptop when it
# is idle was stopped at 180 s, with the dev server and a browser still up beside it. Ten minutes is almost
# four times that suite. A command that hangs costs the same ten minutes, once for each review.
DEFAULT_COMMAND_TIMEOUT = 600.0
# The package.json scripts that count as the project's own checks, in the order they are run.
COMMAND_SCRIPTS = ("test", "lint", "typecheck", "type-check")
DEFAULT_REVIEW_STEPS = 12
_TIMEOUT = 300.0
_MAX_DIFF_CHARS = 30_000
_MAX_OUTPUT_TAIL = 1_500
_PROMPT = Path(__file__).resolve().parent / "prompts" / "reviewer.md"
_SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


class ReviewNote(BaseModel):
    """One thing the review found. ``backed`` is set by code, never by a model."""

    file: str = ""
    line: int = 0
    severity: Severity = "low"
    category: Category = "other"
    explanation: str
    source: Source = "reviewer"
    backed: bool = False
    # For a command that failed or did not finish: the end of what it printed.
    evidence: str = ""
    # A project command that did not finish, or could not be run. It says what is not known, and it is
    # nothing the coding agent can fix (a slow test suite, npm missing), so it never starts a repair.
    unfinished: bool = False
    # The test a model handed in with the note, and what code saw when it ran it (crew/proofs.py).
    proof: Proof | None = None


class ProjectCommand(BaseModel):
    name: str
    argv: list[str]

    @property
    def shown(self) -> str:
        return f"npm run {self.name}"


class CommandRun(BaseModel):
    name: str
    command: str
    status: CommandStatus
    exit_code: int | None = None
    output_tail: str = ""
    seconds: float = 0.0
    # The time limit it was given, in seconds. None: it was not run, or a run.json older than this field.
    limit: float | None = None


class ReviewResult(BaseModel):
    notes: list[ReviewNote] = Field(default_factory=list)
    commands: list[CommandRun] = Field(default_factory=list)
    # "scan_only" when no model looked; otherwise how the Reviewer agent ended.
    status: str = "scan_only"
    steps: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cached: int = 0
    cost_usd: float | None = None
    model: str | None = None
    error: str = ""

    @property
    def blocking(self) -> list[ReviewNote]:
        """What a repair is asked to fix: seen by code, and worth a turn."""
        return blocking_notes(self.notes)

    @property
    def holds_pull_request(self) -> bool:
        return holds_pull_request(self.notes)


def blocking_notes(notes: Sequence[ReviewNote]) -> list[ReviewNote]:
    """What one repair turn is asked to fix: what code saw, above low, and something an edit can change.

    A project command that did not finish is none of that last kind (``unfinished``): it is said, it can
    hold a pull request, and it costs no turn.
    """
    return [n for n in notes if n.backed and n.severity != "low" and not n.unfinished]


def found_by(note: ReviewNote) -> str:
    """Who stands behind a note, as the report and the pull request say it."""
    if note.source != "reviewer":
        return "a program"
    proof = note.proof
    if proof is None or proof.status in ("unrun", "refused"):
        return "a model (advice)"
    if proof.status == "failed":
        return "a model, and a test it wrote that a program ran and saw fail"
    if proof.status == "still_fails":
        return "a model, and a test it wrote that still fails after the repair"
    if proof.status == "kept":
        return "a model wrote the test; a program saw it fail before the repair and pass after it"
    if proof.status == "passed":
        return "a model (advice; the test it wrote passed, so nothing backs it)"
    if proof.status == "set_aside":
        return "a model (advice; the test it wrote failed, and a second reading found the goal does not require it)"
    return "a model (advice; the test it wrote proved nothing)"


def holds_pull_request(notes: Sequence[ReviewNote]) -> bool:
    """A high-severity note, from any source, keeps a pull request a draft until a person has looked.

    It was security notes only, until a run on a real app passed every check by removing a "delete this?"
    confirmation and the note that said so was high, about logic, and held nothing. A draft does not say
    the work failed: the checks passed. It says: read this before merging.

    A project command that did not finish is such a note (``_command_notes``): the project's tests are
    not known to pass, and a person runs them before the pull request is marked ready.
    """
    return any(n.severity == "high" for n in notes)


def reviewer_prompt() -> str:
    return _PROMPT.read_text(encoding="utf-8")


# -- the scan --------------------------------------------------------------------------------------

_TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|specs?|e2e)(/|$)|\.(test|spec)\.[cm]?[jt]sx?$|(^|/)test_[^/]+\.py$|_test\.(py|go)$")
_KNOWN_SECRETS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("an AWS access key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("an API key (sk-...)", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("a GitHub token", re.compile(r"\b(ghp|gho|ghs|ghu)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}")),
    ("a Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
)
_ASSIGNED = re.compile(
    r"(?i)\b[\w.-]*(api[_-]?key|[a-z0-9]+[_-]key|secret|token|passwd|password|credential|private[_-]?key)[\w-]*[\"']?\s*[:=]\s*[\"'`]([^\"'`\s]{16,})[\"'`]"
)
_PLACEHOLDER = re.compile(r"(?i)example|placeholder|your[-_ ]|changeme|dummy|sample|test|fake|xxxx|\.\.\.|[<>{}$/\\ ]")
_FOCUSED = re.compile(r"\b(?:it|test|describe|context)\.only\s*\(|\b(?:fit|fdescribe)\s*\(")
_SKIPPED = re.compile(r"\b(?:it|test|describe|context)\.skip\s*\(|\b(?:xit|xdescribe|xtest)\s*\(|@pytest\.mark\.skip|@unittest\.skip")
_ASSERTION = re.compile(r"\bexpect\s*\(|\bassert\b|\bassert[A-Z]\w*\s*\(|\.should\b")
_CONFIRM = re.compile(r"\bconfirm\s*\(")
# What a pattern can know of a validation: a field that must be filled or has a length or a pattern, a call
# to something named like a validator (not `invalidate...`, which empties a cache), a ValidationError raised.
_VALIDATION = re.compile(
    r"\brequired\b|\b(?i:min|max)(?i:length)\b|\bpattern\s*=|\b(?!\w*[Ii]nvalid)\w*[Vv]alid\w*\s*\(|\braise\s+\w*ValidationError\b"
)
# Where a removed `required` is code or markup, and not a sentence in a document.
_CODE_PATH = re.compile(r"\.(?:[cm]?[jt]sx?|vue|svelte|astro|html?|ejs|hbs|erb|py|rb|php|go|java|cs)$")
_LOCK_FILES = frozenset(
    {"package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "poetry.lock", "uv.lock", "Pipfile.lock", "Cargo.lock", "go.sum"}
)
_MAX_SHOWN_LINES = 3
_MAX_SHOWN_CHARS = 100
_MAX_SHOWN_FILES = 8
_MAX_PLAN_TOKENS = 2_000
_DEBUG = re.compile(r"\bconsole\.(log|debug|trace)\s*\(|^\s*debugger\s*;?\s*$|\bbreakpoint\(\)|\bpdb\.set_trace\(\)")


def is_test_path(path: str) -> bool:
    return bool(_TEST_PATH.search(path.replace("\\", "/")))


class _FileDiff:
    def __init__(self, path: str) -> None:
        self.path = path
        self.deleted = False
        self.created = False
        self.added: list[tuple[int, str]] = []  # (line number in the new file, text)
        self.removed: list[tuple[int, str]] = []  # (line number in the old file, text)


def _parse(diff: str) -> list[_FileDiff]:
    files: list[_FileDiff] = []
    current: _FileDiff | None = None
    old_path = ""
    old_line = new_line = 0
    old_side = False
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            current, old_path, old_side = None, "", False
        elif raw.startswith("--- "):
            old_path = _path(raw[4:])
            current, old_side = None, True
        elif raw.startswith("+++ "):
            new_path = _path(raw[4:])
            current = _FileDiff(new_path or old_path)
            current.deleted = not new_path
            current.created = old_side and not old_path
            files.append(current)
        elif raw.startswith("@@"):
            match = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", raw)
            old_line, new_line = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
        elif current is None:
            continue
        elif raw.startswith("+"):
            current.added.append((new_line, raw[1:]))
            new_line += 1
        elif raw.startswith("-"):
            current.removed.append((old_line, raw[1:]))
            old_line += 1
        elif not raw.startswith("\\"):
            old_line += 1
            new_line += 1
    return files


def _path(side: str) -> str:
    """``a/src/x.js`` or ``b/src/x.js`` as ``src/x.js``; '' for /dev/null."""
    side = side.split("\t")[0].strip().strip('"')
    if side == "/dev/null":
        return ""
    return side[2:] if side[:2] in ("a/", "b/") else side


def changed_files(diff: str) -> list[str]:
    return list(dict.fromkeys(f.path for f in _parse(diff) if f.path))


def secret_kind(line: str) -> str:
    """What kind of secret ``line`` holds, or ''. The value itself is never returned."""
    for label, pattern in _KNOWN_SECRETS:
        if pattern.search(line):
            return label
    assigned = _ASSIGNED.search(line)
    if assigned is None:
        return ""
    value = assigned.group(2)
    mixed = any(c.isdigit() for c in value) and any(c.islower() for c in value) and any(c.isupper() for c in value)
    if not mixed or _PLACEHOLDER.search(value) or len(set(value)) < 8:
        return ""
    return f"a value assigned to something named like a secret (`{assigned.group(1)}`)"


def prescan(diff: str) -> list[ReviewNote]:
    """What code can see in the diff without a model. Every note is ``backed``: it is a fact about the diff."""
    notes: list[ReviewNote] = []
    files = _parse(diff)

    def add(file: str, line: int, severity: Severity, category: Category, explanation: str) -> None:
        notes.append(
            ReviewNote(file=file, line=line, severity=severity, category=category, explanation=explanation, source="scan", backed=True)
        )

    for file in files:
        tests = is_test_path(file.path)
        if file.deleted:
            if tests:
                add(file.path, 0, "medium", "tests", "A test file was deleted. Tests are removed only when what they test is removed.")
            continue
        name = file.path.rsplit("/", 1)[-1]
        if name == ".env" or name.startswith(".env."):
            if not name.endswith((".example", ".sample", ".template")):
                add(file.path, 0, "high", "security", "An environment file is part of the change. They hold secrets and do not belong in a commit.")
            continue
        for line, text in file.added:
            found = secret_kind(text)
            if found:
                add(
                    file.path, line, "high", "security",
                    f"This line adds what looks like a secret: {found}. Read it from the environment instead, and "
                    "revoke the value if it is real.",
                )  # fmt: skip
                continue
            if tests and _FOCUSED.search(text):
                add(file.path, line, "medium", "tests", "A test is focused with `.only`, so the other tests in this file do not run.")
            elif tests and _SKIPPED.search(text):
                add(file.path, line, "medium", "tests", "A test is switched off with `skip`.")
            elif not tests and _DEBUG.search(text):
                add(file.path, line, "low", "debug", f"Leftover debug code: `{text.strip()[:80]}`.")
        if not tests:
            asked_before = [(line, text) for line, text in file.removed if _CONFIRM.search(text)]
            asks_now = sum(1 for _line, text in file.added if _CONFIRM.search(text))
            if len(asked_before) > asks_now:
                add(
                    file.path, 0, "medium", "logic",
                    f"{_counted(len(asked_before), 'confirmation')} the app asked before an action {_were(len(asked_before))} "
                    f"removed and {asks_now} added: {_shown(asked_before)}. If a check could not get past it, the "
                    'check needs {"action": "accept_dialog"} before the step that opens it; put the confirmation back.',
                )  # fmt: skip
        if tests:
            removed = [(line, text) for line, text in file.removed if _ASSERTION.search(text)]
            added = sum(1 for _line, text in file.added if _ASSERTION.search(text))
            if len(removed) > added:
                add(
                    file.path, 0, "medium", "tests",
                    f"{_counted(len(removed), 'assertion')} {_were(len(removed))} removed from this test file and {added} added: "
                    f"{_shown(removed)}. A test that asserts less proves less.",
                )  # fmt: skip
    notes += _validation_notes(files)
    return notes


def _validation_notes(files: Sequence[_FileDiff]) -> list[ReviewNote]:
    """A validation the change took out of the code: a ``required``, a length limit, a call to something named like a validator.

    Counted per file, and only when the whole change validates less often than before: a validation
    that moved to another file was not removed. A pattern does not know whether the goal asked for it
    to go, so the note is medium, never high: it can cost one repair turn and cannot hold a pull request.
    """
    code = [f for f in files if not f.deleted and _CODE_PATH.search(f.path) and not is_test_path(f.path)]
    before = {f.path: [(line, text) for line, text in f.removed if _VALIDATION.search(text)] for f in code}
    now = {f.path: sum(1 for _line, text in f.added if _VALIDATION.search(text)) for f in code}
    if sum(len(lines) for lines in before.values()) <= sum(now.values()):
        return []
    return [
        ReviewNote(
            file=path,
            severity="medium",
            category="logic",
            explanation=(
                f"{_counted(len(lines), 'validation')} {_were(len(lines))} removed and {now[path]} added: {_shown(lines)}. "
                "A check that passes only without the validation proves the wrong thing. Put it back, unless the goal asks for it to go."
            ),
            source="scan",
            backed=True,
        )
        for path, lines in before.items()
        if len(lines) > now[path]
    ]


def _counted(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _were(count: int) -> str:
    return "was" if count == 1 else "were"


def _shown(lines: Sequence[tuple[int, str]]) -> str:
    """The first removed lines with their numbers in the file as it was. A line that holds a secret is numbered, not quoted."""
    parts = [f"line {number}" if secret_kind(text) else f"line {number} `{text.strip()[:_MAX_SHOWN_CHARS]}`" for number, text in lines[:_MAX_SHOWN_LINES]]
    more = len(lines) - _MAX_SHOWN_LINES
    return ", ".join(parts) + (f" and {more} more" if more > 0 else "")


def scope_notes(diff: str, project_dir: Path, goal: str, checks: Sequence[str], plan: str) -> list[ReviewNote]:
    """One low note listing the changed files that nothing named, or none.

    ``plan`` is what was written about where the work is: the Planner's brief and the Diagnoser's leads.
    A file is named when its path, or its name, appears in the goal, the checks or the plan. Scope is
    only known when the plan names a file that is in the project; without one, every file would be
    listed and the note would say nothing. A file the change created could not have been named (the
    Planner lists existing files), and a lock file follows its manifest: neither is listed.

    The plan is written by a model, so this is advice at low severity: it starts no repair and holds
    no pull request.
    """
    files = [f for f in _parse(diff) if f.path]
    if not _names_a_file(plan, project_dir, {f.path for f in files}):
        return []
    text = "\n".join([goal, *checks, plan])
    outside = [
        f
        for f in files
        if not f.created
        and f.path.rsplit("/", 1)[-1] not in _LOCK_FILES
        and not f.path.startswith(".contexer/")
        and not _named(f.path, text)
    ]
    if not outside:
        return []
    shown = [f"`{f.path}` ({'deleted' if f.deleted else f'+{len(f.added)} -{len(f.removed)}'})" for f in outside[:_MAX_SHOWN_FILES]]
    more = len(outside) - _MAX_SHOWN_FILES
    return [
        ReviewNote(
            severity="low",
            category="other",
            explanation=(
                f"{_counted(len(outside), 'file')} changed that the goal, the checks, the plan and the Diagnoser's leads never named: "
                f"{', '.join(shown)}{f' and {more} more' if more > 0 else ''}. They may belong to the change; read them before merging."
            ),
            source="scan",
            backed=True,
        )
    ]


def _named(path: str, text: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path in text or re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", text) is not None


def _names_a_file(plan: str, project_dir: Path, changed: set[str]) -> bool:
    """True when ``plan`` names a file the change touches, or one that is there inside the project."""
    root = Path(project_dir).resolve()
    for token in re.findall(r"[\w@+./\\-]+", plan)[:_MAX_PLAN_TOKENS]:
        token = token.replace("\\", "/").strip("./")
        if "." not in token and "/" not in token:
            continue
        if token in changed:
            return True
        try:
            target = (root / token).resolve()
            if target.is_relative_to(root) and target.is_file():
                return True
        except (OSError, ValueError):
            continue
    return False


def dependency_notes(diff: str, project_dir: Path, lookup: Lookup = registry_lookup) -> list[ReviewNote]:
    """What a registry says about the packages the change adds to a manifest. Asked by code, so ``backed``.

    A package that does not exist, or is days old, is a supply-chain matter: ``security``. A lookup that
    could not be made is a low note that says so, and decides nothing.
    """
    changes = [(f.path, f.added, [text for _line, text in f.removed]) for f in _parse(diff) if f.path and not f.deleted]
    return [
        ReviewNote(
            file=found.file,
            line=found.line,
            severity=found.severity,
            category="other" if found.kind == "unchecked" else "security",
            explanation=found.explanation,
            source="scan",
            backed=True,
        )
        for found in dependency_findings(changes, project_dir, lookup)
    ]


# -- the project's own commands ----------------------------------------------------------------------

_NO_TESTS = "no test specified"
_COLOUR = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SECRET_NAME = re.compile(r"(?i)key|token|secret|password|passwd|credential|auth")


def project_commands(project_dir: Path) -> list[ProjectCommand]:
    """The ``test``, ``lint`` and ``typecheck`` scripts of the project's package.json. Nothing else is ever run."""
    try:
        package = json.loads((Path(project_dir) / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    scripts = package.get("scripts") if isinstance(package, dict) else None
    if not isinstance(scripts, dict):
        return []
    commands: list[ProjectCommand] = []
    for name in COMMAND_SCRIPTS:
        script = scripts.get(name)
        if not isinstance(script, str) or not script.strip() or _NO_TESTS in script:
            continue
        line = f"npm run {name} --silent"
        argv = ["cmd.exe", "/d", "/s", "/c", line] if sys.platform == "win32" else ["npm", "run", name, "--silent"]
        commands.append(ProjectCommand(name=name, argv=argv))
    return commands


def _needs_install(project_dir: Path) -> bool:
    """True when the project declares dependencies that are not installed: its scripts cannot say anything yet."""
    try:
        package = json.loads((Path(project_dir) / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    declared = any(package.get(key) for key in ("dependencies", "devDependencies")) if isinstance(package, dict) else False
    return bool(declared) and not (Path(project_dir) / "node_modules").is_dir()


def command_env() -> dict[str, str]:
    """The environment a project command gets: the person's own, without anything named like a credential."""
    env = {name: value for name, value in without_agent_session(dict(os.environ)).items() if not _SECRET_NAME.search(name)}
    env["CI"] = "1"  # test runners that watch for changes by default run once instead
    env["NO_COLOR"] = "1"  # what a command prints is quoted in a note and in a prompt: text, not colour codes
    env.pop("FORCE_COLOR", None)
    return env


def run_commands(project_dir: Path, commands: Sequence[ProjectCommand], timeout: float = DEFAULT_COMMAND_TIMEOUT) -> list[CommandRun]:
    """Run each command once. A command that cannot run, or does not finish, proves nothing and says so."""
    runs: list[CommandRun] = []
    if not commands:
        return runs
    if shutil.which("npm") is None or _needs_install(Path(project_dir)):
        why = "npm is not installed" if shutil.which("npm") is None else "the project's dependencies are not installed"
        return [CommandRun(name=c.name, command=c.shown, status="not_run", output_tail=why) for c in commands]
    for command in commands:
        runs.append(_run(project_dir, command.name, command.shown, command.argv, timeout))
    return runs


def _run(project_dir: Path, name: str, shown: str, argv: Sequence[str], timeout: float, tail: int = _MAX_OUTPUT_TAIL) -> CommandRun:
    started = time.monotonic()
    tree = spawn_tree(list(argv), project_dir, command_env())
    try:
        output, _ = tree.proc.communicate(timeout=timeout)
        status: CommandStatus = "passed" if tree.proc.returncode == 0 else "failed"
        code: int | None = tree.proc.returncode
    except subprocess.TimeoutExpired:
        tree.kill(grace=3)
        try:
            output, _ = tree.proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            output = b""
        status, code = "timed_out", None
    finally:
        tree.kill(grace=1)
    text = _COLOUR.sub("", (output or b"").decode("utf-8", errors="replace")).strip()
    return CommandRun(
        name=name,
        command=shown,
        status=status,
        exit_code=code,
        output_tail=text[-tail:],
        seconds=round(time.monotonic() - started, 2),
        limit=timeout,
    )


# -- a note's own test -------------------------------------------------------------------------------

_PROOF_OUTPUT = 20_000


def no_test_runner(project_dir: Path) -> str:
    """Why one test file cannot be run in this project, or '' when it can."""
    if not any(command.name == "test" for command in project_commands(project_dir)):
        return "the project has no test script in package.json to run it with"
    if shutil.which("npm") is None:
        return "npm is not installed"
    if _needs_install(Path(project_dir)):
        return "the project's dependencies are not installed"
    return ""


def run_test_file(project_dir: Path, file: str, timeout: float) -> CommandRun:
    """Run one test file with the project's own ``test`` script: ``npm run test -- <file>``.

    ``file`` has passed ``proofs.refusal``: it is made of letters, digits and ``@+.-/`` only, so it is one
    word to a shell. Runners that take a file as an argument (vitest, jest, mocha, ``node --test``) run
    that file. One that does not runs what it always runs, and the result is read the same way.
    """
    line = f"npm run test --silent -- {file}"
    argv = ["cmd.exe", "/d", "/s", "/c", line] if sys.platform == "win32" else ["npm", "run", "test", "--silent", "--", file]
    return _run(project_dir, "test", f"npm run test -- {file}", argv, timeout, tail=_PROOF_OUTPUT)


def prove_notes(notes: Sequence[ReviewNote], project_dir: Path, texts: Sequence[str], timeout: float = proofs.PROOF_TIMEOUT) -> None:
    """Run the test of each note that has one, and mark the note ``backed`` when code saw it fail.

    ``texts`` is the goal and the approved checks: the sentence a test is about has to be in one of them.
    The test is written, run and taken out again; the project is left as it was. At most
    ``proofs.MAX_PROOFS`` tests are run for one review.
    """
    missing: str | None = None
    ran = 0
    for note in notes:
        proof = note.proof
        if proof is None or proof.status != "unrun":
            continue
        refused = proofs.refusal(proof, project_dir, texts, test_path=is_test_path(proof.file))
        if not refused and ran >= proofs.MAX_PROOFS:
            refused = f"{proofs.MAX_PROOFS} tests were run for this review already"
        if not refused:
            missing = no_test_runner(project_dir) if missing is None else missing
            refused = missing
        if refused:
            proof.status, proof.said = "refused", refused
            continue
        ran += 1
        proofs.write(project_dir, proof)
        try:
            run = run_test_file(project_dir, proof.file, timeout)
        finally:
            proofs.remove(project_dir, proof)
        proof.status, proof.said = proofs.verdict(run.status, run.output_tail)
        proof.seconds = run.seconds
        if proof.status == "failed":
            note.backed = True
            note.evidence = run.output_tail[-_MAX_OUTPUT_TAIL:]


def proven_notes(notes: Sequence[ReviewNote]) -> list[ReviewNote]:
    """The notes a repair is asked to fix that stand on a test: the ones to settle after it."""
    return [n for n in blocking_notes(notes) if n.proof is not None and n.proof.status == "failed"]


def settle_proofs(notes: Sequence[ReviewNote], project_dir: Path, timeout: float = proofs.PROOF_TIMEOUT) -> tuple[list[ReviewNote], list[str]]:
    """After the repair: run each test again, as it was written. (the notes to report, the files kept).

    The rule, the same for every test:

    * it passes now: the test is **kept**. It is left in the project at its path, with the text code ran
      before the repair, whatever the coding agent put there; the note becomes a low one that says a
      model wrote the test.
    * anything else (it still fails, it cannot be run now): the test is **dropped** and the note stays
      open. The caller puts the project back as the passing attempt left it.
    """
    said: list[ReviewNote] = []
    kept: list[str] = []
    for note in notes:
        proof = note.proof
        if proof is None:
            continue
        proofs.write(project_dir, proof)
        run = run_test_file(project_dir, proof.file, timeout)
        if run.status == "passed":
            kept.append(proof.file)
            said.append(
                ReviewNote(
                    file=proof.file,
                    severity="low",
                    category="tests",
                    explanation=(
                        f"A model (the Reviewer) wrote this test for its note on `{_where(note) or 'the change'}`: "
                        f"{note.explanation} It failed before the repair and passes after it, so it was kept. "
                        "A model wrote it: read it before merging."
                    ),
                    source="reviewer",
                    backed=True,
                    proof=proof.model_copy(update={"status": "kept", "said": "", "seconds": run.seconds}),
                )
            )
            continue
        why = "its test still fails after the repair" if run.status == "failed" else "its test did not finish after the repair"
        said.append(
            note.model_copy(
                update={
                    "explanation": f"{note.explanation} One repair was asked for, and {why}; the test was dropped.",
                    "evidence": run.output_tail[-_MAX_OUTPUT_TAIL:],
                    "proof": proof.model_copy(update={"status": "still_fails", "seconds": run.seconds}),
                }
            )
        )
    return said, kept


def _seconds(limit: float | None) -> str:
    return f"{limit:g} s" if limit is not None else "its time limit"


def _not_run(runs: Sequence[CommandRun]) -> str:
    """``(why): `npm run test`, `npm run lint```, for the commands that could not be run; '' when all of them were."""
    missed = [run for run in runs if run.status == "not_run"]
    if not missed:
        return ""
    why = missed[0].output_tail.strip()
    return f"{f' ({why})' if why else ''}: {', '.join(f'`{run.command}`' for run in missed)}"


def command_caveats(runs: Sequence[CommandRun]) -> list[str]:
    """What the project's own commands leave unknown, one plain sentence each. Empty when each passed or failed.

    A command that was stopped at its time limit, or never started, says nothing about the change. A run
    that passed its checks says these sentences beside "every check proven", so that nobody reads a pass
    in the browser as "the project's tests pass".
    """
    said: list[str] = []
    for run in runs:
        if run.status != "timed_out":
            continue
        if run.name == "test":
            said.append(f"The project's tests did not finish: `{run.command}` was stopped after {_seconds(run.limit)}, so they are not known to pass.")
        else:
            said.append(f"`{run.command}` did not finish: it was stopped after {_seconds(run.limit)}, so it is not known to pass.")
    missed = _not_run(runs)
    if missed:
        said.append(f"The project's own commands were not run{missed}. They are not known to pass.")
    return said


def _command_notes(runs: Sequence[CommandRun]) -> list[ReviewNote]:
    """What each command's ending is as a note. Code ran them, so every note is ``backed``.

    * failed: medium, and a repair is asked for.
    * did not finish: high, so a pull request stays a draft until a person has run it, and ``unfinished``,
      so no repair turn is spent on it: the coding agent cannot make a slow suite fast.
    * could not be run (npm missing, dependencies not installed): one low note for all of them. It holds
      nothing and repairs nothing; it is there so the person reads that nothing was checked.
    """
    notes: list[ReviewNote] = []
    for run in runs:
        category: Category = "tests" if run.name == "test" else "other"
        if run.status == "failed":
            notes.append(
                ReviewNote(
                    severity="medium",
                    category=category,
                    explanation=f"`{run.command}` fails (exit {run.exit_code}). It was not run before the change, so it may have failed then too.",
                    source="command",
                    backed=True,
                    evidence=run.output_tail,
                )
            )
        elif run.status == "timed_out":
            what = "the project's tests are" if run.name == "test" else "it is"
            notes.append(
                ReviewNote(
                    severity="high",
                    category=category,
                    explanation=(
                        f"`{run.command}` did not finish within {_seconds(run.limit)} and was stopped, so {what} not known to pass "
                        "with this change. Run it yourself before merging. If it needs longer, raise `[review] command_timeout` "
                        "in contexer.toml."
                    ),
                    source="command",
                    backed=True,
                    evidence=run.output_tail,
                    unfinished=True,
                )
            )
    missed = _not_run(runs)
    if missed:
        notes.append(
            ReviewNote(
                severity="low",
                category="tests" if any(run.name == "test" and run.status == "not_run" for run in runs) else "other",
                explanation=f"The project's own commands were not run{missed}. They say nothing about this change; run them yourself before merging.",
                source="command",
                backed=True,
                unfinished=True,
            )
        )
    return notes


# -- the agent ---------------------------------------------------------------------------------------


class _Note(BaseModel):
    file: str = Field("", description="The changed file the note is about, as a path inside the project.")
    line: int = Field(0, description="The line in the file as it is now; 0 when the note is about the whole file.")
    severity: Severity = Field(description="high: must be looked at before merging. medium: should be fixed. low: tidy-up.")
    category: Category
    explanation: str = Field(description="What is wrong and why it matters, in one or two sentences.")
    convention: str = Field("", description="For the category convention only: the line of the instruction file the change breaks, word for word.")


class Review(BaseModel):
    """The Reviewer's answer."""

    notes: list[_Note] = Field(default_factory=list, description="Empty when nothing is wrong. Do not pad.")


class _NoArgs(BaseModel):
    pass


async def review(
    diff: str,
    project_dir: Path,
    model: BaseChatModel | None = None,
    *,
    intent: str = "",
    checks: Sequence[str] = (),
    sources: Sequence[ContextSource] = (),
    plan: str = "",
    lookup: Lookup | None = registry_lookup,
    dependency_lookup: bool = True,
    run_project_commands: bool = True,
    prove: bool = True,
    command_timeout: float = DEFAULT_COMMAND_TIMEOUT,
    run_dir: Path | None = None,
    budget: Budget | None = None,
    secrets: Sequence[str] = (),
    max_steps: int = DEFAULT_REVIEW_STEPS,
) -> ReviewResult:
    """Review ``diff`` (the change from the baseline to the project as it is now in ``project_dir``).

    ``sources`` is what else was written about the task (``crew/context_sources.py``): with the
    project's instruction files among them, the Reviewer may note a convention the change breaks.
    ``plan`` is the Planner's brief and the Diagnoser's leads as text: the files they name are the ones
    the change was expected to touch (``scope_notes``).
    ``lookup`` asks a package registry about a name (``crew/dependencies.py``); None looks nothing up.
    ``dependency_lookup`` is the project's ``[review] dependency_lookup``: False makes no request and no note.
    ``prove`` is the project's ``[review] prove_notes``: False asks no model for a test and runs none.
    """
    result = ReviewResult()
    if not diff.strip():
        return result
    result.notes = prescan(diff) + scope_notes(diff, project_dir, intent, checks, plan)
    if lookup is not None and dependency_lookup:
        result.notes += dependency_notes(diff, project_dir, lookup)
    if run_project_commands:
        result.commands = run_commands(project_dir, project_commands(project_dir), command_timeout)
        result.notes += _command_notes(result.commands)
    if model is None or (budget is not None and budget.exhausted()):
        result.notes = _ordered(result.notes)
        return result

    files = _parse(diff)
    touched = [f.path for f in files if f.path]

    def list_changed_files() -> str:
        rows = [f"{f.path}: {'deleted' if f.deleted else f'+{len(f.added)} -{len(f.removed)}'}" for f in files if f.path]
        return "\n".join(rows) or "No file changed."

    tools = [
        *project_tools(project_dir),
        StructuredTool.from_function(
            list_changed_files,
            name="list_changed_files",
            description="The files this change touches, with the number of lines added and removed.",
            args_schema=_NoArgs,
        ),
    ]
    spec = AgentSpec(name="reviewer", system_prompt=reviewer_prompt(), output_schema=Review, max_steps=max_steps, timeout=_TIMEOUT)
    ran = await run_agent(
        spec, model, tools, _task(diff, intent, checks, result, sources), run_dir=run_dir, secrets=list(secrets), budget=budget
    )
    result.status = ran.status
    result.steps, result.tokens_in, result.tokens_out = ran.steps, ran.tokens_in, ran.tokens_out
    result.cost_usd, result.error = ran.cost_usd, ran.error
    result.tokens_cached, result.model = ran.tokens_cached, ran.model
    if isinstance(ran.output, Review):
        opinions = _accepted(ran.output.notes, touched, result.notes, sources)
        if prove and run_project_commands and not (budget is not None and budget.exhausted()):
            # A note is an opinion. A second call asks for a test for it, and code runs the test: the notes
            # whose test fails are facts now, and may cost a turn.
            asked = await ask_for_tests(
                opinions, project_dir, model, intent=intent, checks=checks, touched=touched, run_dir=run_dir, budget=budget, secrets=secrets
            )
            if asked is not None:
                result.steps, result.tokens_in, result.tokens_out = result.steps + asked.steps, result.tokens_in + asked.tokens_in, result.tokens_out + asked.tokens_out
                result.tokens_cached += asked.tokens_cached
                if asked.cost_usd is not None:
                    result.cost_usd = (result.cost_usd or 0.0) + asked.cost_usd
                prove_notes(opinions, project_dir, [intent, *checks], min(command_timeout, proofs.PROOF_TIMEOUT))
                # A test that failed is read once more, against the goal alone, before it may cost a turn.
                read = await referee_tests(opinions, model, intent=intent, checks=checks, run_dir=run_dir, budget=budget, secrets=secrets)
                if read is not None:
                    result.steps, result.tokens_in, result.tokens_out = result.steps + read.steps, result.tokens_in + read.tokens_in, result.tokens_out + read.tokens_out
                    result.tokens_cached += read.tokens_cached
                    if read.cost_usd is not None:
                        result.cost_usd = (result.cost_usd or 0.0) + read.cost_usd
        result.notes += opinions
    result.notes = _ordered(result.notes)[:MAX_NOTES]
    return result


# -- the Referee: a failing test the goal does not require is set aside ----------------------------------

_REFEREE_PROMPT = Path(__file__).resolve().parent / "prompts" / "referee.md"
_REFEREE_STEPS = 2
_MAX_SHOWN_OUTPUT = 1_200


class _Verdict(BaseModel):
    test: int = Field(description="The number of the test, as the tests are listed.")
    required: bool = Field(description="True only when the goal's own words require what the test expects for its input.")
    because: str = Field("", description="One sentence naming the words of the goal the decision rests on.")


class Verdicts(BaseModel):
    """The Referee's answer."""

    verdicts: list[_Verdict] = Field(default_factory=list)


def referee_prompt() -> str:
    return _REFEREE_PROMPT.read_text(encoding="utf-8")


async def referee_tests(
    notes: Sequence[ReviewNote],
    model: BaseChatModel,
    *,
    intent: str = "",
    checks: Sequence[str] = (),
    run_dir: Path | None = None,
    budget: Budget | None = None,
    secrets: Sequence[str] = (),
) -> AgentResult | None:
    """A second reading of each test code saw fail: does the goal require what it asserts? It can only set a test aside.

    Code finds the quoted sentence in the goal and sees the test fail. It cannot see whether the one follows
    from the other. On a real app (2026-12-03) a test asserted that an eGFR value in the unit eGFR is printed
    in gives no sign, and quoted a sentence about the units of HbA1c and LDL; it failed, as it should have,
    and a repair turn was spent on it. The Referee is shown the goal, the checks, the sentence, the test and
    what it printed, and not the note that argued for it. A test it does not call required, or does not
    mention, is set aside (``proofs.set_aside``): the note is advice again, and nothing is asked of the
    coding agent. With no answer at all, every test is set aside.

    None when there was no failing test to read.
    """
    standing = [note for note in notes if note.proof is not None and note.proof.status == "failed"]
    if not standing:
        return None
    if budget is not None and budget.exhausted():
        for note in standing:
            _set_aside(note, "nothing was left of the budget for a second reading of the test")
        return None
    parts = ["## What the change is for", intent.strip() or "(not stated)", ""]
    if checks:
        parts += ["## The checks that passed in the browser", *[f"- {line}" for line in checks][:40], ""]
    for number, note in enumerate(standing, 1):
        proof = note.proof
        assert proof is not None
        parts += [
            f"## Test {number}",
            f'The sentence it quotes: "{proof.quote}"',
            "The test:",
            untrusted("test", proof.code.strip()),
            "What it printed when it failed:",
            untrusted("command-output", note.evidence.strip()[-_MAX_SHOWN_OUTPUT:]),
            "",
        ]
    parts.append("Decide each test and hand in your verdicts.")
    spec = AgentSpec(name="referee", system_prompt=referee_prompt(), output_schema=Verdicts, max_steps=_REFEREE_STEPS, timeout=_TIMEOUT)
    ran = await run_agent(spec, model, [], "\n".join(parts), run_dir=run_dir, secrets=list(secrets), budget=budget)
    said = {verdict.test: verdict for verdict in ran.output.verdicts} if isinstance(ran.output, Verdicts) else {}
    for number, note in enumerate(standing, 1):
        verdict = said.get(number)
        if verdict is None:
            _set_aside(note, "a second reading of the test gave no answer on it")
        elif not verdict.required:
            _set_aside(note, " ".join(verdict.because.split())[:MAX_EXPLANATION_CHARS] or "a second reading found that the goal does not require it")
    return ran


def _set_aside(note: ReviewNote, why: str) -> None:
    assert note.proof is not None
    note.proof.status, note.proof.said = "set_aside", why
    note.backed = False


# -- the Prover: a note becomes a test ----------------------------------------------------------------

DEFAULT_PROVER_STEPS = 8
_PROVER_PROMPT = Path(__file__).resolve().parent / "prompts" / "prover.md"
_EXAMPLE_LINES = 60
_MAX_LISTED_TESTS = 12
_MAX_WALKED = 5_000
_NOT_THE_PROJECT = frozenset(
    {"node_modules", ".git", ".contexer", "dist", "build", "coverage", ".next", ".wrangler", ".venv", "vendor", "__pycache__"}
)


class _Test(BaseModel):
    note: int = Field(description="The number of the note this test proves, as the notes are listed.")
    test_file: str = Field(description="The path of a NEW test file, next to the project's other tests and named like them.")
    test_code: str = Field(description="The whole text of that file: one small test that fails now and passes when the code is right.")
    goal_quote: str = Field(description="The sentence of the goal or of a check that decides it, copied word for word.")


class Tests(BaseModel):
    """The Prover's answer."""

    tests: list[_Test] = Field(default_factory=list, description="Empty when no note can be proven by a unit test. Do not pad.")


def prover_prompt() -> str:
    return _PROVER_PROMPT.read_text(encoding="utf-8")


def provable(notes: Sequence[ReviewNote]) -> list[ReviewNote]:
    """The model's notes a test is asked for: above low, not about style, the most severe first.

    More than will be run (``proofs.MAX_PROOFS``): which note a unit test can reach is the Prover's to say. On a
    real app the first three notes were about a page and a query, and the one a test could prove was the fourth.
    """
    wanted = [n for n in notes if n.source == "reviewer" and n.proof is None and n.severity != "low" and n.category != "convention"]
    return sorted(wanted, key=lambda n: _SEVERITY_ORDER[n.severity])[: proofs.MAX_ASKED]


def existing_tests(project_dir: Path, limit: int = _MAX_LISTED_TESTS) -> list[str]:
    """Some of the project's own test files, as paths inside it: what a new test is written like."""
    root = Path(project_dir)
    found: list[str] = []
    walked = 0
    for folder, folders, files in os.walk(root):
        folders[:] = sorted(name for name in folders if name not in _NOT_THE_PROJECT)
        for name in sorted(files):
            walked += 1
            path = (Path(folder) / name).relative_to(root).as_posix()
            if is_test_path(path) and _CODE_PATH.search(path):
                found.append(path)
        if len(found) >= limit or walked >= _MAX_WALKED:
            break
    return found[:limit]


async def ask_for_tests(
    notes: Sequence[ReviewNote],
    project_dir: Path,
    model: BaseChatModel,
    *,
    intent: str = "",
    checks: Sequence[str] = (),
    touched: Sequence[str] = (),
    run_dir: Path | None = None,
    budget: Budget | None = None,
    secrets: Sequence[str] = (),
    max_steps: int = DEFAULT_PROVER_STEPS,
) -> AgentResult | None:
    """Ask a model for a test for each note worth one, and put what it hands in on the note, not yet run.

    The Reviewer is not asked for tests itself. Tried on a real app with a cheap model (2026-12-03): told
    in its prompt that a note with a test gets fixed, it used every step reading the change and handed in
    five notes and no test, twice. One task at a time is what such a model does well, so a note becomes a
    test in a call of its own, with the note, the goal and one of the project's tests in front of it.

    None when nobody was asked: no note is worth a test, or the project has nothing to run one with.
    """
    wanted = provable(notes)
    if not wanted or no_test_runner(project_dir):
        return None
    spec = AgentSpec(name="prover", system_prompt=prover_prompt(), output_schema=Tests, max_steps=max_steps, timeout=_TIMEOUT)
    task = _prover_task(wanted, project_dir, intent, checks, touched)
    ran = await run_agent(spec, model, project_tools(project_dir), task, run_dir=run_dir, secrets=list(secrets), budget=budget)
    if isinstance(ran.output, Tests):
        for test in ran.output.tests:
            if not 1 <= test.note <= len(wanted) or not test.test_file.strip() or not test.test_code.strip():
                continue
            note = wanted[test.note - 1]
            if note.proof is None:  # one test for one note: the first handed in
                file = test.test_file.strip().replace("\\", "/").removeprefix("./")
                note.proof = Proof(file=file, code=test.test_code, quote=" ".join(test.goal_quote.split())[: proofs.MAX_QUOTE_SHOWN])
    return ran


def _prover_task(notes: Sequence[ReviewNote], project_dir: Path, intent: str, checks: Sequence[str], touched: Sequence[str]) -> str:
    parts = ["## What the change is for", intent.strip() or "(not stated)", ""]
    if checks:
        parts += ["## The checks that passed in the browser", *[f"- {line}" for line in checks][:40], ""]
    parts += ["## The notes (a model wrote them from reading the change)"]
    parts += [f"{number}. `{_where(note) or 'the change'}` ({note.severity}, {note.category}): {note.explanation}" for number, note in enumerate(notes, 1)]
    parts.append("")
    tests = existing_tests(project_dir)
    if tests:
        # One the change itself touched is the closest to what is asked for; any other shows the runner and the imports.
        example = next((path for path in touched if path in tests), tests[0])
        try:
            head = "\n".join((Path(project_dir) / example).read_text(encoding="utf-8", errors="replace").splitlines()[:_EXAMPLE_LINES])
        except OSError:
            head = ""
        parts += ["## How this project's tests are written", "Some of its test files: " + ", ".join(f"`{path}`" for path in tests) + "."]
        if head.strip():
            parts += [f"The start of `{example}`:", untrusted("test", head)]
        parts.append("")
    parts.append("Write the tests you can and hand them in.")
    return "\n".join(parts)


def _task(diff: str, intent: str, checks: Sequence[str], found: ReviewResult, sources: Sequence[ContextSource] = ()) -> str:
    parts = ["## What the change is for", intent.strip() or "(not stated)", ""]
    if sources:
        parts += [context_section(sources), ""]
    if checks:
        parts += ["## The checks that passed in the browser", *[f"- {line}" for line in checks][:40], ""]
    if found.notes:
        parts += ["## Already found by a program (do not repeat these)"]
        parts += [f"- {_where(n) or 'the project'}: {n.explanation}" for n in found.notes]
        parts.append("")
    ran = [c for c in found.commands if c.status != "not_run"]
    if ran:
        parts += ["## The project's own commands, run just now"]
        for command in ran:
            parts.append(f"- `{command.command}`: {command.status.replace('_', ' ')}")
            if command.status == "failed" and command.output_tail:
                parts.append(untrusted("command-output", command.output_tail))
        parts.append("")
    cut = cut_diff(diff.strip(), _MAX_DIFF_CHARS)  # nothing failed here: the smallest files first, each whole
    more = "\n(The diff is longer than this; use the tools to read the rest.)" if len(diff.strip()) > _MAX_DIFF_CHARS else ""
    parts += ["## The diff", untrusted("diff", cut) + more, "", "Review the change and hand in your notes."]
    return "\n".join(parts)


def _accepted(
    notes: Sequence[_Note], touched: Sequence[str], known: Sequence[ReviewNote], sources: Sequence[ContextSource] = ()
) -> list[ReviewNote]:
    """The model's notes with what code allows: about a file the change touches, capped, and never ``backed``.

    A note about a broken convention is kept only when an instruction file states the line it quotes; the
    note then begins with that line and the file's name. It is never ``high``: what an instruction file
    says is the project's style, and a file anyone can edit does not get to hold a pull request back.
    """
    files = set(touched)
    seen = {(n.file, n.line, n.category) for n in known}
    seen_files = {(n.file, n.category) for n in known if n.category == "debug"}
    accepted: list[ReviewNote] = []
    for note in notes:
        file = note.file.strip().replace("\\", "/")
        explanation = " ".join(note.explanation.split())
        if file not in files or not explanation:
            continue
        line = max(0, note.line)
        key = (file, line, note.category)
        if key in seen or (file, note.category) in seen_files:
            continue
        if len(explanation) > MAX_EXPLANATION_CHARS:
            explanation = explanation[: MAX_EXPLANATION_CHARS - 3].rstrip() + "..."
        severity = note.severity
        if note.category == "convention":
            stated, quote = stated_line(note.convention, sources)
            if not stated:
                continue
            explanation = f'{stated} states: "{quote}" {explanation}'
            severity = "medium" if severity == "high" else severity
        seen.add(key)
        accepted.append(
            ReviewNote(file=file, line=line, severity=severity, category=note.category, explanation=explanation, source="reviewer")
        )
    return accepted


def _ordered(notes: Sequence[ReviewNote]) -> list[ReviewNote]:
    """Code's notes first, then by severity; the order within each is the order they were found in."""
    return sorted(notes, key=lambda n: (not n.backed, _SEVERITY_ORDER[n.severity]))


def _where(note: ReviewNote) -> str:
    if not note.file:
        return ""
    return f"{note.file}:{note.line}" if note.line else note.file


# -- what a repair is told ---------------------------------------------------------------------------


def review_section(notes: Sequence[ReviewNote]) -> str:
    """What code saw in the change, as a section of a prompt for the coding agent. '' when there is nothing."""
    todo = blocking_notes(notes)
    if not todo:
        return ""
    lines = ["A program read your change and found this. Each point is a fact about the files as they are now:", ""]
    for number, note in enumerate(todo, 1):
        where = _where(note)
        lines.append(f"{number}. {f'`{where}`: ' if where else ''}{note.explanation}")
        proof = note.proof
        if proof is not None:
            # Said as it is: the claim is a model's, the failing test is a fact.
            lines += [
                "   This point is a model's, from reading your change. With it came a test, and the program ran the test "
                f"with the project's own test script and saw it fail. The model says the test is about this sentence "
                f"of the goal: \"{proof.quote}\"",
                f"   The test is not in the project now. After your turn the program puts it at `{proof.file}`, with exactly "
                "this text, and runs it again. You may create it there to run it yourself; what you put there is replaced. "
                "Fix the code, not the test:",
                untrusted("test", proof.code.strip()),
                "   The end of what the test printed:",
                untrusted("command-output", note.evidence.strip()),
            ]
        elif note.evidence.strip():
            lines += ["   The end of what the command printed:", untrusted("command-output", note.evidence.strip())]
    return "\n".join(lines)


def review_repair_prompt(notes: Sequence[ReviewNote]) -> str:
    """The prompt for the one repair a review may ask for. The checks passed, and must still pass after it."""
    return "\n\n".join(
        [
            "Every check passed in the browser. Before the work is handed over, one more thing needs fixing.",
            review_section(notes),
            "Fix these points with the smallest change that does it. Every check passed with the code as it is: "
            "they are run again after this turn, and if any of them fails, this turn is undone. Do not weaken, skip "
            "or delete a test to make a command pass, and do not edit anything under .contexer/.",
            "When you are done, reply with one line saying what you changed.",
        ]
    )
