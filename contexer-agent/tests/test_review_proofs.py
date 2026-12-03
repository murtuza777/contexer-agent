"""A review note that is right can start a repair (AGT-7).

A model's note was never ``backed``, so it never cost a coding turn, even when it was right. On a real
app (2026-12-02) the Reviewer on a cheap model named real faults in three runs and nothing happened.

Now a second call (the Prover) is asked for a unit test for each note above low, with the sentence of the
goal the test is about. Code finds the sentence in the goal, writes the test, runs it with the project's
own test script and reads the result. A test that fails on an assertion backs the note. After the one repair the same test is run
again: when it passes it is kept, in every other case it is dropped.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from contexer.controller import RunSettings
from contexer.crew import reviewer as reviewer_module
from contexer.crew.reviewer import (
    CommandRun,
    ReviewNote,
    blocking_notes,
    holds_pull_request,
    review,
    review_repair_prompt,
)
from contexer.graph import GraphController
from tests.fakes import AgentScript, submit
from tests.loop_helpers import BROKEN_JS, GOOD_JS, RecordingAgent, contract, copy_todo, fast_runner

pytestmark = pytest.mark.anyio

REAL_NO_TEST_RUNNER = reviewer_module.no_test_runner

GOAL = "The total is the sum of every line. An empty basket shows a total of 0."
DIFF = "--- a/src/total.js\n+++ b/src/total.js\n@@ -1 +1,2 @@\n export const total = (lines) => lines[0];\n+// tidied\n"
TEST = 'import { total } from "./total.js";\ntest("sums", () => { expect(total([1, 2])).toBe(3); });\n'
FAILS = "FAIL src/total.proof.test.js > sums\nAssertionError: expected 1 to be 3\n"


def _note(**over: Any) -> dict[str, Any]:
    note = {
        "file": "src/total.js",
        "line": 1,
        "severity": "medium",
        "category": "logic",
        "explanation": "total returns the first line, not the sum.",
        "test_file": "src/total.proof.test.js",
        "test_code": TEST,
        "goal_quote": "The total is the sum of every line.",
    }
    return {**note, **over}


def _project(folder: Path) -> Path:
    (folder / "src").mkdir(parents=True, exist_ok=True)
    (folder / "src" / "total.js").write_text("export const total = (lines) => lines[0];\n// tidied\n", encoding="utf-8")
    (folder / "package.json").write_text(
        json.dumps({"name": "x", "private": True, "scripts": {"test": "vitest run"}}), encoding="utf-8"
    )
    return folder


class Runner:
    """Stands in for the project's test script: says what it was asked to run and what was in the file."""

    def __init__(self, status: str = "failed", output: str = FAILS, exit_code: int | None = 1) -> None:
        self.status, self.output, self.exit_code = status, output, exit_code
        self.ran: list[tuple[str, str]] = []

    def __call__(self, project_dir: Path, file: str, timeout: float) -> CommandRun:
        self.ran.append((file, (Path(project_dir) / file).read_text(encoding="utf-8")))
        return CommandRun(
            name="test",
            command=f"npm run test -- {file}",
            status=self.status,
            exit_code=self.exit_code,
            output_tail=self.output,
            seconds=1.0,
        )  # type: ignore[arg-type]


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Runner:
    fake = Runner()
    monkeypatch.setattr("contexer.crew.reviewer.run_test_file", fake)
    monkeypatch.setattr("contexer.crew.reviewer.no_test_runner", lambda _project: "")
    monkeypatch.setattr("contexer.crew.reviewer.run_commands", lambda *_a, **_k: [])
    return fake


_TEST_FIELDS = ("test_file", "test_code", "goal_quote")


def _agrees(messages: list[Any]) -> Any:
    """The Referee finds every test it is shown required by the goal."""
    shown = str(messages[-1].content).count("## Test ")
    return submit(verdicts=[{"test": n, "required": True, "because": "the goal says so"} for n in range(1, shown + 1)])


def _script(*notes: dict[str, Any], more_reviews: int = 0, referee: Any = None) -> AgentScript:
    """The Reviewer hands in the notes; the Prover, asked about the ones above low, hands in their tests."""
    plain = [{k: v for k, v in note.items() if k not in _TEST_FIELDS} for note in notes]
    asked = [note for note in notes if note["severity"] != "low"]
    tests = [
        {"note": number, **{k: note[k] for k in _TEST_FIELDS}}
        for number, note in enumerate(asked, 1)
        if note.get("test_file") or note.get("test_code")
    ]
    reviews = [submit(notes=plain), *[submit(notes=[]) for _ in range(more_reviews)]]
    return AgentScript(reviewer=reviews, prover=[submit(tests=tests)], referee=[referee or _agrees])


async def _review(
    project: Path, *notes: dict[str, Any], goal: str = GOAL, checks: tuple[str, ...] = ()
) -> list[ReviewNote]:
    found = await review(DIFF, project, _script(*notes), intent=goal, checks=checks, lookup=None)
    return [n for n in found.notes if n.source == "reviewer"]


async def test_a_note_whose_test_fails_on_an_assertion_is_backed_and_the_test_is_not_left_behind(
    tmp_path: Path, runner: Runner
) -> None:
    [note] = await _review(_project(tmp_path), _note())

    assert note.backed and note.proof is not None and note.proof.status == "failed"
    assert runner.ran == [("src/total.proof.test.js", TEST)]  # the test as the model wrote it, at the path it named
    assert not (tmp_path / "src" / "total.proof.test.js").exists()
    assert blocking_notes([note]) == [note]
    assert "expected 1 to be 3" in note.evidence
    assert note.proof.quote == "The total is the sum of every line."


async def test_a_note_whose_test_passes_is_advice_and_says_its_test_passed(tmp_path: Path, runner: Runner) -> None:
    runner.status, runner.output, runner.exit_code = "passed", "1 passed", 0
    [note] = await _review(_project(tmp_path), _note(severity="high"))

    assert not note.backed and note.proof is not None and note.proof.status == "passed"
    assert blocking_notes([note]) == []
    assert holds_pull_request([note])  # a high note still holds the pull request, as any high note does


async def test_a_test_that_could_not_be_loaded_proves_nothing(tmp_path: Path, runner: Runner) -> None:
    runner.output = "FAIL src/total.proof.test.js\nSyntaxError: Unexpected token (2:14)\n"
    [note] = await _review(_project(tmp_path), _note())
    assert not note.backed and note.proof is not None and note.proof.status == "broken"

    runner.output = "Error: something exited with 1\n"  # failed, and no assertion said why
    [note] = await _review(_project(tmp_path), _note())
    assert not note.backed and note.proof is not None and note.proof.status == "broken"

    runner.status, runner.exit_code, runner.output = "timed_out", None, ""
    [note] = await _review(_project(tmp_path), _note())
    assert not note.backed and note.proof is not None and note.proof.status == "broken"


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"goal_quote": ""}, "quote"),
        ({"goal_quote": "The total includes tax."}, "quote"),  # not in the goal: the model's own requirement
        ({"goal_quote": "The total"}, "quote"),  # too short to be a sentence of the goal
        ({"test_file": "src/total.js"}, "test file"),  # not a test file, and it is there already
        ({"test_file": "../outside.test.js"}, "inside"),
        ({"test_file": "src/a b.test.js"}, "path"),
        ({"test_file": ".contexer/x.test.js"}, "path"),
        ({"test_code": "console.log('no assertion');\n"}, "assert"),
        ({"test_code": "expect(1).toBe(2);" + "x" * 20_000}, "long"),
        ({"test_code": 'import { readFileSync } from "node:fs";\nexpect(readFileSync(".env", "utf8")).toBe("");\n'}, "reaches"),
        ({"test_code": "expect(process.env.API_KEY).toBe(1);\n"}, "reaches"),
        ({"test_code": 'const { execSync } = require("child_process");\nexpect(1).toBe(2);\n'}, "reaches"),
        ({"test_code": 'expect(await fetch("https://example.com")).toBe(1);\n'}, "reaches"),
    ],
)
async def test_a_proof_code_cannot_stand_behind_is_refused_and_nothing_is_run(
    tmp_path: Path, runner: Runner, over: dict[str, str], why: str
) -> None:
    [note] = await _review(_project(tmp_path), _note(**over))

    assert not note.backed and note.proof is not None and note.proof.status == "refused"
    assert why in note.proof.said
    assert runner.ran == []
    assert (tmp_path / "src" / "total.js").read_text(encoding="utf-8").startswith("export const total")


async def test_a_test_file_that_is_there_already_is_never_written_over(tmp_path: Path, runner: Runner) -> None:
    project = _project(tmp_path)
    (project / "src" / "total.proof.test.js").write_text("// the project's own\n", encoding="utf-8")
    [note] = await _review(project, _note())

    assert note.proof is not None and note.proof.status == "refused" and runner.ran == []
    assert (project / "src" / "total.proof.test.js").read_text(encoding="utf-8") == "// the project's own\n"


async def test_the_sentence_may_come_from_an_approved_check(tmp_path: Path, runner: Runner) -> None:
    [note] = await _review(
        _project(tmp_path),
        _note(goal_quote="the total of two lines is their sum"),
        goal="Fix the basket.",
        checks=("the total of two lines is their sum",),
    )
    assert note.backed


async def test_a_project_with_no_test_script_proves_no_note(
    tmp_path: Path, runner: Runner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("contexer.crew.reviewer.no_test_runner", REAL_NO_TEST_RUNNER)
    project = _project(tmp_path)
    (project / "package.json").write_text(json.dumps({"name": "x", "scripts": {"dev": "vite"}}), encoding="utf-8")
    model = _script(_note())
    found = await review(DIFF, project, model, intent=GOAL, lookup=None)
    [note] = [n for n in found.notes if n.source == "reviewer"]
    assert not note.backed and note.proof is None and runner.ran == []
    assert "prover" not in model.seen  # nothing could run a test, so nobody is asked for one


async def test_three_tests_are_run_for_one_review_and_no_more(tmp_path: Path, runner: Runner) -> None:
    notes = [_note(line=n, test_file=f"src/p{n}.test.js") for n in range(1, 6)]
    found = await _review(_project(tmp_path), *notes)

    assert len(runner.ran) == 3
    assert [n.backed for n in found] == [True, True, True, False, False]
    assert all(n.proof is not None and n.proof.status == "refused" for n in found[3:])  # handed in, and not run


async def test_a_note_without_a_test_is_advice_as_before(tmp_path: Path, runner: Runner) -> None:
    [note] = await _review(_project(tmp_path), _note(test_file="", test_code="", goal_quote=""))
    assert not note.backed and note.proof is None and runner.ran == []


async def test_the_prover_is_shown_the_notes_the_goal_and_how_the_project_writes_its_tests(tmp_path: Path, runner: Runner) -> None:
    project = _project(tmp_path)
    (project / "tests").mkdir()
    (project / "tests" / "basket.test.js").write_text('import { expect, test } from "vitest";\n// the house style\n', encoding="utf-8")
    (project / "node_modules" / "dep").mkdir(parents=True)
    (project / "node_modules" / "dep" / "dep.test.js").write_text("// not the project's", encoding="utf-8")
    model = _script(_note(), _note(line=2, severity="low", explanation="A name could be clearer."))
    await review(DIFF, project, model, intent=GOAL, checks=("the total of two lines is their sum",), lookup=None)

    [asked] = model.seen["prover"]
    task = str(asked[-1].content)
    assert "1. `src/total.js:1` (medium, logic): total returns the first line, not the sum." in task
    assert "A name could be clearer." not in task  # a low note is not worth a test
    assert GOAL in task and "the total of two lines is their sum" in task
    assert "`tests/basket.test.js`" in task and "// the house style" in task
    assert "dep.test.js" not in task


async def test_nobody_is_asked_for_a_test_when_no_note_is_above_low(tmp_path: Path, runner: Runner) -> None:
    model = _script(_note(severity="low"))
    found = await review(DIFF, _project(tmp_path), model, intent=GOAL, lookup=None)

    assert "prover" not in model.seen and runner.ran == []
    assert [n.proof for n in found.notes if n.source == "reviewer"] == [None]


async def test_what_the_prover_used_is_counted_with_the_review(tmp_path: Path, runner: Runner) -> None:
    alone = await review(DIFF, _project(tmp_path / "a"), _script(_note(severity="low")), intent=GOAL, lookup=None)
    both = await review(DIFF, _project(tmp_path / "b"), _script(_note()), intent=GOAL, lookup=None)

    assert both.steps == alone.steps + 2 and both.tokens_in > alone.tokens_in  # the Prover's call and the Referee's


async def test_a_failing_test_the_goal_does_not_require_is_set_aside_and_costs_no_turn(tmp_path: Path, runner: Runner) -> None:
    no = submit(verdicts=[{"test": 1, "required": False, "because": "The sentence is about the total, not about tax."}])
    model = _script(_note(), referee=no)
    found = await review(DIFF, _project(tmp_path), model, intent=GOAL, lookup=None)
    [note] = [n for n in found.notes if n.source == "reviewer"]

    assert not note.backed and note.proof is not None and note.proof.status == "set_aside"
    assert note.proof.said == "The sentence is about the total, not about tax."
    assert blocking_notes([note]) == [] and len(runner.ran) == 1  # the test ran and failed; it still asks for nothing
    assert "second reading" in reviewer_module.found_by(note)


async def test_the_referee_is_shown_the_goal_and_the_test_and_not_the_note(tmp_path: Path, runner: Runner) -> None:
    model = _script(_note())
    await review(DIFF, _project(tmp_path), model, intent=GOAL, lookup=None)

    [asked] = model.seen["referee"]
    task = str(asked[-1].content)
    assert GOAL in task and "expect(total([1, 2])).toBe(3)" in task and "expected 1 to be 3" in task
    assert 'The sentence it quotes: "The total is the sum of every line."' in task
    assert "total returns the first line" not in task  # the argument for the test is kept from its judge


@pytest.mark.parametrize(
    "answer",
    [
        submit(verdicts=[]),  # says nothing about the test
        submit(verdicts=[{"test": 7, "required": True}]),  # about a test that is not there
        RuntimeError("the provider is down"),
    ],
)
async def test_a_test_the_referee_gave_no_answer_on_is_set_aside(tmp_path: Path, runner: Runner, answer: Any) -> None:
    found = await review(DIFF, _project(tmp_path), _script(_note(), referee=answer), intent=GOAL, lookup=None)
    [note] = [n for n in found.notes if n.source == "reviewer"]
    assert not note.backed and note.proof is not None and note.proof.status == "set_aside"


async def test_nobody_referees_when_no_test_failed(tmp_path: Path, runner: Runner) -> None:
    runner.status, runner.output, runner.exit_code = "passed", "1 passed", 0
    model = _script(_note())
    await review(DIFF, _project(tmp_path), model, intent=GOAL, lookup=None)
    assert "referee" not in model.seen


async def test_a_test_set_aside_starts_no_repair_in_a_run(app: tuple[Path, AppRunner]) -> None:
    project, runner = app
    no = submit(verdicts=[{"test": 1, "required": False, "because": "The goal does not say so."}])
    agent = RecordingAgent([{"app.js": GOOD_JS + "// tidied\n"}])
    outcome = await _graph(project, agent, _script(_opinion(project), referee=no)).run(contract(project))

    assert outcome.terminal == "succeeded" and len(agent.prompts) == 1
    [note] = outcome.review
    assert not note.backed and note.proof is not None and note.proof.status == "set_aside"


async def test_with_proving_turned_off_nobody_is_asked_and_nothing_is_run(tmp_path: Path, runner: Runner) -> None:
    model = _script(_note())
    found = await review(DIFF, _project(tmp_path), model, intent=GOAL, lookup=None, prove=False)

    [note] = [n for n in found.notes if n.source == "reviewer"]
    assert not note.backed and note.proof is None and runner.ran == []
    assert "prover" not in model.seen and "referee" not in model.seen


def test_the_project_can_turn_proving_off(tmp_path: Path) -> None:
    from contexer.config.project import ProjectConfigError, load_project_config, prove_notes

    assert load_project_config(tmp_path).review.prove_notes is True and prove_notes(tmp_path)
    (tmp_path / "contexer.toml").write_text("[review]\nprove_notes = false\n", encoding="utf-8")
    assert load_project_config(tmp_path).review.prove_notes is False and not prove_notes(tmp_path)
    (tmp_path / "contexer.toml").write_text("[review]\nprove_note = false\n", encoding="utf-8")
    with pytest.raises(ProjectConfigError):
        load_project_config(tmp_path)
    assert not prove_notes(tmp_path)  # a file that cannot be read turns it off: no model's test is run on a guess


async def test_a_run_in_a_project_that_turned_proving_off_asks_nobody(app: tuple[Path, AppRunner]) -> None:
    project, runner = app
    (project / "contexer.toml").write_text("[review]\nprove_notes = false\n", encoding="utf-8")
    model = _script(_opinion(project))
    agent = RecordingAgent([{"app.js": GOOD_JS + "// tidied\n"}])
    outcome = await _graph(project, agent, model).run(contract(project))

    assert outcome.terminal == "succeeded" and len(agent.prompts) == 1 and runner.ran == []
    assert "prover" not in model.seen


def test_the_estimate_counts_the_provers_calls_with_each_review() -> None:
    from contexer.crew.estimate import estimate_run

    reviewed = estimate_run(rounds=0, has_model=True, drafts_checks=False, review=True, plan=False)
    unreviewed = estimate_run(rounds=0, has_model=True, drafts_checks=False, review=False, plan=False)
    assert reviewed.model_calls - unreviewed.model_calls == 12 + 8 + 2  # the Reviewer's steps, the Prover's, the Referee's


def test_the_repair_is_given_the_test_and_told_where_it_will_be_run() -> None:
    [note] = [
        ReviewNote.model_validate(
            {
                "file": "src/total.js", "line": 1, "severity": "medium", "category": "logic", "source": "reviewer", "backed": True,
                "explanation": "total returns the first line, not the sum.", "evidence": FAILS,
                "proof": {"file": "src/total.proof.test.js", "code": TEST, "quote": "The total is the sum of every line.", "status": "failed"},
            }
        )
    ]  # fmt: skip
    prompt = review_repair_prompt([note])

    assert "src/total.proof.test.js" in prompt and "expect(total([1, 2])).toBe(3)" in prompt
    assert "The total is the sum of every line." in prompt
    assert "expected 1 to be 3" in prompt
    assert "a model" in prompt.lower()  # the agent is told who wrote the test, and that a program ran it


@pytest.mark.skipif(shutil.which("npm") is None, reason="needs npm")
async def test_a_real_test_script_runs_only_the_test_it_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    (project / "package.json").write_text(
        json.dumps({"name": "x", "private": True, "type": "module", "scripts": {"test": "node --test"}}),
        encoding="utf-8",
    )
    code = (
        'import test from "node:test";\nimport assert from "node:assert/strict";\nimport { total } from "./total.js";\n'
        'test("sums", () => { assert.equal(total([1, 2]), 3); });\n'
    )
    monkeypatch.setattr("contexer.crew.reviewer.run_commands", lambda *_a, **_k: [])
    [note] = await _review(project, _note(test_code=code))

    assert note.proof is not None and note.proof.status == "failed", note.proof
    assert note.backed and not (project / "src" / "total.proof.test.js").exists()

    (project / "src" / "total.js").write_text(
        "export const total = (lines) => lines.reduce((a, b) => a + b, 0);\n", encoding="utf-8"
    )
    [note] = await _review(project, _note(test_code=code))
    assert note.proof is not None and note.proof.status == "passed" and not note.backed


# -- in the loop ---------------------------------------------------------------------------------------

FIXED_JS = GOOD_JS + "\n// counts the done ones too\n"
PROOF = 'test("counts", () => { expect(count()).toBe(2); });\n'


class AppRunner:
    """The proof fails until app.js holds the fix."""

    def __init__(self) -> None:
        self.ran: list[str] = []

    def __call__(self, project_dir: Path, file: str, timeout: float) -> CommandRun:
        self.ran.append((Path(project_dir) / file).read_text(encoding="utf-8"))
        fixed = "counts the done ones too" in (Path(project_dir) / "app.js").read_text(encoding="utf-8")
        if fixed:
            return CommandRun(
                name="test", command="npm run test", status="passed", exit_code=0, output_tail="1 passed", seconds=1.0
            )
        return CommandRun(
            name="test",
            command="npm run test",
            status="failed",
            exit_code=1,
            output_tail=f"FAIL {file}\nAssertionError: expected 1 to be 2",
            seconds=1.0,
        )


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, AppRunner]:
    project = copy_todo(tmp_path)
    # No package.json: the fixture is a folder of static files, and one would change how the app is started.
    fake = AppRunner()
    monkeypatch.setattr("contexer.crew.reviewer.run_test_file", fake)
    monkeypatch.setattr("contexer.crew.reviewer.no_test_runner", lambda _project: "")
    monkeypatch.setattr("contexer.crew.reviewer.run_commands", lambda *_a, **_k: [])
    return project, fake


def _opinion(project: Path, **over: Any) -> dict[str, Any]:
    goal = contract(project).goal
    note = {
        "file": "app.js", "line": 3, "severity": "medium", "category": "logic", "explanation": "The count leaves out the done ones.",
        "test_file": "tests/count.proof.test.js", "test_code": PROOF, "goal_quote": goal.strip().splitlines()[0].strip(),
    }  # fmt: skip
    return {**note, **over}


def _graph(project: Path, agent: Any, model: Any) -> GraphController:
    return GraphController(project, agent, RunSettings(max_repair_rounds=2), runner=fast_runner(), model=model)


async def test_a_proven_note_gets_one_repair_and_the_test_that_now_passes_is_kept(app: tuple[Path, AppRunner]) -> None:
    project, runner = app
    model = _script(_opinion(project), more_reviews=1)
    agent = RecordingAgent([{"app.js": GOOD_JS + "// tidied\n"}, {"app.js": FIXED_JS}])
    outcome = await _graph(project, agent, model).run(contract(project))

    assert outcome.terminal == "succeeded" and [a.outcome for a in outcome.attempts] == ["pass", "pass"]
    assert (
        len(agent.prompts) == 2
        and "tests/count.proof.test.js" in agent.prompts[1]
        and "expect(count()).toBe(2)" in agent.prompts[1]
    )
    assert runner.ran == [PROOF, PROOF]  # before the repair and after it, the same text both times
    assert (project / "tests" / "count.proof.test.js").read_text(encoding="utf-8") == PROOF
    [kept] = outcome.review
    assert (kept.file, kept.severity, kept.category) == ("tests/count.proof.test.js", "low", "tests")
    assert kept.proof is not None and kept.proof.status == "kept"
    assert "a model" in kept.explanation.lower() and "kept" in kept.explanation
    assert "tests/count.proof.test.js" in outcome.attempts[1].changed_files  # it is part of what is handed over


async def test_a_note_whose_test_passes_costs_no_turn(app: tuple[Path, AppRunner]) -> None:
    project, runner = app
    model = _script(_opinion(project))
    agent = RecordingAgent([{"app.js": FIXED_JS}])
    outcome = await _graph(project, agent, model).run(contract(project))

    assert outcome.terminal == "succeeded" and len(agent.prompts) == 1
    [note] = outcome.review
    assert not note.backed and note.proof is not None and note.proof.status == "passed"
    assert not (project / "tests" / "count.proof.test.js").exists()


async def test_a_repair_that_does_not_make_the_test_pass_leaves_the_note_open_and_drops_the_test(
    app: tuple[Path, AppRunner],
) -> None:
    project, runner = app
    model = _script(_opinion(project), more_reviews=1)
    # The agent writes its own file at the test's path, to pass: it is not what is run.
    agent = RecordingAgent(
        [
            {"app.js": GOOD_JS + "// tidied\n"},
            {"app.js": GOOD_JS + "// tried\n", "tests/count.proof.test.js": "test('ok', () => {});\n"},
        ]
    )
    outcome = await _graph(project, agent, model).run(contract(project))

    assert outcome.terminal == "succeeded" and len(agent.prompts) == 2
    assert runner.ran == [PROOF, PROOF]
    [note] = outcome.review
    assert note.backed and note.proof is not None and note.proof.status == "still_fails"
    assert "still fails" in note.explanation
    # Dropped: what the project holds at that path is what the agent's passing attempt held, not the proof.
    assert (project / "tests" / "count.proof.test.js").read_text(encoding="utf-8") == "test('ok', () => {});\n"


async def test_a_repair_that_breaks_a_check_is_undone_and_no_test_is_left(app: tuple[Path, AppRunner]) -> None:
    project, runner = app
    model = _script(_opinion(project))
    agent = RecordingAgent([{"app.js": GOOD_JS + "// tidied\n"}, {"app.js": BROKEN_JS}])
    outcome = await _graph(project, agent, model).run(contract(project))

    assert outcome.terminal == "succeeded" and outcome.best_attempt == 1
    assert not (project / "tests" / "count.proof.test.js").exists()
    [note] = outcome.review
    assert note.backed and note.proof is not None and note.proof.status == "failed"  # still open, and said


async def test_the_report_and_the_pull_request_say_a_model_wrote_it_and_a_test_proved_it(
    app: tuple[Path, AppRunner],
) -> None:
    from contexer.crew.reviewer import found_by

    proven = ReviewNote(
        explanation="x",
        source="reviewer",
        backed=True,
        proof={"file": "a.test.js", "code": "c", "quote": "q", "status": "failed"},
    )  # type: ignore[arg-type]
    unproven = ReviewNote(
        explanation="x", source="reviewer", proof={"file": "a.test.js", "code": "c", "quote": "q", "status": "passed"}
    )  # type: ignore[arg-type]

    assert found_by(ReviewNote(explanation="x", source="scan", backed=True)) == "a program"
    assert found_by(ReviewNote(explanation="x")) == "a model (advice)"
    assert "a model" in found_by(proven) and "test" in found_by(proven) and "fail" in found_by(proven)
    assert "a model" in found_by(unproven) and "passed" in found_by(unproven)
