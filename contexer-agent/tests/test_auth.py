"""Signed-in checks: [auth] in contexer.toml, ${SECRET} values, and signed-out checks."""

import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from contexer.agents import ScriptedAgent
from contexer.cli import app
from contexer.config.project import ProjectConfigError, load_project_config
from contexer.contract import ContractStore
from contexer.controller import RunSettings
from contexer.gate.models import RunResult
from contexer.graph import GraphController
from contexer.verification.checks import Check, MissingSecretError, expand_secrets
from contexer.verification.runner import CheckRunner
from contexer.workflow.app_server import StaticAppServer

pytestmark = pytest.mark.anyio

FIXTURE = Path(__file__).resolve().parents[1] / "bench" / "fixtures" / "members"
SECRETS = ("MEMBERS_EMAIL", "MEMBERS_PASSWORD")

AUTH_WITH_SECRETS = """\
[auth]
url = "/login.html"
steps = [
  { action = "fill", target = { label = "Email" }, value = "${MEMBERS_EMAIL}" },
  { action = "fill", target = { label = "Password" }, value = "${MEMBERS_PASSWORD}" },
  { action = "click", target = { role = "button", name = "Sign in" } },
]
expect = [{ kind = "visible", target = { role = "heading", name = "Dashboard" } }]
"""


@pytest.fixture
def members_app(tmp_path: Path) -> Iterator[Path]:
    target = tmp_path / "members"
    shutil.copytree(FIXTURE / "app", target, ignore=shutil.ignore_patterns("runs"))
    (target / "contexer.toml").write_text(AUTH_WITH_SECRETS, encoding="utf-8")
    yield target
    for name in SECRETS:  # a project .env is loaded into this process
        os.environ.pop(name, None)


def _verify(project: Path) -> tuple[int, RunResult]:
    result = CliRunner().invoke(app, ["replay", "--dir", str(project), "--trace", "off"])
    run = sorted((project / ".contexer" / "runs").iterdir())[-1]
    return result.exit_code, RunResult.model_validate_json((run / "result.json").read_text(encoding="utf-8"))


def test_auth_section_parses_into_a_signed_out_flow(members_app: Path) -> None:
    auth = load_project_config(members_app).auth
    assert auth is not None and auth.url == "/login.html"
    flow = auth.as_check()
    assert flow.login is False
    assert flow.secrets() == ["MEMBERS_EMAIL", "MEMBERS_PASSWORD"]


def test_auth_section_without_steps_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "contexer.toml").write_text('[auth]\nurl = "/login"\nsteps = []\nexpect = []\n', encoding="utf-8")
    with pytest.raises(ProjectConfigError):
        load_project_config(tmp_path)


def test_secrets_expand_from_the_environment_only_at_run_time() -> None:
    assert expand_secrets("${USER_A}:${USER_A}", {"USER_A": "x"}) == "x:x"
    assert expand_secrets("no placeholders", {}) == "no placeholders"
    with pytest.raises(MissingSecretError, match="MISSING_ONE"):
        expand_secrets("${MISSING_ONE}", {})


def test_login_flag_is_part_of_the_approved_content() -> None:
    store_free = Check.model_validate({"expect": [{"kind": "url", "contains": "/"}]})
    signed_out = Check.model_validate({"login": False, "expect": [{"kind": "url", "contains": "/"}]})
    # None (follow the project) is omitted on disk, so existing approvals keep their hash.
    assert "login" not in store_free.model_dump(mode="json", exclude_none=True)
    assert signed_out.model_dump(mode="json", exclude_none=True)["login"] is False
    assert signed_out.describe_lines()[0] == "as:     signed-out visitor"


def test_signs_in_with_secrets_from_the_project_env_file(members_app: Path) -> None:
    (members_app / ".env").write_text("MEMBERS_EMAIL=demo@example.com\nMEMBERS_PASSWORD=correct-horse\n", encoding="utf-8")
    code, result = _verify(members_app)

    assert code == 0, result.decision.reasons
    assert result.decision.outcome == "pass"
    verdicts = {
        r.criterion_id: r.verdict
        for o in result.contracts
        for r in (o.verification.criteria_results if o.verification else [])
    }
    # Signed-in checks saw the dashboard; the signed-out one saw the redirect.
    assert verdicts["welcomes-member"] == "verified"
    assert verdicts["anonymous-redirected"] == "verified"
    # The password never reaches the evidence.
    run = sorted((members_app / ".contexer" / "runs").iterdir())[-1]
    assert "correct-horse" not in (run / "result.json").read_text(encoding="utf-8")


def test_wrong_password_is_a_clear_sign_in_error_with_a_screenshot(members_app: Path) -> None:
    (members_app / ".env").write_text("MEMBERS_EMAIL=demo@example.com\nMEMBERS_PASSWORD=wrong\n", encoding="utf-8")
    code, result = _verify(members_app)

    assert code == 3
    assert result.decision.outcome == "error"
    [reason] = result.decision.reasons
    assert reason.startswith("Could not sign in with the [auth] flow in contexer.toml:")
    assert 'heading "Dashboard" is visible' in reason  # the expectation that did not hold
    assert "login.html" in reason  # where the browser ended up
    assert '"Invalid email or password"' in reason  # what the page said
    assert "wrong" not in reason
    run = sorted((members_app / ".contexer" / "runs").iterdir())[-1]
    assert (run / "sign-in.jpg").is_file()


def test_missing_secret_names_the_variable(members_app: Path) -> None:
    code, result = _verify(members_app)

    assert code == 3
    [reason] = result.decision.reasons
    assert "MEMBERS_EMAIL" in reason and "MEMBERS_PASSWORD" in reason and "not set" in reason


async def test_a_check_that_needs_login_without_auth_cannot_pass(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<!doctype html><meta charset='utf-8'><h1>Home</h1>", encoding="utf-8")
    check = Check.model_validate({"login": True, "expect": [{"kind": "visible", "target": {"text": "Home"}}]})
    with StaticAppServer(tmp_path) as server:
        [result] = await CheckRunner().run(server.url, [("needs-login", check)])
    assert not result.passed
    assert result.failed_step is not None and "no [auth] section" in result.failed_step


async def test_an_agent_that_breaks_sign_in_is_told_why_and_not_kept(members_app: Path) -> None:
    (members_app / ".env").write_text("MEMBERS_EMAIL=demo@example.com\nMEMBERS_PASSWORD=correct-horse\n", encoding="utf-8")
    good = (members_app / "auth.js").read_text(encoding="utf-8")
    forgets_session = good.replace("  localStorage.setItem(SESSION_KEY", "  // localStorage.setItem(SESSION_KEY")
    assert forgets_session != good
    agent = ScriptedAgent([{"auth.js": forgets_session}, {"auth.js": good}])
    controller = GraphController(
        members_app, agent, RunSettings(max_repair_rounds=1), runner=CheckRunner(action_timeout=1.5, expect_timeout=1.0)
    )
    outcome = await controller.run(ContractStore(members_app).load("members-basics"))

    assert outcome.terminal == "succeeded", outcome.reason
    assert [a.outcome for a in outcome.attempts] == ["error", "pass"]
    assert "No check could run" in agent.prompts[1] and "Could not sign in" in agent.prompts[1]


FORM = (
    "<!doctype html><meta charset='utf-8'><label>Email <input></label>"
    "<label>Password <input type=password></label><label>API token <input></label>"
)


async def test_typed_secrets_never_reach_the_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "index.html").write_text(FORM, encoding="utf-8")
    monkeypatch.setenv("SNAP_PASSWORD", "hunter2-pass")
    monkeypatch.setenv("SNAP_TOKEN", "tok-9f8e7d")
    from contexer.verification.checks import allow_secret_names

    allow_secret_names(["SNAP_PASSWORD", "SNAP_TOKEN"])  # as a project that names them in [auth] would
    check = Check.model_validate(
        {
            "steps": [
                {"action": "fill", "target": {"label": "Email"}, "value": "ada@example.com"},
                {"action": "fill", "target": {"label": "Password"}, "value": "${SNAP_PASSWORD}"},
                {"action": "fill", "target": {"label": "API token"}, "value": "${SNAP_TOKEN}"},
                {"action": "click", "target": {"role": "button", "name": "Sign in"}},  # no such button
            ],
            "expect": [{"kind": "url", "contains": "/"}],
        }
    )
    with StaticAppServer(tmp_path) as server:
        [result] = await CheckRunner(action_timeout=1.0).run(server.url, [("blocked", check)])

    assert result.blocked and result.ui_at_failure
    evidence = result.model_dump_json() + result.failure_report()
    assert "hunter2-pass" not in evidence and "tok-9f8e7d" not in evidence
    assert 'textbox "Password": ••••••' in result.ui_at_failure  # password fields are always masked
    assert 'textbox "API token": ••••••' in result.ui_at_failure  # ${NAME} values wherever they show
    assert 'textbox "Email": ada@example.com' in result.ui_at_failure  # ordinary input stays useful


async def test_signed_in_failures_keep_no_trace_unless_asked(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<!doctype html><meta charset='utf-8'><h1>Home</h1>", encoding="utf-8")
    failing = Check.model_validate({"expect": [{"kind": "visible", "target": {"text": "Not on the page"}}]})
    state = {"cookies": [], "origins": []}  # any signed-in state
    with StaticAppServer(tmp_path) as server:
        on_failure = CheckRunner(expect_timeout=0.5, trace="on-failure")
        [signed_in] = await on_failure.run(server.url, [("a", failing)], tmp_path / "e1", storage_state=state)
        [signed_out] = await on_failure.run(server.url, [("b", failing)], tmp_path / "e2")
        explicit = CheckRunner(expect_timeout=0.5, trace="on")
        [asked] = await explicit.run(server.url, [("c", failing)], tmp_path / "e3", storage_state=state)
    # A trace holds request headers, i.e. the session cookie, and CI uploads traces.
    assert signed_in.trace is None
    assert signed_out.trace is not None
    assert asked.trace is not None


def test_members_fixture_contract_is_approved() -> None:
    [contract] = ContractStore(FIXTURE / "app").list()
    assert contract.status == "approved"
    data = json.loads((FIXTURE / "app" / ".contexer" / "contracts" / "members-basics.json").read_text("utf-8"))
    assert any(c["check"].get("login") is False for c in data["criteria"])


def test_a_sign_in_that_breaks_outside_its_steps_is_still_a_sign_in_error(
    members_app: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (members_app / ".env").write_text("MEMBERS_EMAIL=demo@example.com\nMEMBERS_PASSWORD=correct-horse\n", encoding="utf-8")

    async def browser_closed(self: CheckRunner, *args: object, **kwargs: object) -> dict[str, object]:
        raise RuntimeError("Target page, context or browser has been closed")

    monkeypatch.setattr(CheckRunner, "sign_in", browser_closed)
    code, result = _verify(members_app)

    assert code == 3
    assert result.decision.outcome == "error"
    [reason] = result.decision.reasons
    assert reason.startswith("Could not sign in with the [auth] flow in contexer.toml:")
    assert "RuntimeError" in reason and "browser has been closed" in reason


async def test_a_check_the_app_sent_to_its_sign_in_page_says_so(members_app: Path) -> None:
    """Found on a real project: a teammate's clone had the contracts and no [auth], every signed-in check
    failed, and nothing said the app had sent the browser to its sign-in page."""
    members_only = Check.model_validate(
        {"steps": [{"action": "goto", "value": "/index.html"}], "expect": [{"kind": "visible", "target": {"role": "heading", "name": "Dashboard"}}]}
    )
    with StaticAppServer(members_app) as server:
        [result] = await CheckRunner(action_timeout=2.0).run(server.url, [("members-only", members_only)])

    assert not result.passed
    assert result.redirect == "from /index.html to /login.html"
    assert "the app sent the browser from /index.html to /login.html" in result.summary()
    assert "no [auth]" in result.summary()


async def test_a_signed_in_check_of_the_sign_in_page_says_it_started_signed_in(members_app: Path) -> None:
    """The other direction: a contract written before the project had [auth] checks the sign-in form, and
    once [auth] is there the app sends a signed-in browser away from that form."""
    os.environ.update(MEMBERS_EMAIL="demo@example.com", MEMBERS_PASSWORD="correct-horse")
    auth = load_project_config(members_app).auth
    assert auth is not None
    sign_in_form = Check.model_validate(
        {"steps": [{"action": "goto", "value": "/login.html"}, {"action": "click", "target": {"role": "button", "name": "Sign in"}}], "expect": [{"kind": "url", "contains": "login"}]}
    )
    runner = CheckRunner(action_timeout=2.0)
    with StaticAppServer(members_app) as server:
        state = await runner.sign_in(server.url, auth.url, auth.as_check())
        [result] = await runner.run(server.url, [("sign-in-form", sign_in_form)], storage_state=state)

    assert not result.passed and result.redirect == "from /login.html to /index.html"
    assert '"login": false' in result.summary() and "signed in" in result.summary()


async def test_a_check_that_moved_by_its_own_click_is_not_called_a_redirect(members_app: Path) -> None:
    os.environ.update(MEMBERS_EMAIL="demo@example.com", MEMBERS_PASSWORD="correct-horse")
    signs_in = Check.model_validate(
        {
            "login": False,
            "steps": [
                {"action": "goto", "value": "/login.html"},
                {"action": "fill", "target": {"label": "Email"}, "value": "${MEMBERS_EMAIL}"},
                {"action": "fill", "target": {"label": "Password"}, "value": "${MEMBERS_PASSWORD}"},
                {"action": "click", "target": {"role": "button", "name": "Sign in"}},
            ],
            "expect": [{"kind": "visible", "target": {"role": "heading", "name": "No such heading"}}],
        }
    )
    from contexer.verification.checks import allow_secret_names

    allow_secret_names(list(SECRETS))
    with StaticAppServer(members_app) as server:
        [result] = await CheckRunner(action_timeout=2.0).run(server.url, [("signs-in", signs_in)])

    assert not result.passed and result.redirect == "" and "sent the browser" not in result.summary()


def test_a_refused_sign_in_on_a_started_app_says_where_the_app_was_opened(members_app: Path) -> None:
    """Found on a real app: it refused the sign-in because of the address it was opened at, and the only
    advice was to check the password."""
    import sys

    with (members_app / "contexer.toml").open("a", encoding="utf-8") as config:
        config.write(f'\n[app]\nstart = \'"{Path(sys.executable).as_posix()}" -m http.server {{port}} --bind 127.0.0.1\'\nport = 5197\n')
    (members_app / ".env").write_text("MEMBERS_EMAIL=demo@example.com\nMEMBERS_PASSWORD=wrong\n", encoding="utf-8")

    code, result = _verify(members_app)

    [reason] = result.decision.reasons
    assert code == 3 and reason.startswith("Could not sign in with the [auth] flow in contexer.toml:")
    assert "Contexer opened the app at http://127.0.0.1:5197/" in reason
    assert "`host` and `port` under [app]" in reason and "wrong" not in reason


async def test_the_page_checks_are_drafted_from_is_where_sign_in_lands(members_app: Path) -> None:
    """Found on a real app: its "/" is a public landing page even for a signed-in person, and the signed-in
    app is at /app. Checks were drafted from the landing page, so the model never saw the app's own menu
    and wrote a check that clicked "Create a free account"."""
    from contexer.appserver import open_app
    from contexer.evidence import RunDir
    from contexer.gate.session import VerificationSession

    (members_app / ".env").write_text("MEMBERS_EMAIL=demo@example.com\nMEMBERS_PASSWORD=correct-horse\n", encoding="utf-8")
    session = VerificationSession(members_app, RunDir.create(members_app))
    with open_app(members_app) as running:
        seen = await session.observe(running)

    assert seen.success and 'heading "Dashboard"' in seen.ui_snapshot
    first = seen.ui_snapshot.splitlines()[0]
    assert first.startswith("Page address: /index.html") and "signed in" in first and "goto" in first
