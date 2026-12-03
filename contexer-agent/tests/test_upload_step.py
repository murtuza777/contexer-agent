"""An ``upload`` step: a check can set a file input, with a file that is already in the project.

A feature that starts with an upload (a lab report, an avatar, a CSV import) could not be checked through
its page: no step set a file input. In a field test the form was a label with visible text around a
visually hidden ``<input type="file">``. The step names a file by its path in the project and nothing
else: a path that leaves the project, names a secret or is too large is refused before anything is sent.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from contexer.checkpoint.shadow import left_out
from contexer.contract import Contract, ContractStore
from contexer.evidence.rundir import RunDir
from contexer.gate.session import VerificationSession
from contexer.verification import uploads
from contexer.verification.checks import Check, Step
from contexer.verification.models import AcceptanceCriterion
from contexer.verification.runner import CheckRunner
from contexer.workflow.app_server import StaticAppServer
from contexer.workflow.criteria import CHECK_DSL_GUIDE

pytestmark = pytest.mark.anyio

APP = """<!doctype html><html><head><meta charset="utf-8"><title>Reports</title>
<style>.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);border:0}</style>
</head><body>
<label><span>Choose a file</span><input type="file" class="sr-only" accept="application/pdf,image/jpeg"></label>
<label for="lab">Lab report</label><input type="file" id="lab" style="display:none">
<input type="file" data-testid="avatar">
<button id="browse" type="button">Browse</button><input type="file" id="behind" hidden>
<button id="save" type="button">Save</button>
<p id="out">no file</p>
<script>
  for (const input of document.querySelectorAll('input[type="file"]')) {
    input.addEventListener("change", () => {
      const file = input.files[0];
      document.getElementById("out").textContent = file ? `${file.name} ${file.size} bytes` : "no file";
    });
  }
  document.getElementById("browse").addEventListener("click", () => document.getElementById("behind").click());
</script></body></html>
"""
REPORT = "tests/fixtures/report.pdf"
CONTENT = b"%PDF-1.4 a small report\n"
CHOSEN = {"kind": "text", "target": {"css": "#out"}, "equals": f"report.pdf {len(CONTENT)} bytes"}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "tests" / "fixtures").mkdir(parents=True)
    (root / REPORT).write_bytes(CONTENT)
    (root / ".env").write_text("TOKEN=not-for-upload\n", encoding="utf-8")
    (root / "data").mkdir()
    (root / "data" / "app.db").write_bytes(b"local data")
    return root


@pytest.fixture
def app_url(tmp_path: Path):
    served = tmp_path / "app"
    served.mkdir()
    (served / "index.html").write_text(APP, encoding="utf-8")
    with StaticAppServer(served) as server:
        yield server.url


@pytest.fixture
def runner(project: Path) -> CheckRunner:
    return CheckRunner(action_timeout=1.0, expect_timeout=1.0, project_root=project)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every file handed to the browser, by either way Playwright has of setting one."""
    from playwright.async_api import ElementHandle, FileChooser

    calls: list[Any] = []
    for owner, name in ((ElementHandle, "set_input_files"), (FileChooser, "set_files")):
        real = getattr(owner, name)

        def spy(real: Any = real) -> Any:
            async def wrapped(self: Any, files: Any, **kwargs: Any) -> None:
                calls.append(files)
                await real(self, files, **kwargs)

            return wrapped

        monkeypatch.setattr(owner, name, spy())
    return calls


def upload(target: dict, value: str = REPORT) -> dict:
    return {"action": "upload", "target": target, "value": value}


def check(steps: list[Any], expect: list[dict] | None = None) -> Check:
    made = Check.model_validate({"steps": [], "expect": expect or [CHOSEN]})
    made.steps = [s if isinstance(s, Step) else Step.model_validate(s) for s in steps]
    return made


# -- it uploads -----------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    [
        {"label": "Choose a file"},  # the label wraps a visually hidden input
        {"label": "Lab report"},  # label for=id, the input display: none
        {"test_id": "avatar"},
        {"text": "Choose a file"},  # the words of the label, not the input
        {"role": "button", "name": "Browse"},  # a button whose click opens the file chooser
    ],
    ids=["label-wraps-hidden-input", "label-for-id", "test-id", "text-of-the-label", "button-opens-chooser"],
)
async def test_a_check_uploads_a_file_of_the_project(app_url: str, runner: CheckRunner, sent: list[Any], target: dict) -> None:
    [result] = await runner.run(app_url, [("upload", check([upload(target)]))])
    assert result.passed, result.failure_report()
    assert len(sent) == 1  # the spy the refusals below rely on does see an upload


async def test_the_evidence_names_the_file_and_its_size_never_its_content(app_url: str, runner: CheckRunner) -> None:
    [result] = await runner.run(app_url, [("upload", check([upload({"label": "Choose a file"})]))])
    assert result.passed, result.failure_report()
    assert result.uploads == [f"{REPORT} ({len(CONTENT)} bytes)"]
    assert f"uploaded {REPORT} ({len(CONTENT)} bytes)" in result.summary()
    assert "small report" not in result.model_dump_json()


async def test_a_target_that_is_no_file_input_is_blocked_and_says_so(app_url: str, runner: CheckRunner, sent: list[Any]) -> None:
    [result] = await runner.run(app_url, [("upload", check([upload({"role": "button", "name": "Save"})]))])
    assert not result.passed and result.blocked
    assert "is not a file input, and clicking it opened no file chooser" in (result.failed_step or "")
    assert sent == []


# -- what it refuses ------------------------------------------------------------


def unchecked(value: str) -> Step:
    """A step as a contract edited by hand, or written before a rule existed, could hold it."""
    return Step.model_construct(action="upload", target=Step.model_validate(upload({"label": "Choose a file"})).target, value=value)


@pytest.mark.parametrize(
    ("value", "rule"),
    [
        ("../outside.pdf", "may not contain '..'"),
        ("tests/../../outside.pdf", "may not contain '..'"),
        ("/etc/passwd", "relative to the project"),
        ("C:\\Users\\x\\report.pdf", "forward slashes"),
        ("C:/Users/x/report.pdf", "may not contain ':'"),
        ("\\\\server\\share\\x", "forward slashes"),
        ("https://example.com/report.pdf", "may not contain ':'"),
        ("${CONTEXER_TEST_FILE}", "may not contain ${"),
        ("", "names no file"),
        (".env", "secret or local data"),
        (".ENV", "secret or local data"),
        ("data/app.db", "secret or local data"),
        ("node_modules/pkg/index.js", "secret or local data"),
        (".env.", "may not end with a dot or a space"),
        ("tests/fixtures/missing.pdf", "no such file in the project"),
        ("tests/fixtures", "not a regular file"),
    ],
)
async def test_a_refused_path_fails_the_check_and_nothing_is_uploaded(
    app_url: str, runner: CheckRunner, sent: list[Any], value: str, rule: str
) -> None:
    [result] = await runner.run(app_url, [("upload", check([unchecked(value)]))])
    assert not result.passed and result.blocked
    assert rule in (result.failed_step or ""), result.failed_step
    assert "step 1" in (result.failed_step or "")
    assert sent == []


async def test_a_file_over_the_size_cap_is_refused(
    app_url: str, runner: CheckRunner, sent: list[Any], project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(uploads, "MAX_UPLOAD_BYTES", len(CONTENT) - 1)
    [result] = await runner.run(app_url, [("upload", check([unchecked(REPORT)]))])
    assert not result.passed and result.blocked
    assert "larger than the" in (result.failed_step or "") and sent == []


async def test_a_link_that_points_out_of_the_project_is_refused(
    app_url: str, runner: CheckRunner, sent: list[Any], project: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "outside.pdf").write_bytes(b"not the project's")
    link = project / "tests" / "fixtures" / "linked"
    try:
        os.symlink(elsewhere, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        if os.name != "nt":
            pytest.skip("this machine does not let the test make a symbolic link")
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(link))  # Windows without the right to make a symbolic link
    assert (link / "outside.pdf").is_file()
    [result] = await runner.run(app_url, [("upload", check([unchecked("tests/fixtures/linked/outside.pdf")]))])
    assert not result.passed and result.blocked
    assert "outside the project" in (result.failed_step or "") and sent == []


async def test_a_link_to_a_secret_inside_the_project_is_refused(
    app_url: str, runner: CheckRunner, sent: list[Any], project: Path
) -> None:
    try:
        os.symlink(project / ".env", project / "tests" / "fixtures" / "settings.txt")
    except (OSError, NotImplementedError):
        pytest.skip("this machine does not let the test make a symbolic link")
    [result] = await runner.run(app_url, [("upload", check([unchecked("tests/fixtures/settings.txt")]))])
    assert not result.passed and "secret or local data" in (result.failed_step or "") and sent == []


async def test_a_refused_upload_stops_the_check_before_any_step_runs(app_url: str, runner: CheckRunner, sent: list[Any]) -> None:
    # The browse button would open a chooser; the check is refused before it is clicked.
    steps = [{"action": "click", "target": {"role": "button", "name": "Browse"}}, unchecked("../x")]
    [result] = await runner.run(app_url, [("upload", check(steps))])
    assert not result.passed and "step 2" in (result.failed_step or "")
    assert result.screenshot is None and sent == []


async def test_a_runner_with_no_project_folder_refuses_to_upload(app_url: str, sent: list[Any]) -> None:
    runner = CheckRunner(action_timeout=1.0, expect_timeout=1.0)
    [result] = await runner.run(app_url, [("upload", check([upload({"label": "Choose a file"})]))])
    assert not result.passed and result.blocked
    assert "was not given the project folder" in (result.failed_step or "") and sent == []


def test_the_file_is_read_once_and_that_is_what_is_sent(project: Path) -> None:
    found = uploads.read_upload(project, REPORT)
    assert (found.name, found.size, found.content, found.mime_type) == ("report.pdf", len(CONTENT), CONTENT, "application/pdf")
    assert found.describe() == f"{REPORT} ({len(CONTENT)} bytes)"


def test_a_size_reads_as_a_person_would_say_it() -> None:
    assert [uploads.size_text(n) for n in (0, 1023, 1024, 1536, 5 * 1024 * 1024)] == ["0 bytes", "1023 bytes", "1.0 KB", "1.5 KB", "5.0 MB"]


# -- the model ------------------------------------------------------------------


@pytest.mark.parametrize(
    "step",
    [
        {"action": "upload", "target": {"label": "Choose a file"}},
        {"action": "upload", "value": REPORT},
        upload({"label": "x"}, "../x"),
        upload({"label": "x"}, "/etc/passwd"),
        upload({"label": "x"}, "C:\\x"),
        upload({"label": "x"}, ".env"),
        upload({"label": "x"}, "config/.env.local"),
        upload({"label": "x"}, "${CONTEXER_TEST_FILE}"),
        upload({"label": "x"}, "file:///etc/passwd"),
        upload({"label": "x"}, "  "),
    ],
)
def test_a_contract_with_a_wrong_upload_step_is_refused_when_it_is_read(step: dict) -> None:
    with pytest.raises(ValidationError):
        Step.model_validate(step)


def test_an_upload_step_reads_like_the_others() -> None:
    step = Step.model_validate(upload({"label": "Choose a file"}, "  tests/fixtures/report.pdf "))
    assert step.value == REPORT
    assert step.describe() == 'upload tests/fixtures/report.pdf to field labelled "Choose a file"'


def test_a_path_is_not_a_secret() -> None:
    assert check([upload({"label": "Choose a file"})]).secrets() == []


def test_a_contract_with_an_upload_step_round_trips_and_keeps_its_approval(tmp_path: Path) -> None:
    made = check([upload({"label": "Choose a file"})])
    contract = Contract(
        id="upload-report",
        goal="A patient can upload a lab report",
        criteria=[AcceptanceCriterion(id="crit-1", description="The chosen file is named", check=made)],
    )
    store = ContractStore(tmp_path)
    store.save(contract)
    approved = store.approve("upload-report", by="alice")
    loaded = store.load("upload-report")
    assert loaded.status == "approved" and loaded.content_hash() == approved.content_hash()
    step = loaded.criteria[0].check.steps[0]  # type: ignore[union-attr]
    assert (step.action, step.value) == ("upload", REPORT)

    step.value = "tests/fixtures/other.pdf"
    assert loaded.status == "modified"  # the file a check uploads is part of what was approved


# -- the shared rule and the wiring ---------------------------------------------


def test_what_the_snapshots_leave_out_is_one_rule() -> None:
    assert all(left_out(name) for name in (".env", "api/.env.local", ".ENV", "data/app.sqlite", "node_modules/x/y.js", "server.log"))
    assert not any(left_out(name) for name in (".env.example", "tests/fixtures/report.pdf", "src/environment.ts"))


def test_a_replay_of_a_project_knows_its_folder(tmp_path: Path) -> None:
    session = VerificationSession(tmp_path, RunDir.create(tmp_path))
    assert session.verifier.runner.project_root == tmp_path.resolve()


def test_the_drafting_rules_say_how_to_upload() -> None:
    assert '"action": "upload"' in CHECK_DSL_GUIDE
    assert "already in the project" in CHECK_DSL_GUIDE and "never invent a path" in CHECK_DSL_GUIDE
