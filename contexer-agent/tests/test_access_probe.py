"""AGT-4, second part: the signed-out access probe.

A browser check on one signed-in account cannot see an API that answers anyone. The probe records what the
signed-in pages read from the app's own API and asks for each again with no session. It uses no model, it
only sends GET requests to the app's own address, and what it finds is advice: it never changes a verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from contexer.appserver import open_app
from contexer.cli import app as cli
from contexer.config.project import load_project_config
from contexer.verification.access import probe_signed_out
from contexer.verification.runner import CheckRunner

pytestmark = pytest.mark.anyio

# One endpoint checks the session (notes), one forgot to (export), one is public on purpose (config).
SERVER = r'''
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = """<!doctype html><title>Notes</title><h1>%s</h1><p id=out></p>
<script>
  const reads = %s;
  Promise.all(reads.map(u => fetch(u).then(r => r.text()))).then(all => { document.getElementById("out").textContent = "loaded " + all.length; });
</script>"""
LOGIN = """<!doctype html><title>Sign in</title><h1>Sign in</h1>
<form action="/session"><button>Sign in</button></form><script>fetch("/api/config")</script>"""


class App(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def send(self, status, body, kind="text/html", headers=()):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers: self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        signed_in = "sid=ada" in (self.headers.get("Cookie") or "")
        path = self.path.split("?")[0]
        if path == "/api/config":
            return self.send(200, json.dumps({"theme": "light"}), "application/json")
        if path == "/api/export":  # the bug: nobody checks who is asking
            return self.send(200, json.dumps({"notes": [{"id": 1, "text": "ada's private note"}]}), "application/json")
        if path == "/api/notes":
            if not signed_in: return self.send(401, json.dumps({"error": "sign in"}), "application/json")
            return self.send(200, json.dumps([{"id": 1, "text": "ada's private note"}]), "application/json")
        if path == "/api/drafts":  # an empty answer proves nothing either way
            return self.send(200, "[]", "application/json")
        if path == "/session":
            return self.send(302, "", headers=[("Set-Cookie", "sid=ada; Path=/"), ("Location", "/")])
        if path == "/login":
            return self.send(200, LOGIN)
        if not signed_in:
            return self.send(302, "", headers=[("Location", "/login")])
        return self.send(200, PAGE % ("Notes", json.dumps(["/api/config", "/api/notes", "/api/export", "/api/drafts"])))


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), App).serve_forever()
'''

CONFIG = """\
[app]
start = '"{python}" server.py {{port}}'

[auth]
url = "/login"
steps = [{{ action = "click", target = {{ role = "button", name = "Sign in" }} }}]
expect = [{{ kind = "visible", target = {{ role = "heading", name = "Notes" }} }}]
"""

CONTRACT = {
    "version": 1,
    "id": "notes",
    "goal": "A signed-in person sees their notes",
    "criteria": [
        {
            "id": "sees-notes",
            "description": "The notes page loads",
            "verification_method": "interactive_test",
            "check": {"steps": [{"action": "goto", "value": "/"}], "expect": [{"kind": "text", "target": {"css": "#out"}, "equals": "loaded 4"}]},
        }
    ],
}


@pytest.fixture
def notes_app(tmp_path: Path) -> Path:
    (tmp_path / "server.py").write_text(SERVER, encoding="utf-8")
    (tmp_path / "contexer.toml").write_text(CONFIG.format(python=Path(sys.executable).as_posix()), encoding="utf-8")
    return tmp_path


async def test_a_read_that_answers_a_visitor_with_a_signed_in_persons_data_is_found(notes_app: Path) -> None:
    auth = load_project_config(notes_app).auth
    assert auth is not None
    with open_app(notes_app) as running:
        state = await CheckRunner().sign_in(running.url, auth.url, auth.as_check())
        report = await probe_signed_out(running.url, ["/"], state, public_pages=[auth.url, "/"])

    assert [(f.method, f.path, f.status) for f in report.findings] == [("GET", "/api/export", 200)]
    assert report.findings[0].seen_on == "/"
    assert report.reads == 4  # what the signed-in page read from the app's own API
    # /api/notes refused the visitor, /api/config is read by the public sign-in page too, /api/drafts was empty.
    assert report.refused == 1 and report.public == 1 and report.inconclusive == 1
    assert "ada's private note" not in json.dumps(report.as_dict())  # what was read stays out of the evidence


async def test_nothing_is_asked_of_another_site_and_nothing_but_get(notes_app: Path) -> None:
    (notes_app / "server.py").write_text(
        SERVER.replace('["/api/config", "/api/notes", "/api/export", "/api/drafts"]', '["/api/notes", "http://127.0.0.1:9/elsewhere"]'),
        encoding="utf-8",
    )
    auth = load_project_config(notes_app).auth
    assert auth is not None
    with open_app(notes_app) as running:
        state = await CheckRunner().sign_in(running.url, auth.url, auth.as_check())
        report = await probe_signed_out(running.url, ["/"], state, public_pages=[auth.url])

    assert report.reads == 1 and report.findings == []


def test_verify_with_probe_prints_the_finding_and_does_not_change_the_verdict(notes_app: Path) -> None:
    contracts = notes_app / ".contexer" / "contracts"
    contracts.mkdir(parents=True)
    (contracts / "notes.json").write_text(json.dumps(CONTRACT), encoding="utf-8")
    runner = CliRunner()
    assert runner.invoke(cli, ["contract", "approve", "notes", "--dir", str(notes_app)]).exit_code == 0

    result = runner.invoke(cli, ["verify", "--all", "--probe", "--dir", str(notes_app)])

    out = " ".join(result.output.split())
    assert result.exit_code == 0, result.output  # the check passed; a finding is advice
    assert "Access" in out and "GET /api/export" in out and "answered a signed-out visitor" in out
    [run] = (notes_app / ".contexer" / "runs").iterdir()
    saved = json.loads((run / "access.json").read_text(encoding="utf-8"))
    assert [f["path"] for f in saved["findings"]] == ["/api/export"]

    plain = runner.invoke(cli, ["verify", "--all", "--dir", str(notes_app)])
    assert plain.exit_code == 0 and "/api/export" not in plain.output  # only when asked for


def test_probe_without_a_sign_in_says_what_it_needs(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<!doctype html><title>Hi</title><h1>Hi</h1>", encoding="utf-8")
    contracts = tmp_path / ".contexer" / "contracts"
    contracts.mkdir(parents=True)
    contract = {**CONTRACT, "criteria": [{**CONTRACT["criteria"][0], "check": {"expect": [{"kind": "visible", "target": {"role": "heading", "name": "Hi"}}]}}]}
    (contracts / "notes.json").write_text(json.dumps(contract), encoding="utf-8")
    runner = CliRunner()
    assert runner.invoke(cli, ["contract", "approve", "notes", "--dir", str(tmp_path)]).exit_code == 0

    result = runner.invoke(cli, ["verify", "--all", "--probe", "--dir", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert "needs an [auth] sign-in" in " ".join(result.output.split())


async def test_an_agent_can_ask_for_the_probe_over_mcp_and_is_given_the_finding(notes_app: Path) -> None:
    """The probe's findings reached nobody but a person reading the terminal. An agent working in the project
    can ask for them, and is told they are advice it must not act on by weakening a check."""
    from mcp import Client

    from contexer.integrations.mcp_server import build_server

    contracts = notes_app / ".contexer" / "contracts"
    contracts.mkdir(parents=True)
    (contracts / "notes.json").write_text(json.dumps(CONTRACT), encoding="utf-8")
    assert CliRunner().invoke(cli, ["contract", "approve", "notes", "--dir", str(notes_app)]).exit_code == 0

    async with Client(build_server(notes_app)) as client:
        answer = await client.call_tool("contexer_probe", {})
    said = "\n".join(block.text for block in answer.content if getattr(block, "type", "") == "text")

    assert "GET /api/export answered a signed-out visitor" in said
    assert "/api/notes" not in said  # it refused the visitor: nothing to say
    assert "advice" in said and "ada's private note" not in said


async def test_a_failure_report_says_when_the_app_sent_the_browser_elsewhere() -> None:
    """The repair prompt, the MCP answer and the stop hook read ``failure_report``; only the one-line
    summary said the app had moved the browser, so the agent was never told."""
    from contexer.verification.checks import CheckResult

    result = CheckResult(
        criterion_id="x", passed=False, failed_step="step 2 'click button \"Save\"' (timeout)", blocked=True,
        redirect="from /app to /login", redirect_advice="it ran signed out because contexer.toml has no [auth] section",
    )  # fmt: skip
    report = result.failure_report()
    assert "the app sent the browser from /app to /login before the check did anything there" in report
    assert "no [auth] section" in report
