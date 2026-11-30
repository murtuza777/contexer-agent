"""``contexer bench --sample N``: the same few cases every time, and what a run spent beside what it scored."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import HumanMessage
from typer.testing import CliRunner

import contexer
from contexer.agents import ScriptedAgent
from contexer.appserver import RunningApp
from contexer.bench.repair import run_repair_bench
from contexer.bench.reviewer import discover_cases, run_reviewer_bench
from contexer.bench.reviewer import results_markdown as reviewer_markdown
from contexer.bench.tester import Exploration, StubTester, run_tester_bench
from contexer.bench.tester import results_markdown as page_of_tester
from contexer.cli import app as cli
from tests.fakes import ScriptedChatModel, submit
from tests.loop_helpers import FIXTURE, GOOD_JS, fast_runner

pytestmark = pytest.mark.anyio

CASES = Path(__file__).resolve().parents[1] / "bench" / "reviewer"
BUGS = ("complete-throws", "count-ignores-done")


def test_the_tests_import_this_checkout() -> None:
    assert Path(contexer.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1])


@pytest.fixture
def fixtures(tmp_path: Path) -> Path:
    """Two apps (the todo app under two names), each with two bugs and one benign change."""
    root = tmp_path / "bench" / "fixtures"
    for name in ("alpha", "todo"):
        shutil.copytree(FIXTURE / "app", root / name / "app", ignore=shutil.ignore_patterns("runs"))
        for bug in BUGS:
            shutil.copytree(FIXTURE / "bugs" / bug, root / name / "bugs" / bug)
        shutil.copytree(FIXTURE / "benign" / "restyle", root / name / "benign" / "restyle")
    return root


def _words(output: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m|[─-╿]", "", output).split())


class Spends:
    """A tester that finds nothing and reports what each exploration used."""

    name = "spends"

    def __init__(self, cost_usd: float | None = 0.5) -> None:
        self.cost_usd = cost_usd

    async def explore(self, goal: str, app: RunningApp, project_dir: Path) -> Exploration:
        return Exploration(steps=2, tokens_in=1000, tokens_cached=400, tokens_out=50, cost_usd=self.cost_usd)


# --- the rule ---------------------------------------------------------------------------------------------------


def test_a_sample_goes_round_the_groups_in_their_order_and_is_the_same_every_time() -> None:
    from contexer.bench.sample import spread

    groups = [["a1", "a2", "a3"], ["b1"], ["c1", "c2"]]
    assert spread(groups, 4) == ["a1", "b1", "c1", "a2"]
    assert spread(groups, 4) == spread(groups, 4)
    assert spread(groups, 5) == ["a1", "b1", "c1", "a2", "c2"]  # a group that has run out is passed over
    assert spread(groups, 99) == ["a1", "b1", "c1", "a2", "c2", "a3"]
    assert spread([], 3) == []


def test_two_reports_are_like_for_like_only_when_neither_is_a_sample_or_both_are_the_same_one() -> None:
    from contexer.bench.sample import unlike

    assert unlike(None, [], None, []) == ""
    assert unlike(2, ["a", "b"], 2, ["b", "a"]) == ""
    assert "sample of 2" in unlike(2, ["a", "b"], None, [])
    assert "sample of 3" in unlike(None, [], 3, ["a", "b", "c"])
    assert "different cases" in unlike(2, ["a", "b"], 2, ["a", "c"])


# --- the tester suite -------------------------------------------------------------------------------------------


async def test_a_tester_sample_is_spread_over_the_apps_and_over_buggy_and_clean_code(fixtures: Path) -> None:
    report = await run_tester_bench(fixtures, StubTester(), sample=5)

    # Round the apps; within an app a bug, then clean code, then the next bug.
    assert report.sample == 5
    assert report.cases == [
        "alpha/bug/complete-throws", "todo/bug/complete-throws", "alpha/good/good", "todo/good/good",
        "alpha/bug/count-ignores-done",
    ]  # fmt: skip
    # They run in the suite's own order: an app at a time, clean code first.
    assert [f"{r.app}/{r.kind}/{r.name}" for r in report.runs] == [
        "alpha/good/good", "alpha/bug/complete-throws", "alpha/bug/count-ignores-done",
        "todo/good/good", "todo/bug/complete-throws",
    ]  # fmt: skip
    again = await run_tester_bench(fixtures, StubTester(), sample=5)
    assert again.cases == report.cases
    assert (report.totals().bugs, report.totals().clean_runs) == (3, 2)
    assert "A sample of 5 cases" in page_of_tester(report) and "`todo/good/good`" in page_of_tester(report)


async def test_a_sample_is_taken_from_what_the_filters_left_and_every_case_of_it_repeats(fixtures: Path) -> None:
    report = await run_tester_bench(fixtures, StubTester(), sample=2, only=["todo"], repeats=2)
    assert report.cases == ["todo/bug/complete-throws", "todo/good/good"]
    assert [(r.kind, r.repeat) for r in report.runs] == [("good", 0), ("good", 1), ("bug", 0), ("bug", 1)]


async def test_a_sample_as_large_as_the_suite_is_the_whole_suite(fixtures: Path) -> None:
    report = await run_tester_bench(fixtures, StubTester(), sample=8, only=["todo"])
    assert (report.sample, report.cases, len(report.runs)) == (None, [], 4)
    assert "sample" not in page_of_tester(report)


async def test_the_tester_report_carries_tokens_and_cost_for_each_run_and_in_total(fixtures: Path) -> None:
    from contexer.bench.stats import Spend

    report = await run_tester_bench(fixtures, Spends(), sample=2)
    assert [(r.tokens_in, r.tokens_cached, r.tokens_out, r.cost_usd) for r in report.runs] == [(1000, 400, 50, 0.5)] * 2
    assert report.spend() == {
        "input tokens": Spend(2000, 2),
        "cached input tokens": Spend(800, 2),
        "output tokens": Spend(100, 2),
        "cost": Spend(1.0, 2, money=True),
    }
    assert Spend(2000, 2).text() == "2,000 in total, 1,000 per run (mean of 2 runs)"
    assert Spend(1.0, 2, money=True).text() == "$1.00 in total, $0.5000 per run (mean of 2 runs)"
    assert "input tokens 2,000 in total, 1,000 per run" in page_of_tester(report)


async def test_a_cost_nobody_reported_is_unknown_and_never_zero(fixtures: Path) -> None:
    from contexer.bench.stats import Spend

    report = await run_tester_bench(fixtures, Spends(cost_usd=None), sample=2)
    assert report.spend()["cost"] == Spend(None, 0, money=True)
    assert report.spend()["cost"].text() == "not reported"
    assert json.loads(report.model_dump_json())["runs"][0]["cost_usd"] is None
    assert "cost not reported" in page_of_tester(report)


# --- the repair suite -------------------------------------------------------------------------------------------


async def test_a_repair_sample_takes_a_bug_from_each_app_before_a_second_from_any(fixtures: Path) -> None:
    def fixes() -> ScriptedAgent:
        return ScriptedAgent([{"app.js": GOOD_JS}])

    report = await run_repair_bench(fixtures, fixes, sample=2, runner=fast_runner())
    assert [(r.app, r.bug) for r in report.runs] == [("alpha", "complete-throws"), ("todo", "complete-throws")]
    assert (report.sample, report.cases) == (2, ["alpha/complete-throws", "todo/complete-throws"])
    assert report.score.fixed == 2

    # The scripted agent reports no price, and no model of Contexer's own ran: unknown, and no tokens.
    assert [(r.cost_usd, r.crew_cost_usd, r.tokens_in) for r in report.runs] == [(None, None, 0)] * 2
    spend = report.spend()
    assert spend["coding agent cost"].text() == "not reported"
    assert spend["cost of Contexer's agents"].text() == "not reported"
    assert spend["input tokens of Contexer's agents"].total == 0

    from contexer.bench.repair import results_markdown

    assert "A sample of 2 cases" in results_markdown(report)


async def test_a_repair_sample_comes_after_the_bugs_that_were_named_and_not_with_a_limit(fixtures: Path) -> None:
    from contexer.bench.repair import discover, sampled

    apps = discover(fixtures)
    pairs = [(app, bug) for app in apps for bug in app.bugs if f"{app.name}/{bug.name}" != "alpha/complete-throws"]
    assert [f"{a.name}/{b.name}" for a, b in sampled(pairs, 2)] == ["alpha/count-ignores-done", "todo/complete-throws"]
    assert sampled(pairs, 3) == pairs  # as large as what the filters left: all of it

    with pytest.raises(ValueError, match="--sample.*--limit"):
        await run_repair_bench(fixtures, lambda: ScriptedAgent([]), sample=2, limit=1)


# --- the reviewer suite -----------------------------------------------------------------------------------------


async def test_a_reviewer_sample_takes_planted_and_clean_cases_in_turn() -> None:
    cases = discover_cases(CASES)
    planted = [c.name for c in cases if c.planted is not None]
    clean = [c.name for c in cases if c.planted is None]

    report = await run_reviewer_bench(CASES, None, sample=5)
    assert report.cases == [planted[0], clean[0], planted[1], clean[1], planted[2]]
    assert (report.sample, report.planted, report.clean) == (5, 3, 2)
    assert (await run_reviewer_bench(CASES, None, sample=5)).cases == report.cases
    assert "A sample of 5 cases" in reviewer_markdown(report)

    whole = await run_reviewer_bench(CASES, None, sample=3, only=["off-by-one-page", "clean-rename"])
    assert (whole.sample, whole.cases, len(whole.runs)) == (None, [], 2)


async def test_the_reviewer_report_carries_tokens_for_each_review_and_an_unknown_cost() -> None:
    def answer(messages: list[Any]) -> Any:
        assert any(isinstance(m, HumanMessage) for m in messages)
        return submit(notes=[])

    report = await run_reviewer_bench(CASES, ScriptedChatModel(answer, answer), only=["off-by-one-page", "clean-rename"])
    assert all(r.tokens_in > 0 and r.tokens_out > 0 and r.cost_usd is None for r in report.runs)
    spend = report.spend()
    assert spend["input tokens"].total == report.tokens_in == sum(r.tokens_in for r in report.runs)
    assert spend["input tokens"].runs == 2
    assert spend["cached input tokens"].total == 0
    assert spend["cost"].text() == "not reported"


def test_a_reviewer_report_written_before_runs_carried_tokens_still_gives_its_totals() -> None:
    from contexer.bench.reviewer import ReviewerBenchReport
    from contexer.bench.stats import Spend

    old = ReviewerBenchReport.model_validate(
        {"runs": [{"name": "a", "planted": True}, {"name": "b", "planted": False}], "tokens_in": 900, "tokens_out": 30, "cost_usd": 0.2}
    )
    assert old.spend()["input tokens"] == Spend(900, 2)
    assert old.spend()["cost"] == Spend(0.2, 2, money=True)


# --- the command ------------------------------------------------------------------------------------------------


def _tester(fixtures: Path, *more: str) -> Any:
    return CliRunner().invoke(cli, ["bench", "--suite", "tester", "--agent", "spends", "--fixtures", str(fixtures), *more])


def test_the_command_samples_the_same_cases_twice_and_compares_tokens_and_cost(
    fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(__import__("contexer.bench.tester", fromlist=["TESTER_AGENTS"]).TESTER_AGENTS, "spends", Spends)
    (fixtures.parent / "RESULTS.md").write_text("# Benchmark results\n", encoding="utf-8")
    first, second = tmp_path / "first.json", tmp_path / "second.json"

    one = _tester(fixtures, "--sample", "3", "--out", str(first))
    assert one.exit_code == 0, one.output
    said = _words(one.output)
    assert "a sample of 3 cases" in said
    assert "Tokens and cost" in said and "input tokens 3,000 in total, 1,000 per run (mean of 3 runs)" in said
    assert "cost $1.50 in total, $0.5000 per run (mean of 3 runs)" in said
    # A sample is not the published result.
    assert not (fixtures.parent / "tester-results").exists()

    two = _tester(fixtures, "--sample", "3", "--out", str(second), "--compare", str(first))
    assert two.exit_code == 0, two.output
    a, b = (json.loads(p.read_text(encoding="utf-8")) for p in (first, second))
    assert a["sample"] == 3 and a["cases"] == b["cases"]
    assert len({case.split("/")[0] for case in a["cases"]}) == 2  # from more than one app
    said = _words(two.output)
    assert "cannot be told apart" in said
    assert "input tokens 3,000 in total, 1,000 per run (mean of 3 runs); was 3,000 in total, 1,000 per run (mean of 3 runs)" in said
    assert "cost $1.50 in total, $0.5000 per run (mean of 3 runs); was $1.50 in total" in said


def test_a_sample_is_not_compared_with_the_whole_suite_or_with_another_sample(
    fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(__import__("contexer.bench.tester", fromlist=["TESTER_AGENTS"]).TESTER_AGENTS, "spends", Spends)
    sample = tmp_path / "sample.json"
    assert _tester(fixtures, "--sample", "3", "--out", str(sample)).exit_code == 0

    whole = _tester(fixtures, "--compare", str(sample))
    assert whole.exit_code == 0, whole.output
    said = _words(whole.output)
    assert "not compared" in said and "that report is a sample of 3 cases" in said
    assert "cannot be told apart" not in said and "higher (" not in said and "; was " not in said

    other = _tester(fixtures, "--sample", "2", "--compare", str(sample))
    said = _words(other.output)
    assert "not compared" in said and "different cases" in said and "cannot be told apart" not in said


def test_the_command_refuses_a_sample_with_a_limit_and_on_the_gate_suite(fixtures: Path, tmp_path: Path) -> None:
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")
    both = CliRunner().invoke(
        cli,
        ["bench", "--suite", "repair", "--fixtures", str(fixtures), "--agent", "scripted", "--model", str(turns),
         "--sample", "2", "--limit", "1"],
    )  # fmt: skip
    assert both.exit_code == 2 and "--limit" in _words(both.output)

    gate = CliRunner().invoke(cli, ["bench", "--fixtures", str(fixtures), "--sample", "2"])
    assert gate.exit_code == 2 and "tester, reviewer and repair" in _words(gate.output)
    for refused in (both, gate):
        assert "fixed" not in refused.output and "caught" not in refused.output  # nothing ran


def test_the_command_samples_the_repair_and_reviewer_suites(fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("contexer.cli.run_cli.crew_model", lambda *_a, **_k: None)
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"app.js": GOOD_JS}]), encoding="utf-8")
    out = tmp_path / "repair.json"
    result = CliRunner().invoke(
        cli,
        ["bench", "--suite", "repair", "--fixtures", str(fixtures), "--agent", "scripted", "--model", str(turns),
         "--sample", "2", "--out", str(out)],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["cases"] == ["alpha/complete-throws", "todo/complete-throws"] and data["runs"][0]["cost_usd"] is None
    assert "coding agent cost not reported" in _words(result.output)

    shutil.copytree(CASES, fixtures.parent / "reviewer")
    out = tmp_path / "reviewer.json"
    result = CliRunner().invoke(
        cli, ["bench", "--suite", "reviewer", "--agent", "scan", "--fixtures", str(fixtures), "--sample", "4", "--out", str(out)]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(out.read_text(encoding="utf-8"))
    assert (data["sample"], len(data["cases"]), data["planted"], data["clean"]) == (4, 4, 2, 2)
    assert not (fixtures.parent / "reviewer-results").exists()  # a sample is not the published result
