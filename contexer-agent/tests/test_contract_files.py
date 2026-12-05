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
