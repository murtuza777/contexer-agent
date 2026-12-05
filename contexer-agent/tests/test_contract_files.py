"""Contract files a person wrote, copied or saved by hand, and what each command says about them.

Each case was first met by making the mistake in a real project: a file copied and edited with its
``id`` left as it was, a file cut off, a file saved by a Windows tool.
"""

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from contexer.cli import app
from contexer.cli.doctor_cli import project_findings
from contexer.contract import ContractError, ContractStore

FIXTURE = Path(__file__).resolve().parents[1] / "bench" / "fixtures" / "todo"
CONTRACT_ID = "todo-basics"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    target = tmp_path / "todo"
    shutil.copytree(FIXTURE / "app", target, ignore=shutil.ignore_patterns("runs"))
    return target


def _file(project: Path, name: str = CONTRACT_ID) -> Path:
    return project / ".contexer" / "contracts" / f"{name}.json"


def _invoke(*args: str):
    return CliRunner().invoke(app, list(args))


def _said(output: str) -> str:
    """An output with its whitespace taken out: a long path is wrapped wherever the terminal's width falls.

    What a test looks for is written the same way (``"id":"heading"`` for ``"id": "heading"``).
    """
    return "".join(output.split())


def _a_sentence(result) -> None:
    """What every refusal here must be: no traceback, no usage box, nothing in the library's words."""
    output = result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Traceback" not in output and "Usage:" not in output, output
    assert "pydantic" not in output and "validation error" not in output, output


# -- a copy that kept the id of the file it was copied from (REL-27) ---------------------------------------


def _copy_with_the_old_id(project: Path) -> Path:
    """``heading.json``: a copy of the approved contract with another goal and one check, its ``id`` forgotten."""
    data = json.loads(_file(project).read_text(encoding="utf-8"))
    data["goal"] = "The page has a heading"
    data["criteria"] = [
        {
            "id": "heading",
            "description": "The page shows a heading",
            "verification_method": "interactive_test",
            "check": {"expect": [{"kind": "visible", "target": {"role": "heading"}}]},
        }
    ]
    del data["approval"]
    copy = _file(project, "heading")
    copy.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return copy


def test_a_copy_that_kept_its_id_is_refused_and_names_the_file_the_id_and_the_fix(project: Path) -> None:
    _copy_with_the_old_id(project)
    store = ContractStore(project)

    with pytest.raises(ContractError) as refused:
        store.list()

    said = _said(str(refused.value))
    assert "heading.json" in said and '"todo-basics"' in said
    assert '"id":"heading"' in said  # the fix: what to write in the file


def test_approving_the_copy_leaves_the_contract_it_was_copied_from_as_it_was(project: Path) -> None:
    copy = _copy_with_the_old_id(project)
    original, copied = _file(project).read_bytes(), copy.read_bytes()

    result = _invoke("contract", "approve", "heading", "--dir", str(project))

    assert result.exit_code == 3, result.output
    _a_sentence(result)
    assert "heading.json" in _said(result.output) and '"todo-basics"' in _said(result.output)
    assert "Approved" not in result.output
    assert _file(project).read_bytes() == original  # its seven approved checks are still there
    assert copy.read_bytes() == copied


def test_a_replay_refuses_the_copy_instead_of_running_one_id_twice(project: Path) -> None:
    _copy_with_the_old_id(project)
    original = _file(project).read_bytes()

    result = _invoke("replay", "--dir", str(project), "--trace", "off")

    assert result.exit_code not in (0, 1), result.output  # neither a pass nor a verdict on the app
    assert "heading.json" in _said(result.output) and '"id":"heading"' in _said(result.output)
    assert "PASS" not in result.output
    assert _file(project).read_bytes() == original


def test_doctor_names_the_copy_instead_of_counting_two_approved_contracts(project: Path) -> None:
    _copy_with_the_old_id(project)

    [finding] = [f for f in project_findings(project) if f.area == "Contracts"]

    assert finding.status == "fail"
    assert "heading.json" in finding.detail and '"id": "heading"' in finding.detail
    assert "2 approved" not in finding.detail


def test_approve_writes_the_file_it_read_when_given_a_path(project: Path, tmp_path: Path) -> None:
    """A contract kept outside ``.contexer/contracts`` and named by its path is approved where it is."""
    elsewhere = tmp_path / "drafts" / "wip.json"
    elsewhere.parent.mkdir()
    data = json.loads(_file(project).read_text(encoding="utf-8"))
    del data["approval"]
    elsewhere.write_text(json.dumps(data), encoding="utf-8")
    original = _file(project).read_bytes()

    approved = ContractStore(project).approve(str(elsewhere), by="alice")

    assert approved.status == "approved"
    assert json.loads(elsewhere.read_text(encoding="utf-8"))["approval"]["by"] == "alice"
    assert _file(project).read_bytes() == original  # the contract of the same id in the project is not written


# -- a contract file that cannot be read (DX-16) ------------------------------------------------------------


def _cut_off(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    path.write_text(text[: len(text) // 2], encoding="utf-8")


def _unknown_action(project: Path) -> None:
    data = json.loads(_file(project).read_text(encoding="utf-8"))
    data["criteria"][0]["check"]["steps"][1]["action"] = "tap"
    _file(project).write_text(json.dumps(data, indent=2), encoding="utf-8")


EVERY_CONTRACT = [("contract", "list"), ("replay", "--trace", "off"), ("verify", "--all"), ("verify", "--contract", CONTRACT_ID)]


@pytest.mark.parametrize("command", EVERY_CONTRACT, ids=lambda command: " ".join(command))
def test_a_cut_off_contract_is_one_sentence_and_exit_3(project: Path, command: tuple[str, ...]) -> None:
    _cut_off(_file(project))

    result = _invoke(*command, "--dir", str(project))

    assert result.exit_code == 3, result.output
    _a_sentence(result)
    said = _said(result.output)
    assert "todo-basics.json" in said and "notvalidJSON" in said and "line148" in said  # where it stops being JSON


@pytest.mark.parametrize("command", EVERY_CONTRACT, ids=lambda command: " ".join(command))
def test_an_unknown_action_is_named_by_criterion_and_step_with_what_it_can_be(project: Path, command: tuple[str, ...]) -> None:
    _unknown_action(project)

    result = _invoke(*command, "--dir", str(project))

    assert result.exit_code == 3, result.output
    _a_sentence(result)
    said = _said(result.output)
    assert "todo-basics.json" in said
    assert "criterion1(add-shows-task),step2,action" in said  # counted as a person counts, and by the criterion's id
    assert "'tap'" in said and "'click','fill'" in said  # what it is, and what it can be
    assert "errors.pydantic.dev" not in said and "literal_error" not in said and "input_value" not in said


def test_doctor_says_the_same_sentence_about_a_contract_it_cannot_read(project: Path) -> None:
    _unknown_action(project)

    [finding] = [f for f in project_findings(project) if f.area == "Contracts"]

    assert finding.status == "fail"
    assert "criterion 1 (add-shows-task), step 2, action" in finding.detail and "'tap'" in finding.detail
    assert "pydantic" not in finding.detail and "validation error" not in finding.detail
    assert "\n" not in finding.detail  # one sentence


def test_contract_list_shows_the_contracts_it_can_read_and_names_the_one_it_cannot(project: Path) -> None:
    shutil.copyfile(_file(project), _file(project, "old-feature"))
    _cut_off(_file(project, "old-feature"))

    result = _invoke("contract", "list", "--dir", str(project))

    assert result.exit_code == 3, result.output
    _a_sentence(result)
    assert "approvedtodo-basics7/7executable" in _said(result.output)
    assert "old-feature.json" in _said(result.output) and "notvalidJSON" in _said(result.output)


def test_a_run_is_not_started_with_a_traceback_when_another_contract_cannot_be_read(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``contexer run --contract todo-basics`` reads every contract, to replay the others: the one asked for is fine."""
    from contexer.cli import run_cli

    monkeypatch.setattr(run_cli, "compiler_llm", lambda *_a, **_k: None)
    monkeypatch.setattr(run_cli, "crew_model", lambda *_a, **_k: None)
    shutil.copyfile(_file(project), _file(project, "old-feature"))
    _cut_off(_file(project, "old-feature"))
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps([{"notes.txt": "a turn"}]), encoding="utf-8")

    result = _invoke("run", "--dir", str(project), "--agent", "scripted", "--model", str(turns), "--contract", CONTRACT_ID, "--yes")

    assert result.exit_code == 3, result.output
    _a_sentence(result)
    assert "old-feature.json" in _said(result.output) and "notvalidJSON" in _said(result.output)
    assert not (project / "notes.txt").exists()  # no coding turn was taken


def test_contexer_test_reads_the_contracts_before_it_builds_a_model(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It read them after the Intent agent's model call, and ended in a traceback there."""
    from contexer.cli import test_cli

    built: list[str] = []
    monkeypatch.setattr(test_cli, "build_model", lambda *_a, **_k: built.append("a model"))
    _cut_off(_file(project))

    result = _invoke("test", "tasks can be added", "--dir", str(project), "--yes")

    assert result.exit_code == 3, result.output
    _a_sentence(result)
    assert "todo-basics.json" in _said(result.output) and "notvalidJSON" in _said(result.output)
    assert built == []
    assert not (project / ".contexer" / "runs").exists()  # and no app or browser was started


def _contexer_is_a_file(project: Path) -> None:
    shutil.rmtree(project / ".contexer")
    (project / ".contexer").write_text("notes\n", encoding="utf-8")


@pytest.mark.parametrize("command", [("replay",), ("init",), ("contract", "list")], ids=lambda command: " ".join(command))
def test_a_file_named_dot_contexer_is_a_sentence(project: Path, command: tuple[str, ...]) -> None:
    _contexer_is_a_file(project)

    result = _invoke(*command, "--dir", str(project))

    assert result.exit_code == 3, result.output
    _a_sentence(result)
    assert ".contexer" in _said(result.output) and "isafile" in _said(result.output)
    assert (project / ".contexer").read_text(encoding="utf-8") == "notes\n"  # the person's file is left alone


def test_doctor_says_that_dot_contexer_is_a_file(project: Path) -> None:
    _contexer_is_a_file(project)

    [finding] = [f for f in project_findings(project) if f.area == "Contracts"]

    assert finding.status == "fail" and "is a file" in finding.detail


# -- a contract saved by a Windows tool (DX-15) --------------------------------------------------------------


def test_a_contract_saved_with_a_byte_order_mark_is_read(project: Path) -> None:
    """Windows PowerShell 5.1's ``>`` and ``Out-File -Encoding utf8`` put the mark first; the JSON after it is fine."""
    path = _file(project)
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())

    [contract] = ContractStore(project).list()
    assert contract.id == CONTRACT_ID and contract.status == "approved"  # and its approval still holds

    listed = _invoke("contract", "list", "--dir", str(project))
    assert listed.exit_code == 0, listed.output
    assert "approvedtodo-basics7/7executable" in _said(listed.output)


def _save_as_utf_16(path: Path) -> None:
    path.write_bytes(b"\xff\xfe" + path.read_text(encoding="utf-8").encode("utf-16-le"))


@pytest.mark.parametrize("command", [("replay", "--trace", "off"), ("contract", "list")], ids=lambda command: " ".join(command))
def test_a_contract_saved_as_utf_16_is_a_sentence_that_says_to_save_it_as_utf_8(project: Path, command: tuple[str, ...]) -> None:
    _save_as_utf_16(_file(project))

    result = _invoke(*command, "--dir", str(project))

    assert result.exit_code == 3, result.output
    _a_sentence(result)
    said = _said(result.output)
    assert "todo-basics.json" in said and "UTF-16" in said and "SaveitasUTF-8" in said
    assert "codec" not in said and "0xff" not in said  # not the decoder's words


def test_doctor_says_to_save_a_utf_16_contract_as_utf_8(project: Path) -> None:
    _save_as_utf_16(_file(project))

    [finding] = [f for f in project_findings(project) if f.area == "Contracts"]

    assert finding.status == "fail"
    assert "todo-basics.json" in finding.detail and "Save it as UTF-8" in finding.detail


def test_a_contract_in_another_encoding_is_refused_the_same_way(project: Path) -> None:
    """Not UTF-16 either: a goal with an accented letter, saved in the Windows code page."""
    path = _file(project)
    path.write_bytes(path.read_text(encoding="utf-8").replace("Users can", "Usuários can").encode("cp1252"))

    with pytest.raises(ContractError) as refused:
        ContractStore(project).list()

    assert "todo-basics.json" in str(refused.value) and "Save it as UTF-8" in str(refused.value)
    assert "codec" not in str(refused.value)


# -- a key that is not a key, and a contract that checks nothing (REL-28) -----------------------------------


def _by_hand(project: Path, change) -> Path:
    """The contract as a person writing it by hand would have it: no approval yet, and ``change`` made to it."""
    path = _file(project)
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["approval"]
    change(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _criterias(data: dict) -> None:
    data["criterias"] = data.pop("criteria")


def _chek(data: dict) -> None:
    data["criteria"][5]["chek"] = data["criteria"][5].pop("check")


def _maxx(data: dict) -> None:
    data["criteria"][0]["check"]["expect"][1] = {"kind": "count", "target": {"role": "listitem"}, "min": 1, "maxx": 1}


@pytest.mark.parametrize(
    ("change", "where", "key", "meant"),
    [
        (_criterias, "", "criterias", "criteria"),
        (_chek, "criterion6(delete-removes-right-task):", "chek", "check"),
        (_maxx, "criterion1(add-shows-task),expectation2:", "maxx", "max"),
    ],
    ids=["criterias", "chek", "maxx"],
)
def test_a_misspelt_key_in_a_contract_file_is_refused_by_name(project: Path, change, where: str, key: str, meant: str) -> None:
    path = _by_hand(project, change)
    written = path.read_bytes()

    with pytest.raises(ContractError) as refused:
        ContractStore(project).load(CONTRACT_ID)
    said = _said(str(refused.value))
    assert "todo-basics.json" in said and f'{where}"{key}"isnotakey' in said and f'(didyoumean"{meant}"?)' in said

    approved = _invoke("contract", "approve", CONTRACT_ID, "--dir", str(project))
    assert approved.exit_code == 3, approved.output
    _a_sentence(approved)
    assert f'"{key}"' in _said(approved.output) and "Approved" not in approved.output
    assert path.read_bytes() == written  # nothing was approved, and nothing was written


def test_a_key_with_no_near_name_is_refused_with_the_keys_that_can_be_there(project: Path) -> None:
    path = _by_hand(project, lambda data: data["criteria"][0].update(priority="high"))

    with pytest.raises(ContractError) as refused:
        ContractStore(project).load(str(path))

    said = str(refused.value)
    assert 'criterion 1 (add-shows-task): "priority" is not a key of a criterion' in said
    assert "check, description, id, verification_method" in said


def test_every_contract_file_this_repository_ships_is_still_read() -> None:
    """The strictness is for misspellings. No file Contexer wrote, in any version's format here, has a key of its own."""
    from contexer.demo import DEMO_ROOT

    fixtures = sorted(FIXTURE.parent.glob("*/app"))
    assert len(fixtures) >= 7
    for app_dir in fixtures:
        assert ContractStore(app_dir).list(), app_dir
    assert ContractStore(FIXTURE / "app").load(str(DEMO_ROOT / "contract.json")).criteria


def test_what_the_store_writes_it_reads_again_with_every_part_a_contract_can_have(tmp_path: Path) -> None:
    from contexer.contract import Contract
    from contexer.contract.models import Unchecked, Unobservable
    from contexer.verification.checks import Check
    from contexer.verification.models import AcceptanceCriterion

    check = Check.model_validate(
        {
            "steps": [{"action": "fill", "target": {"placeholder": "Task"}, "value": "Milk"}],
            "expect": [{"kind": "css", "target": {"css": "body"}, "property": "color", "changed": True}],
            "login": False,
            "data": "no-reports",
        }
    )
    contract = Contract(
        id="everything",
        goal='The page says "Nothing in your reports stands out."',
        summary="s",
        origin="GitHub issue #7",
        criteria=[AcceptanceCriterion(id="a", description="d", check=check), AcceptanceCriterion(id="b", description="judged")],
        unchecked=[Unchecked(sentence="Nothing in your reports stands out.", reason="no such page")],
        unobservable=[Unobservable(description="Credentials are rotated")],
    ).approved_by("alice")
    store = ContractStore(tmp_path)
    store.save(contract)

    assert store.load("everything") == contract


def test_a_step_or_a_target_may_use_the_names_checks_have_always_taken(project: Path) -> None:
    """``selector`` for ``css`` and ``testid`` for ``test_id`` are read wherever a target is: a hand-written file may use them."""

    def change(data: dict) -> None:
        data["criteria"][0]["check"]["expect"][0]["target"] = {"selector": "li"}
        data["criteria"][0]["check"]["steps"][0]["target"] = {"testid": "new-task"}

    _by_hand(project, change)

    contract = ContractStore(project).load(CONTRACT_ID)
    first = contract.criteria[0].check
    assert first is not None and first.expect[0].target is not None and first.expect[0].target.css == "li"


def test_what_a_model_drafts_may_carry_more_than_a_file_may() -> None:
    """Only a file is read strictly. A draft with a note of the model's own is taken as before, without the note."""
    from contexer.contract import Contract
    from contexer.verification.checks import Check

    check = Check.model_validate({"expect": [{"kind": "no_errors", "confidence": 0.9}], "rationale": "the page must load"})
    assert check.expect[0].kind == "no_errors"
    drafted = Contract.model_validate({"id": "d", "goal": "g", "notes": "the model's own", "criteria": [{"id": "a", "description": "x", "why": "y"}]})
    assert drafted.criteria[0].id == "a"


def test_a_contract_with_no_criteria_is_not_approved(project: Path) -> None:
    path = _by_hand(project, lambda data: data.update(criteria=[]))
    written = path.read_bytes()

    with pytest.raises(ContractError, match="no criteria"):
        ContractStore(project).approve(CONTRACT_ID, by="alice")

    result = _invoke("contract", "approve", CONTRACT_ID, "--dir", str(project))
    assert result.exit_code == 3, result.output
    _a_sentence(result)
    assert "nocriteria" in _said(result.output) and "Approved" not in result.output
    assert path.read_bytes() == written


def test_judged_comes_from_the_flag_then_from_contexer_toml_then_is_advisory(project: Path) -> None:
    from contexer.cli.gate_cli import judged_policy

    assert judged_policy(project, None) == "advisory"
    (project / "contexer.toml").write_text('[gate]\njudged = "block"\n', encoding="utf-8")
    assert judged_policy(project, None) == "block"  # `verify` and `replay` never read it
    assert judged_policy(project, "advisory") == "advisory"  # the flag wins
    (project / "contexer.toml").write_text("[gate\n", encoding="utf-8")
    assert judged_policy(project, None) == "advisory"  # a file that cannot be read is reported by the command itself


def _one_criterion_with_no_check(project: Path) -> None:
    """The approved contract with the check of one criterion taken out, approved again: what ``"chek"`` used to leave."""
    store = ContractStore(project)
    contract = store.load(CONTRACT_ID)
    contract.criteria[5].check = None
    store.save(contract.model_copy(update={"approval": None}))
    store.approve(CONTRACT_ID, by="alice")


def test_under_block_a_replay_does_not_pass_a_criterion_that_has_no_check_from_the_file_and_from_the_flag(project: Path) -> None:
    _one_criterion_with_no_check(project)

    advisory = _invoke("replay", "--dir", str(project), "--trace", "off")
    assert advisory.exit_code == 0, advisory.output  # as before: advice

    flagged = _invoke("replay", "--dir", str(project), "--trace", "off", "--judged", "block")
    assert flagged.exit_code == 2, flagged.output
    assert "delete-removes-right-task" in _said(flagged.output) and "hasnocheck" in _said(flagged.output)
    assert "PASS" not in flagged.output

    (project / "contexer.toml").write_text('[gate]\njudged = "block"\n', encoding="utf-8")
    from_the_file = _invoke("replay", "--dir", str(project), "--trace", "off")
    assert from_the_file.exit_code == 2, from_the_file.output
    assert "hasnocheck" in _said(from_the_file.output)

    overridden = _invoke("replay", "--dir", str(project), "--trace", "off", "--judged", "advisory")
    assert overridden.exit_code == 0, overridden.output


# -- a contract nobody wants any more (`contexer contract remove`, DX-20) -----------------------------------


def _a_draft(project: Path, name: str = "page-says-hello") -> Path:
    """A draft beside the approved contract, as a run that nobody approved leaves one."""
    data = json.loads(_file(project).read_text(encoding="utf-8"))
    del data["approval"]
    data["id"], data["goal"] = name, "The page says hello"
    _file(project, name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return _file(project, name)


def test_contract_remove_deletes_a_draft_without_asking(project: Path) -> None:
    draft = _a_draft(project)

    result = _invoke("contract", "remove", "page-says-hello", "--dir", str(project))

    assert result.exit_code == 0, result.output
    assert "Removed" in result.output and "page-says-hello" in _said(result.output)
    assert not draft.exists() and _file(project).exists()  # the other contract is not touched
    assert [c.id for c in ContractStore(project).list()] == [CONTRACT_ID]


def test_contract_remove_asks_before_an_approved_contract(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.cli import test_cli

    monkeypatch.setattr(test_cli, "is_interactive", lambda: True)

    kept = CliRunner().invoke(app, ["contract", "remove", CONTRACT_ID, "--dir", str(project)], input="n\n")
    assert kept.exit_code == 0, kept.output
    assert "approved" in kept.output and "7checks" in _said(kept.output)  # what would be lost is said in the question
    assert "Nothing was removed" in kept.output and _file(project).exists()

    removed = CliRunner().invoke(app, ["contract", "remove", CONTRACT_ID, "--dir", str(project)], input="y\n")
    assert removed.exit_code == 0, removed.output
    assert not _file(project).exists()


def test_contract_remove_does_not_remove_an_approved_contract_when_nobody_can_answer(project: Path) -> None:
    result = _invoke("contract", "remove", CONTRACT_ID, "--dir", str(project))  # no terminal, no --yes

    assert result.exit_code == 2, result.output
    assert "Nothing was removed" in result.output and "--yes" in result.output
    assert _file(project).exists()

    yes = _invoke("contract", "remove", CONTRACT_ID, "--dir", str(project), "--yes")
    assert yes.exit_code == 0, yes.output
    assert not _file(project).exists()


def test_contract_remove_asks_about_a_file_it_cannot_read_and_can_remove_it(project: Path) -> None:
    """The error for such a file says to correct it or remove it. Whether it was approved cannot be known, so it asks."""
    draft = _a_draft(project, "old-feature")
    _cut_off(draft)

    unanswered = _invoke("contract", "remove", "old-feature", "--dir", str(project))
    assert unanswered.exit_code == 2, unanswered.output
    assert "cannotberead" in _said(unanswered.output) and draft.exists()

    result = _invoke("contract", "remove", "old-feature", "--dir", str(project), "--yes")
    assert result.exit_code == 0, result.output
    assert not draft.exists()
    assert _invoke("contract", "list", "--dir", str(project)).exit_code == 0  # the project's contracts can be read again


@pytest.mark.parametrize("name", ["no-such-contract", "../../index", "..\\..\\index", "todo-basics.json"])
def test_contract_remove_takes_the_id_of_a_contract_of_the_project_and_nothing_else(project: Path, name: str) -> None:
    before = sorted(p.relative_to(project).as_posix() for p in project.rglob("*") if p.is_file())

    result = _invoke("contract", "remove", name, "--dir", str(project), "--yes")

    assert result.exit_code == 3, result.output
    _a_sentence(result)
    assert "Nocontract" in _said(result.output)
    assert sorted(p.relative_to(project).as_posix() for p in project.rglob("*") if p.is_file()) == before


def test_the_gate_says_that_a_draft_can_be_approved_or_removed() -> None:
    from contexer.contract import Contract
    from contexer.gate import ContractOutcome, decide
    from contexer.verification.checks import CheckResult
    from contexer.verification.models import AcceptanceCriterion, CriterionResult, VerificationResult

    proven = CriterionResult(criterion_id="a", description="a", passed=True, method="assertion", check_result=CheckResult(criterion_id="a", passed=True))
    draft = Contract(id="page-says-hello", goal="g", criteria=[AcceptanceCriterion(id="a", description="a")])
    outcome = ContractOutcome(contract=draft, verification=VerificationResult(passed=True, criteria_results=[proven]))

    decision = decide([outcome])

    assert decision.outcome == "needs_action"
    assert "contexer contract approve page-says-hello" in decision.reasons[0]
    assert "contexer contract remove page-says-hello" in decision.reasons[0]
