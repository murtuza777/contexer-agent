"""EVAL-5: the repair suite with several seeded bugs in an app at once (``--stack N``).

One seeded bug is a job a capable cheap model does in one turn, so it cannot show what the repair loop
adds. A stack lays up to N of an app's bugs on the good app together. The merging is plain code and is
tested on small files; the runs use the todo fixture, a scripted agent and the real loop and checks.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import contexer
from contexer.agents import ScriptedAgent
from contexer.bench.repair import RepairReport, results_markdown, run_repair_bench
from contexer.bench.runner import discover
from contexer.bench.stack import stacks
from contexer.cli import app as cli
from tests.loop_helpers import FIXTURE, GOOD_JS, fast_runner

pytestmark = pytest.mark.anyio

BASE = "one\ntwo\nthree\nfour\nfive\nsix\n"


def _app(root: Path, bugs: dict[str, dict[str, str]], good: dict[str, str] | None = None) -> Any:
    """A fixture app with no contract: enough for the merging, which reads files only."""
    for name, text in (good or {"app.js": BASE}).items():
        (root / "demo" / "app" / name).parent.mkdir(parents=True, exist_ok=True)
        (root / "demo" / "app" / name).write_text(text, encoding="utf-8", newline="\n")
    for bug, files in bugs.items():
        for name, text in files.items():
            (root / "demo" / "bugs" / bug / name).parent.mkdir(parents=True, exist_ok=True)
            (root / "demo" / "bugs" / bug / name).write_text(text, encoding="utf-8", newline="\n")
        (root / "demo" / "bugs" / bug / "BUG.md").write_text("a bug\n", encoding="utf-8")
    return discover(root)[0]


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def test_the_tests_import_this_checkout() -> None:
    assert Path(contexer.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1])


# -- the merging ---------------------------------------------------------------------------------------


def test_two_bugs_in_different_lines_of_a_file_are_both_in_the_stack(tmp_path: Path) -> None:
    app = _app(tmp_path / "f", {"a": {"app.js": BASE.replace("two", "TWO")}, "b": {"app.js": BASE.replace("five", "FIVE")}})

    made = stacks(app, app.bugs, 2, tmp_path / "out")

    assert [v.name for v in made] == ["a+b"]
    assert made[0].overlay is not None
    assert _read(made[0].overlay / "app.js") == "one\nTWO\nthree\nfour\nFIVE\nsix\n"
    assert not (made[0].overlay / "BUG.md").exists()


def test_a_bug_that_changes_the_same_lines_goes_to_the_next_stack(tmp_path: Path) -> None:
    app = _app(
        tmp_path / "f",
        {
            "a": {"app.js": BASE.replace("two", "TWO")},
            "b": {"app.js": BASE.replace("two", "2")},
            "c": {"app.js": BASE.replace("six", "SIX")},
        },
    )

    made = stacks(app, app.bugs, 3, tmp_path / "out")

    assert [v.name for v in made] == ["a+c", "b"]
    assert made[0].overlay is not None and made[1].overlay is not None
    assert _read(made[0].overlay / "app.js") == BASE.replace("two", "TWO").replace("six", "SIX")
    assert _read(made[1].overlay / "app.js") == BASE.replace("two", "2")


def test_lines_next_to_each_other_count_as_the_same_place(tmp_path: Path) -> None:
    app = _app(tmp_path / "f", {"a": {"app.js": BASE.replace("two", "TWO")}, "b": {"app.js": BASE.replace("three", "THREE")}})
    assert [v.name for v in stacks(app, app.bugs, 2, tmp_path / "out")] == ["a", "b"]


def test_a_stack_is_never_larger_than_asked_and_keeps_every_bug(tmp_path: Path) -> None:
    words = ["one", "three", "five"]
    app = _app(tmp_path / "f", {f"bug{i}": {"app.js": BASE.replace(word, word.upper())} for i, word in enumerate(words)})

    made = stacks(app, app.bugs, 2, tmp_path / "out")

    assert [v.name for v in made] == ["bug0+bug1", "bug2"]
    assert all(v.kind == "bug" and v.app == "demo" for v in made)


def test_bugs_in_different_files_and_added_lines_and_new_files_stack(tmp_path: Path) -> None:
    good = {"app.js": BASE, "lib/store.js": "keep\n"}
    app = _app(
        tmp_path / "f",
        {
            "a": {"lib/store.js": "keep\nadded by a\n"},
            "b": {"app.js": "zero\n" + BASE, "extra.js": "new file\n"},
            "c": {"extra.js": "another new file\n"},
        },
        good,
    )

    made = stacks(app, app.bugs, 3, tmp_path / "out")

    assert [v.name for v in made] == ["a+b", "c"]
    overlay = made[0].overlay
    assert overlay is not None
    assert _read(overlay / "lib" / "store.js") == "keep\nadded by a\n"
    assert _read(overlay / "app.js") == "zero\n" + BASE
    assert _read(overlay / "extra.js") == "new file\n"


def test_the_fixture_apps_stack_and_every_bug_is_in_exactly_one_stack() -> None:
    for app in discover(FIXTURE.parent):
        if not app.bugs:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            made = stacks(app, app.bugs, 3, Path(tmp))
            names = [name for v in made for name in v.name.split("+")]
            assert sorted(names) == sorted(b.name for b in app.bugs), app.name
            assert all(len(v.name.split("+")) <= 3 for v in made)
            assert any("+" in v.name for v in made), f"{app.name}: no two of its bugs stack"


# -- the suite ---------------------------------------------------------------------------------------------


@pytest.fixture
def fixtures(tmp_path: Path) -> Path:
    root = tmp_path / "fixtures"
    shutil.copytree(FIXTURE / "app", root / "todo" / "app", ignore=shutil.ignore_patterns("runs"))
    for bug in ("count-ignores-done", "complete-throws", "input-not-cleared"):
        shutil.copytree(FIXTURE / "bugs" / bug, root / "todo" / "bugs" / bug)
    return root


def _fixes() -> ScriptedAgent:
    return ScriptedAgent([{"app.js": GOOD_JS}])


async def test_a_stacked_run_lays_the_bugs_down_together_and_scores_the_case(fixtures: Path) -> None:
    seen: list[str] = []

    class _Looks(ScriptedAgent):
        async def run_turn(self, workdir: Path, prompt: str, **kwargs: Any) -> Any:
            seen.append((workdir / "app.js").read_text(encoding="utf-8"))
            return await super().run_turn(workdir, prompt, **kwargs)

    report = await run_repair_bench(fixtures, lambda: _Looks([{"app.js": GOOD_JS}]), runner=fast_runner(), stack=3)

    names = [r.bug for r in report.runs]
    assert sorted(name for case in names for name in case.split("+")) == ["complete-throws", "count-ignores-done", "input-not-cleared"]
    assert any("+" in name for name in names)
    assert all(r.fixed and r.attempts == 1 for r in report.runs)
    assert report.stack == 3 and report.cases == [f"todo/{name}" for name in names]
    assert report.score.bugs == len(names)
    one_bug = {(fixtures / "todo" / "bugs" / b / "app.js").read_text(encoding="utf-8") for b in names if "+" not in b}
    assert seen[0] != GOOD_JS and seen[0] not in one_bug  # the first case is not the good app and not any one bug


async def test_a_stacked_case_that_is_half_fixed_is_not_fixed(fixtures: Path) -> None:
    count_bug = (fixtures / "todo" / "bugs" / "count-ignores-done" / "app.js").read_text(encoding="utf-8")
    report = await run_repair_bench(
        fixtures, lambda: ScriptedAgent([{"app.js": count_bug}]), runner=fast_runner(), stack=3, arm="alone", limit=1
    )
    assert [(r.fixed, r.terminal) for r in report.runs] == [(False, "failed_checks")]


async def test_named_bugs_are_chosen_before_stacking_and_a_sample_after(fixtures: Path) -> None:
    named = await run_repair_bench(
        fixtures, _fixes, runner=fast_runner(), stack=2, bugs=["todo/count-ignores-done", "todo/input-not-cleared"]
    )
    assert [r.bug for r in named.runs] == ["count-ignores-done+input-not-cleared"]

    sample = await run_repair_bench(fixtures, _fixes, runner=fast_runner(), stack=2, sample=1)
    assert len(sample.runs) == 1 and sample.sample == 1


async def test_a_stack_of_one_is_refused(fixtures: Path) -> None:
    with pytest.raises(ValueError, match="at least 2"):
        await run_repair_bench(fixtures, _fixes, runner=fast_runner(), stack=1)


async def test_the_report_says_it_was_stacked_and_a_plain_report_does_not(fixtures: Path) -> None:
    stacked = await run_repair_bench(fixtures, _fixes, runner=fast_runner(), stack=3)
    data = json.loads(stacked.to_json())
    assert data["stack"] == 3
    page = results_markdown(stacked)
    assert "--stack 3" in page and "3 seeded bugs" in page

    plain = await run_repair_bench(fixtures, _fixes, runner=fast_runner(), bugs=["todo/count-ignores-done"])
    assert "stack" not in json.loads(plain.to_json()) and "--stack" not in results_markdown(plain)
    assert RepairReport.model_validate_json(plain.to_json()).stack is None


# -- the command -------------------------------------------------------------------------------------------


def _said(output: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", output).split())


def _turns(tmp_path: Path) -> Path:
    path = tmp_path / "turns.json"
    path.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")
    return path


def _repair(fixtures: Path, turns: Path, *args: str) -> list[str]:
    return ["bench", "--suite", "repair", "--fixtures", str(fixtures), "--agent", "scripted", "--model", str(turns), *args]


def test_the_command_runs_a_stack_and_writes_it_down(fixtures: Path, tmp_path: Path) -> None:
    out = tmp_path / "stacked.json"
    result = CliRunner().invoke(cli, [*_repair(fixtures, _turns(tmp_path), "--stack", "3", "--arm", "alone"), "--out", str(out)])

    assert result.exit_code == 0, result.output
    assert "3 at once" in _said(result.output)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["stack"] == 3 and all("/" in case for case in data["cases"])


def test_the_command_refuses_a_stack_elsewhere_and_a_stack_of_one(fixtures: Path, tmp_path: Path) -> None:
    turns = _turns(tmp_path)
    one = CliRunner().invoke(cli, _repair(fixtures, turns, "--stack", "1"))
    assert one.exit_code != 0

    other = CliRunner().invoke(cli, ["bench", "--suite", "gate", "--fixtures", str(fixtures), "--stack", "2"])
    assert other.exit_code != 0 and "repair suite" in _said(other.output)


def test_a_stacked_report_is_not_compared_with_one_that_was_not(fixtures: Path, tmp_path: Path) -> None:
    turns = _turns(tmp_path)
    plain, stacked = tmp_path / "plain.json", tmp_path / "stacked.json"
    assert CliRunner().invoke(cli, [*_repair(fixtures, turns), "--out", str(plain)]).exit_code == 0
    assert CliRunner().invoke(cli, [*_repair(fixtures, turns, "--stack", "3"), "--out", str(stacked)]).exit_code == 0

    result = CliRunner().invoke(cli, ["bench", "--suite", "repair", "--compare", str(plain), "--compare", str(stacked)])

    assert result.exit_code == 0, result.output
    assert "not compared" in _said(result.output).lower()
