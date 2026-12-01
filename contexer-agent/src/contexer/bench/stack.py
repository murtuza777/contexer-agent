"""``--stack N``: up to N of an app's seeded bugs laid on the good app at once.

One seeded bug is a small job. A capable cheap model fixes it in its first
turn (46 of 46 on 2026-12-01), and a first turn shows nothing of what the
repair loop adds. A stack is a harder job made from the same fixtures: the
agent has several unrelated faults to find, the checks fail for more than
one reason, and a turn that fixes two of three is not done.

A bug is an overlay: whole files that replace the good app's. Two overlays
of one file cannot both be copied, so each bug is read as its changes to the
good file (the lines it replaces, by ``difflib``), and bugs whose changes do
not meet are applied together. Changes meet when they touch the same lines
or lines next to each other, or when two bugs add or replace the same file
that is not text. That is stricter than a merge tool and needs no git.

No bug is left out. Each app's bugs are taken in name order and put in the
first stack that has room and that they do not meet; a bug that fits none
starts a stack of its own, so some stacks are smaller than N and some are a
single bug. A stack is named by its bugs, ``a+b+c``. The rule has no
randomness: the same fixtures give the same stacks.

What a stack is not: a measured unit of difficulty. Bugs can hide each other
(one makes a check fail before it reaches the other), so "three at once" is
not three times one bug, and a stacked score is compared only with another
score of the same stacks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from contexer.bench.runner import FixtureApp, Variant

_NOTES = ("BUG.md", "CHANGE.md")
# A change to a file: the good file's lines [start, end) and what replaces them.
_Change = tuple[int, int, list[str]]


@dataclass
class _Stack:
    bugs: list[str] = field(default_factory=list)
    changes: dict[str, list[_Change]] = field(default_factory=dict)
    # A file that is not text is taken whole from the one bug that has it.
    whole: dict[str, bytes] = field(default_factory=dict)


def stacks(app: FixtureApp, bugs: list[Variant], size: int, into: Path) -> list[Variant]:
    """``bugs`` of ``app`` as stacks of at most ``size``, each written under ``into`` as an overlay of its own."""
    if size < 2:
        raise ValueError("a stack is at least 2 bugs at once: --stack 2 or more")
    made: list[_Stack] = []
    for bug in sorted(bugs, key=lambda b: b.name):
        if bug.overlay is None:
            continue
        changes, whole = _read(app.app_dir, bug.overlay)
        home = next((s for s in made if len(s.bugs) < size and not _meet(s, changes, whole)), None)
        if home is None:
            home = _Stack()
            made.append(home)
        home.bugs.append(bug.name)
        for name, found in changes.items():
            home.changes.setdefault(name, []).extend(found)
        home.whole.update(whole)
    variants: list[Variant] = []
    for index, stack in enumerate(made):
        overlay = into / app.name / f"stack-{index}"
        _write(app.app_dir, stack, overlay)
        variants.append(Variant(app=app.name, kind="bug", name="+".join(stack.bugs), overlay=overlay))
    return variants


def size_of(name: str) -> int:
    """How many seeded bugs a case named ``a+b+c`` holds."""
    return name.count("+") + 1


def _read(good: Path, overlay: Path) -> tuple[dict[str, list[_Change]], dict[str, bytes]]:
    changes: dict[str, list[_Change]] = {}
    whole: dict[str, bytes] = {}
    for path in sorted(p for p in overlay.rglob("*") if p.is_file() and p.name not in _NOTES):
        name = path.relative_to(overlay).as_posix()
        base = good / name
        try:
            was = _lines(base) if base.is_file() else []
            now = _lines(path)
        except UnicodeDecodeError:
            whole[name] = path.read_bytes()
            continue
        matcher = SequenceMatcher(None, was, now, autojunk=False)
        found = [(i1, i2, now[j1:j2]) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal"]
        if found or not base.is_file():
            changes[name] = found
    return changes, whole


def _lines(path: Path) -> list[str]:
    return path.read_bytes().decode("utf-8").splitlines(keepends=True)


def _meet(stack: _Stack, changes: dict[str, list[_Change]], whole: dict[str, bytes]) -> bool:
    if any(name in stack.whole or name in stack.changes for name in whole):
        return True
    for name, found in changes.items():
        if name in stack.whole:
            return True
        for start, end, _ in found:
            if any(start <= other_end and other_start <= end for other_start, other_end, _ in stack.changes.get(name, [])):
                return True
    return False


def _write(good: Path, stack: _Stack, overlay: Path) -> None:
    for name, found in stack.changes.items():
        base = good / name
        lines = _lines(base) if base.is_file() else []
        for start, end, new in sorted(found, key=lambda c: c[0], reverse=True):  # from the end, so line numbers hold
            lines[start:end] = new
        target = overlay / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes("".join(lines).encode("utf-8"))
    for name, data in stack.whole.items():
        target = overlay / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
