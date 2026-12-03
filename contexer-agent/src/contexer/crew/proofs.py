"""What stands behind a Reviewer's note: a test a model wrote, and what code saw when it ran it.

A model's note is advice. On a real app the advice was right three runs in a row and nothing was done
with it, because nothing a model says may cost a coding turn. A test is something code can run. So the
Reviewer may hand in a unit test with a note, and the sentence of the goal the test is about, and code
decides in three steps, none of them a model's:

1. ``refusal``: the sentence is in the goal or in an approved check, word for word; the file is a new
   test file inside the project; the text asserts something, and does not reach for files, the
   environment or the network.
2. the project's own test script runs that one file (``crew/reviewer.py: run_test_file``).
3. ``verdict``: the run failed, and it failed on an assertion. A test that could not be loaded, that
   timed out, or that failed with no assertion to show for it proves nothing.

What code does not know: whether the test asserts what the sentence means. Code finds the sentence and
sees the test fail; that the one is about the other is the model's claim, and on a real app that claim
was wrong at the first try. So a failing test is read once more by a model that is shown the goal and
the test and not the note (``crew/reviewer.py: referee_tests``), and that reading can only set it aside.
The test is shown in the repair prompt and in the hand-over, a repair that breaks a check is undone as
before, and a test is kept only when it failed before the repair and passes after it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

# refused: code would not run it. broken: it ran and proved nothing. failed: it backs the note.
# passed: it ran and found nothing wrong. set_aside: it failed, and a second reading found that the goal
# does not require what it asserts. After the repair: kept (it passes now) or still_fails.
ProofStatus = Literal["unrun", "refused", "broken", "failed", "passed", "set_aside", "kept", "still_fails"]

MAX_PROOFS = 3
# How many notes the Prover is asked about: it says which of them a unit test can reach.
MAX_ASKED = 8
MAX_TEST_CHARS = 8_000
# A quote shorter than this is a few words anyone could find in any goal.
MIN_QUOTE_CHARS = 15
MAX_QUOTE_SHOWN = 300
# Seconds one test file may take, and never more than `[review] command_timeout`. It was 120 until a run on a
# real app: a test file that takes 15 s there when the laptop is idle took 45 s during the run, and the next
# one was stopped at 120 s with the dev server, a browser and 0.5 GB of free memory beside it.
PROOF_TIMEOUT = 300.0

_SAFE_PATH = re.compile(r"[\w@+.-]+(?:/[\w@+.-]+)*")
_ASSERTS = re.compile(r"\bexpect\s*\(|\bassert\b|\bassert[A-Z]\w*\s*\(|\.should\b")
# What a unit test of a plain function has no use for: files, the environment, other programs, the network.
# The test is written by a model that read a diff a coding agent wrote, and what it prints is quoted in a
# note and in the repair prompt. This is a filter on the text, not a sandbox: the test runs with what the
# project's own tests run with (and without the variables named like credentials, as they do).
_REACHES_OUT = re.compile(
    r"child_process|process\.env|import\.meta\.env|\.env\b|\bfetch\s*\(|XMLHttpRequest|WebSocket|"
    r"""['"](?:node:)?(?:fs|fs/promises|net|http|https|http2|dgram|dns|os|worker_threads|vm)['"]"""
)
# What a test runner prints when an assertion did not hold (vitest, jest, node:test, mocha, pytest).
_ASSERTION_FAILED = re.compile(
    r"AssertionError|ERR_ASSERTION|AssertionFailedError|expect\(received\)|\bexpected\b[^\n]{0,200}\b(?:to|but)\b",
    re.IGNORECASE,
)
# What it prints when the test never got as far as asserting.
_NOT_LOADED = re.compile(
    r"No test files? found|No tests found|SyntaxError|Cannot find module|Cannot find package|Failed to resolve import|"
    r"Failed to load|Transform failed|ERR_MODULE_NOT_FOUND|Missing script"
)


class Proof(BaseModel):
    """The test a model handed in with a note, and what code made of it. ``status`` is set by code only."""

    file: str
    code: str
    quote: str = ""
    status: ProofStatus = "unrun"
    # Why it was refused or proved nothing, in one sentence. '' otherwise.
    said: str = ""
    seconds: float = 0.0


def _flat(text: str) -> str:
    return " ".join(text.replace("’", "'").replace("“", '"').replace("”", '"').split())


def quoted_in(quote: str, texts: Sequence[str]) -> bool:
    """True when ``quote`` is in one of ``texts`` word for word (spaces and the case of letters aside)."""
    wanted = _flat(quote).strip("\"'` ").lower()
    return len(wanted) >= MIN_QUOTE_CHARS and any(wanted in _flat(text).lower() for text in texts)


def refusal(proof: Proof, project_dir: Path, texts: Sequence[str], *, test_path: bool) -> str:
    """Why code will not run this test, or '' when it will. Nothing is written and nothing is run here.

    ``texts`` is the goal and the approved checks' descriptions. ``test_path`` says whether the file's
    name is a test file's (``crew/reviewer.py: is_test_path``).
    """
    file = proof.file
    if (
        not _SAFE_PATH.fullmatch(file)
        or file.startswith((".contexer/", "node_modules/", ".git/"))
        or "/node_modules/" in file
    ):
        if ".." in file.split("/") or file.startswith("/") or ":" in file:
            return "the test's path does not stay inside the project"
        return "the test's path has characters a test file's path does not need, or is in a folder that is not the project's code"
    if ".." in file.split("/"):
        return "the test's path does not stay inside the project"
    root = Path(project_dir).resolve()
    target = (root / file).resolve()
    if not target.is_relative_to(root):
        return "the test's path does not stay inside the project"
    if not test_path:
        return "the path is not a test file's (a name like x.test.js, or a folder named tests)"
    if target.exists():
        return "there is a test file at that path already, and it is never written over"
    if len(proof.code) > MAX_TEST_CHARS:
        return f"the test is too long ({len(proof.code):,} characters; at most {MAX_TEST_CHARS:,})"
    if not _ASSERTS.search(proof.code):
        return "the test does not assert anything"
    if _REACHES_OUT.search(proof.code):
        return "the test reaches for files, the environment, another program or the network, which a unit test of the code does not need"
    if not quoted_in(proof.quote, texts):
        return "the quote is not a sentence of the goal or of an approved check, word for word"
    return ""


def verdict(status: str, output: str) -> tuple[ProofStatus, str]:
    """What a run of the test says: (``failed`` | ``passed`` | ``broken``, why it proves nothing or '')."""
    if status == "passed":
        return "passed", ""
    if status == "timed_out":
        return "broken", "the test did not finish in its time limit"
    if status != "failed":
        return "broken", "the test could not be run"
    if _NOT_LOADED.search(output):
        return "broken", "the test could not be loaded, so it never got as far as asserting"
    if not _ASSERTION_FAILED.search(output):
        return "broken", "the test run failed, and nothing it printed shows an assertion that did not hold"
    return "failed", ""


def write(project_dir: Path, proof: Proof) -> Path:
    target = Path(project_dir) / proof.file
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(proof.code.encode("utf-8"))  # byte for byte: the same text before the repair and after it
    return target


def remove(project_dir: Path, proof: Proof) -> None:
    """Take the test out again, and the folders that were made only for it."""
    root = Path(project_dir)
    target = root / proof.file
    target.unlink(missing_ok=True)
    folder = target.parent
    while folder != root and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        folder = folder.parent
