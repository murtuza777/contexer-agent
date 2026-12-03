"""`[app.data]`: checks of one run can start from different data.

Seen in a field test: a page listed "early signs" when the test account had lab reports and said
"Nothing in your reports stands out." when it had none. `[app] reset` gives every check one state, so
the empty state could not be checked. A project now names more starting data under `[app.data]`, and
a check says which one it starts from with `"data": "<name>"`.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from contexer.appserver import RunningApp
from contexer.appserver.reset import starting_data
from contexer.cli import app
from contexer.config.project import ProjectConfigError, load_project_config
from contexer.contract import Contract, ContractStore
from contexer.contract.coverage import unchecked_sentences
from contexer.crew.intent import run_intent
from contexer.evidence.rundir import RunDir
from contexer.gate.models import RunResult
from contexer.gate.session import VerificationSession
from contexer.verification.checks import Check
from contexer.verification.models import AcceptanceCriterion
from tests.fakes import ScriptedChatModel, submit

FIXTURE = Path(__file__).resolve().parents[1] / "bench" / "fixtures" / "todo"
PYTHON = f'"{sys.executable}"'  # a path with spaces on many machines, so it must be quoted
CONTRACT = "todo-basics"


@pytest.fixture
def todo_app(tmp_path: Path) -> Path:
    target = tmp_path / "todo"
    shutil.copytree(FIXTURE / "app", target, ignore=shutil.ignore_patterns("runs"))
    return target


def _toml(project: Path, text: str) -> None:
    (project / "contexer.toml").write_text(text, encoding="utf-8")


def _marking(project: Path, *, default: bool = True) -> None:
    """A default reset and one named data set; each command adds its own line to marks.txt."""
    (project / "mark.py").write_text("import sys\nopen('marks.txt', 'a').write(sys.argv[1] + '\\n')\n", encoding="utf-8")
    reset = f"reset = '{PYTHON} mark.py default'\n" if default else ""
    _toml(project, f"[app]\n{reset}\n[app.data]\nno-reports = '{PYTHON} mark.py no-reports'\n")


def _marks(project: Path) -> list[str]:
    path = project / "marks.txt"
    return path.read_text(encoding="utf-8").split() if path.is_file() else []


def _two_checks(project: Path, second: dict[str, Any]) -> None:
    """Keep the first two checks of the fixture's contract, change the second, and approve it again."""
    store = ContractStore(project)
    data = json.loads(store.path_for(CONTRACT).read_text(encoding="utf-8"))
    data["criteria"] = data["criteria"][:2]
    data["criteria"][1]["check"].update(second)
    data.pop("approval")
    store.save(Contract.model_validate(data).approved_by("test"))


def _command(project: Path, *args: str) -> tuple[int, RunResult, str]:
    result = CliRunner().invoke(app, [*args, "--dir", str(project), "--trace", "off"])
    run = sorted((project / ".contexer" / "runs").iterdir())[-1]
    return result.exit_code, RunResult.model_validate_json((run / "result.json").read_text(encoding="utf-8")), result.output


# -- the project file ----------------------------------------------------------------------------------


def test_the_project_file_names_starting_data(tmp_path: Path) -> None:
    _toml(tmp_path, "[app]\nreset = 'npm run db:reset'\n\n[app.data]\nno-reports = 'npm run db:empty'\nfull-2 = 'curl {url}/seed'\n")
    settings = load_project_config(tmp_path).app
    assert settings.reset == "npm run db:reset"
    assert settings.data == {"no-reports": "npm run db:empty", "full-2": "curl {url}/seed"}
    assert load_project_config(tmp_path / "nowhere").app.data == {}


@pytest.mark.parametrize("name", ["No-Reports", "no_reports", "-empty", "no reports", "x" * 41])
def test_a_bad_name_for_starting_data_is_refused(tmp_path: Path, name: str) -> None:
    _toml(tmp_path, f"[app.data]\n\"{name}\" = 'npm run db:empty'\n")
    with pytest.raises(ProjectConfigError) as refused:
        load_project_config(tmp_path)
    assert "[app] data" in str(refused.value) and "lower case" in str(refused.value)


def test_starting_data_with_no_command_is_refused(tmp_path: Path) -> None:
    _toml(tmp_path, "[app.data]\nno-reports = '  '\n")
    with pytest.raises(ProjectConfigError) as refused:
        load_project_config(tmp_path)
    assert "no-reports" in str(refused.value) and "command" in str(refused.value)


# -- a check names the data it starts from -----------------------------------------------------------------


def test_a_check_says_which_data_it_starts_from() -> None:
    check = Check.model_validate({"data": "no-reports", "expect": [{"kind": "no_errors"}]})
    assert check.data == "no-reports"
    assert check.describe_lines()[0] == "data:   no-reports"
    plain = Check.model_validate({"expect": [{"kind": "no_errors"}]})
    assert plain.data is None and not any(line.startswith("data:") for line in plain.describe_lines())
    with pytest.raises(ValueError):
        Check.model_validate({"data": "No Reports", "expect": [{"kind": "no_errors"}]})


def test_a_check_with_named_data_covers_the_goal_like_any_other() -> None:
    goal = 'An account with no reports is shown "Nothing in your reports stands out." instead of a list.'
    check = Check.model_validate({"data": "no-reports", **_shows("Nothing in your reports stands out.")})
    assert unchecked_sentences(goal, [check]) == []


def test_an_approval_from_before_the_field_still_holds_and_naming_data_changes_it() -> None:
    raw = json.loads((FIXTURE / "app" / ".contexer" / "contracts" / f"{CONTRACT}.json").read_text(encoding="utf-8"))
    contract = Contract.model_validate(raw)
    assert contract.content_hash() == raw["approval"]["sha256"] and contract.status == "approved"
    assert "data" not in json.dumps(contract.to_file_dict())  # the file is the file it always was

    raw["criteria"][0]["check"]["data"] = "no-reports"
    changed = Contract.model_validate(raw)
    assert changed.content_hash() != raw["approval"]["sha256"] and changed.status == "modified"
    assert changed.to_file_dict()["criteria"][0]["check"]["data"] == "no-reports"
    assert "    data:   no-reports" in changed.describe_lines()


# -- replays ---------------------------------------------------------------------------------------------


def test_replay_runs_the_named_command_instead_of_the_default_reset(todo_app: Path) -> None:
    _marking(todo_app)
    _two_checks(todo_app, {"data": "no-reports"})
    code, result, _ = _command(todo_app, "replay")

    assert code == 0, result.decision.reasons
    assert _marks(todo_app) == ["default", "no-reports"]  # only the named command before the second check


def test_verify_runs_the_named_command_too(todo_app: Path) -> None:
    _marking(todo_app)
    _two_checks(todo_app, {"data": "no-reports"})
    code, result, _ = _command(todo_app, "verify", "--contract", CONTRACT)

    assert code == 0, result.decision.reasons
    assert _marks(todo_app) == ["default", "no-reports"]

    _two_checks(todo_app, {"data": "ghost"})
    code, result, _ = _command(todo_app, "verify", "--contract", CONTRACT)
    assert code == 3 and '"ghost"' in " ".join(result.decision.reasons) and result.load is None
    assert _marks(todo_app) == ["default", "no-reports"]


@pytest.mark.anyio
async def test_a_session_refuses_undefined_data_before_it_opens_the_app(todo_app: Path) -> None:
    # `contexer run` verifies through the session with the app already running: nothing is loaded or replayed.
    _marking(todo_app)
    _two_checks(todo_app, {"data": "ghost"})
    session = VerificationSession(todo_app, RunDir.create(todo_app))
    nowhere = RunningApp(url="http://127.0.0.1:9/", kind="static")
    result = await session.verify(nowhere, [ContractStore(todo_app).load(CONTRACT)])

    assert result.decision.outcome == "error" and session.load is None and result.contracts == []
    assert '"ghost" (check add-clears-input of todo-basics)' in result.decision.reasons[0]
    assert "It defines: no-reports" in result.decision.reasons[0]


def test_a_failed_check_is_replayed_from_the_same_named_data(todo_app: Path) -> None:
    _marking(todo_app)
    _two_checks(todo_app, {"data": "no-reports", "expect": [{"kind": "visible", "target": {"text": "never shown"}}]})
    code, result, _ = _command(todo_app, "replay")

    assert code != 0 and result.decision.refuted == 1
    assert _marks(todo_app) == ["default", "no-reports", "no-reports"]


def test_named_data_needs_no_default_reset(todo_app: Path) -> None:
    _marking(todo_app, default=False)
    _two_checks(todo_app, {"data": "no-reports"})
    code, result, _ = _command(todo_app, "replay")

    assert code == 0, result.decision.reasons
    assert _marks(todo_app) == ["no-reports"]


def test_data_the_project_does_not_define_stops_the_replay_before_the_browser(todo_app: Path) -> None:
    _marking(todo_app)
    _two_checks(todo_app, {"data": "ghost"})
    code, result, output = _command(todo_app, "replay")

    assert code == 3 and result.decision.outcome == "error"
    reason = " ".join(result.decision.reasons)
    assert '"ghost"' in reason and "add-clears-input" in reason and "[app.data]" in reason
    assert "no-reports" in reason  # the names the project does define
    assert "ghost" in " ".join(output.split())
    assert result.load is None and result.contracts == []  # the app was not opened and no check ran
    assert _marks(todo_app) == []


def test_data_named_in_a_project_with_none_says_so(todo_app: Path) -> None:
    _two_checks(todo_app, {"data": "ghost"})
    code, result, _ = _command(todo_app, "replay")

    assert code == 3
    assert "defines no starting data" in " ".join(result.decision.reasons)


@pytest.mark.anyio
async def test_the_reset_other_replays_use_takes_the_name(todo_app: Path) -> None:
    # `contexer test` replays findings and saved checks with this callable, outside session.verify.
    _marking(todo_app)
    running = RunningApp(url="http://127.0.0.1:5173/", kind="static")
    reset = VerificationSession(todo_app, RunDir.create(todo_app)).reset_before_each(running)

    assert reset is not None
    assert await reset() is None and await reset("no-reports") is None and await reset(None) is None
    assert _marks(todo_app) == ["default", "no-reports", "default"]
    problem = await reset("ghost")
    assert problem is not None and '"ghost"' in problem and "no-reports" in problem
    assert _marks(todo_app) == ["default", "no-reports", "default"]  # nothing ran for a name nobody defined

    (todo_app / "contexer.toml").unlink()
    assert VerificationSession(todo_app, RunDir.create(todo_app)).reset_before_each(running) is None


def test_url_and_port_are_filled_in_for_named_data(todo_app: Path) -> None:
    (todo_app / "mark.py").write_text("import sys\nopen('marks.txt', 'a').write(sys.argv[1] + '\\n')\n", encoding="utf-8")
    _toml(todo_app, f"[app.data]\nno-reports = '{PYTHON} mark.py {{url}}/empty:{{port}}'\n")
    _two_checks(todo_app, {"data": "no-reports"})
    code, result, _ = _command(todo_app, "replay")

    assert code == 0, result.decision.reasons
    port = result.app_url.rstrip("/").rsplit(":", 1)[1]
    assert port.isdigit() and _marks(todo_app) == [f"http://127.0.0.1:{port}/empty:{port}"]


# -- the Intent agent ----------------------------------------------------------------------------------------

SEED = "INSERT INTO reports (name, hba1c) VALUES ('Annual blood test', 6.1);\n"
EMPTY_SQL = "DELETE FROM reports;\n"
RESET = "npx wrangler d1 execute DB --local --file tests/contexer/seed.sql"
NO_REPORTS = "npx wrangler d1 execute DB --local --file tests/contexer/empty.sql"


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "app"
    (project / "tests" / "contexer").mkdir(parents=True)
    (project / "tests" / "contexer" / "seed.sql").write_text(SEED, encoding="utf-8")
    (project / "tests" / "contexer" / "empty.sql").write_text(EMPTY_SQL, encoding="utf-8")
    (project / ".env").write_text("DATABASE_PASSWORD=keep-me-out\n", encoding="utf-8")
    (tmp_path / "outside.sql").write_text("INSERT keep-me-out;\n", encoding="utf-8")
    return project


def test_the_intent_agent_is_shown_each_named_data_set_and_its_file(tmp_path: Path) -> None:
    project = _project(tmp_path)
    shown = starting_data(project, RESET, {"no-reports": NO_REPORTS, "by-api": "curl -X POST {url}/api/test/seed"})

    assert RESET in shown and SEED.strip() in shown  # the default, as before
    assert '"data": "no-reports"' in shown and NO_REPORTS in shown and EMPTY_SQL.strip() in shown
    assert '"data": "by-api"' in shown and "curl -X POST {url}/api/test/seed" in shown
    assert shown.index(SEED.strip()) < shown.index('"data": "no-reports"') < shown.index(EMPTY_SQL.strip())
    # With no default reset the named sets are still shown, and with neither there is nothing to show.
    alone = starting_data(project, None, {"no-reports": NO_REPORTS})
    assert '"data": "no-reports"' in alone and EMPTY_SQL.strip() in alone and "Before every check" not in alone
    assert starting_data(project, None, {}) == "" and starting_data(project, RESET) == starting_data(project, RESET, {})


def test_named_data_never_shows_a_secret_file_or_one_outside_the_project(tmp_path: Path) -> None:
    project = _project(tmp_path)
    shown = starting_data(project, None, {"a": "psql -f .env", "b": "psql -f ../outside.sql", "c": f"psql --file={tmp_path / 'outside.sql'}"})
    assert "keep-me-out" not in shown and "which the command names" not in shown
    assert '"data": "a"' in shown  # the name and the command are shown; the file is not


def test_the_files_of_named_data_stay_within_the_size_caps(tmp_path: Path) -> None:
    project = _project(tmp_path)
    data = {}
    for index in range(8):
        (project / f"set{index}.sql").write_text(f"-- set {index}\n" + "INSERT INTO t VALUES (1);\n" * 400, encoding="utf-8")
        data[f"set-{index}"] = f"psql -f set{index}.sql"
    shown = starting_data(project, RESET, data)

    assert all(f'"data": "set-{index}"' in shown for index in range(8))  # every name is listed
    assert len(shown) < 14000 and "cut" in shown  # not eight files of 10,000 characters


def _draft(check_id: str, check: dict[str, Any]) -> dict[str, Any]:
    return {"id": check_id, "description": check_id, "check": check}


def _shows(text: str, **more: Any) -> dict[str, Any]:
    return {"steps": [], "expect": [{"kind": "visible", "target": {"text": text}}], **more}


@pytest.mark.anyio
async def test_a_drafted_check_keeps_its_data_through_to_the_stored_contract(tmp_path: Path) -> None:
    project = _project(tmp_path)
    data = {"no-reports": NO_REPORTS}
    model = ScriptedChatModel(
        submit(
            behaviours=["Signs are listed", "An account with no reports is told so"],
            checks=[
                _draft("signs", _shows("HbA1c of 6.1 %")),
                _draft("nothing", _shows("Nothing in your reports stands out.", data="no-reports")),
            ],
        )
    )
    result = await run_intent(
        "The Assistant page lists early signs",
        model,
        start_data=starting_data(project, RESET, data),
        data_names=list(data),
        run_dir=tmp_path,
    )

    assert result.dropped == [] and [c.check.data for c in result.checks] == [None, "no-reports"]
    system, task = str(model.seen[0][0].content), str(model.seen[0][1].content)
    assert '"data": "no-reports"' in task and EMPTY_SQL.strip() in task
    assert '"data"' in system and "two states" in system  # the rule is in the prompt

    criteria = [
        AcceptanceCriterion(id=c.id, description=c.description, verification_method="interactive_test", check=c.check)
        for c in result.checks
    ]
    store = ContractStore(project)
    store.save(Contract(id="signs", goal="The Assistant page lists early signs", criteria=criteria))
    stored = store.load("signs")
    assert [c.check.data for c in stored.criteria if c.check] == [None, "no-reports"]
    assert "    data:   no-reports" in stored.describe_lines()
    on_disk = json.loads(store.path_for("signs").read_text(encoding="utf-8"))
    assert "data" not in on_disk["criteria"][0]["check"] and on_disk["criteria"][1]["check"]["data"] == "no-reports"


@pytest.mark.anyio
async def test_a_drafted_check_that_names_data_the_project_lacks_is_sent_back(tmp_path: Path) -> None:
    model = ScriptedChatModel(
        submit(behaviours=["An account with no reports is told so"], checks=[_draft("nothing", _shows("Nothing here.", data="empty-account"))]),
        submit(checks=[_draft("nothing", _shows("Nothing here.", data="no-reports"))]),
    )
    result = await run_intent("An empty account is told so", model, data_names=["no-reports"], run_dir=tmp_path)

    assert len(model.seen) == 2
    sent_back = str(model.seen[1][1].content)
    assert "empty-account" in sent_back and "no-reports" in sent_back
    assert [c.check.data for c in result.checks] == ["no-reports"] and result.dropped == []
