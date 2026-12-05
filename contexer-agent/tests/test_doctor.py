"""`contexer doctor` and the browser-install diagnosis."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from contexer.appserver import RunningApp
from contexer.cli import app
from contexer.contract import Contract
from contexer.evidence import RunDir
from contexer.gate.session import VerificationSession
from contexer.observer.browser import INSTALL_HINT, LINUX_DEPS_HINT, browser_problem
from contexer.observer.models import BrowserObservation

PLAYWRIGHT_MISSING = (
    "BrowserType.launch: Executable doesn't exist at /ms-playwright/chromium-1234/chrome\n"
    "Looks like Playwright was just installed or updated."
)


def test_browser_problem_recognises_install_and_dependency_failures() -> None:
    assert browser_problem(PLAYWRIGHT_MISSING) == INSTALL_HINT
    assert browser_problem("Host system is missing dependencies to run browsers") == LINUX_DEPS_HINT
    assert browser_problem("net::ERR_CONNECTION_REFUSED") is None
    assert browser_problem(None) is None


class _BrokenObserver:
    async def observe(self, url: str, **kwargs: object) -> BrowserObservation:
        return BrowserObservation(url=url, success=False, error=f"Observer error: {PLAYWRIGHT_MISSING}")


@pytest.mark.anyio
async def test_missing_chromium_is_reported_as_the_fix_not_as_an_unreachable_app(tmp_path: Path) -> None:
    session = VerificationSession(tmp_path, RunDir.create(tmp_path), observer=_BrokenObserver())  # type: ignore[arg-type]
    result = await session.verify(RunningApp(url="http://127.0.0.1:1/", kind="external"), [Contract(id="c", goal="g")])
    assert result.decision.outcome == "error"
    assert result.decision.reasons == [INSTALL_HINT]


def test_doctor_passes_on_a_ready_static_project(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<h1>hi</h1>", encoding="utf-8")
    result = CliRunner().invoke(app, ["doctor", "--dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "Browser" in result.output and "static site" in result.output


def test_doctor_fails_on_a_project_it_cannot_start(tmp_path: Path) -> None:
    (tmp_path / "contexer.toml").write_text("[app\nbroken", encoding="utf-8")
    result = CliRunner().invoke(app, ["doctor", "--dir", str(tmp_path)])
    assert result.exit_code == 1
    assert "contexer.toml" in result.output


SIGN_IN = """\
[auth]
url = "/login"
steps = [
  { action = "fill", target = { label = "Email" }, value = "${DOCTOR_EMAIL}" },
  { action = "fill", target = { label = "Password" }, value = "${DOCTOR_PASSWORD}" },
]
expect = [{ kind = "url", contains = "/home" }]
"""


def _flat(output: str) -> str:
    """Doctor aligns its findings in columns and wraps long ones; compare the words."""
    return " ".join(output.split())


def test_doctor_names_missing_sign_in_secrets_and_reads_the_env_file(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<h1>hi</h1>", encoding="utf-8")
    (tmp_path / "contexer.toml").write_text(SIGN_IN, encoding="utf-8")
    missing = CliRunner().invoke(app, ["doctor", "--dir", str(tmp_path)])
    assert missing.exit_code == 1
    assert "DOCTOR_EMAIL, DOCTOR_PASSWORD" in _flat(missing.output) and "not set" in _flat(missing.output)

    (tmp_path / ".env").write_text("DOCTOR_EMAIL=a\nDOCTOR_PASSWORD=b\n", encoding="utf-8")
    ready = CliRunner().invoke(app, ["doctor", "--dir", str(tmp_path)])
    assert "signs in at /login with DOCTOR_EMAIL, DOCTOR_PASSWORD" in _flat(ready.output)


def test_doctor_says_which_model_opencode_would_build_with_and_where_it_came_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue 181: a run used a model nobody chose, and nothing before the run said which model it would be."""
    from contexer.cli import doctor_cli
    from contexer.config.project import load_project_config
    from tests.opencode_models import AZURE_ROOT, nothing_chosen, saved_by_setup

    def finding() -> doctor_cli.Finding | None:
        return doctor_cli._opencode_finding(load_project_config(tmp_path))

    nothing_chosen(monkeypatch, tmp_path)
    monkeypatch.setattr(doctor_cli.shutil, "which", lambda name: None)
    assert finding() is None  # OpenCode is not installed and not the agent a run would use: nothing to say

    # The settings of that run: Azure for Contexer, OpenCode as the coding agent, no model saved for it.
    saved_by_setup(provider="azure", model="gpt-5.4", base_url=AZURE_ROOT, agent="opencode")
    own = finding()
    assert own is not None and (own.area, own.status) == ("OpenCode model", "ok")
    assert own.detail == "azure/gpt-5.4 · Contexer's own model, as no coding model is set"
    assert doctor_cli._settings_finding().detail.startswith("azure · gpt-5.4 · coding agent opencode (saved in ")

    # A project that names the coding model itself.
    (tmp_path / "contexer.toml").write_text('[agent]\nmodel = "groq/llama-x"\n', encoding="utf-8")
    named = finding()
    assert named is not None and named.detail == "groq/llama-x · named in contexer.toml ([agent] model)"
    (tmp_path / "contexer.toml").unlink()

    # No model to give it: the run would be refused, and doctor says so first, with what to do.
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "qwen3")
    none = finding()
    assert none is not None and none.status == "warn"
    assert "OpenCode has no model to build with" in none.detail and "Ollama (local) · qwen3" in none.detail
    assert none.fix.startswith("Name one with --model provider/model")

    # OpenCode is installed and another agent is the one a run uses: what `--agent opencode` would get.
    monkeypatch.setenv("CONTEXER_AGENT", "claude-code")
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "azure")
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "gpt-5.4")
    assert finding() is None
    monkeypatch.setattr(doctor_cli.shutil, "which", lambda name: f"/bin/{name}" if name == "opencode" else None)
    beside = finding()
    assert beside is not None and beside.status == "ok"
    assert beside.detail == "with --agent opencode: azure/gpt-5.4 · Contexer's own model, as no coding model is set"


def test_doctor_shows_the_saved_coding_model_beside_the_saved_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from contexer.cli import doctor_cli
    from tests.opencode_models import AZURE_ROOT, nothing_chosen, saved_by_setup

    nothing_chosen(monkeypatch, tmp_path)
    assert doctor_cli._settings_finding().status == "warn"  # nothing saved yet
    saved_by_setup(provider="azure", model="gpt-5.4", base_url=AZURE_ROOT, agent="opencode", agent_model="azure/gpt-5.4")
    assert doctor_cli._settings_finding().detail.startswith("azure · gpt-5.4 · coding agent opencode on azure/gpt-5.4 (saved in ")


def test_doctor_warns_about_credentials_written_into_contexer_toml(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<h1>hi</h1>", encoding="utf-8")
    (tmp_path / "contexer.toml").write_text(SIGN_IN.replace("${DOCTOR_EMAIL}", "a@b.co").replace("${DOCTOR_PASSWORD}", "pw"), encoding="utf-8")
    result = CliRunner().invoke(app, ["doctor", "--dir", str(tmp_path)])
    assert "credentials written in contexer.toml" in _flat(result.output)


# -- whether the provider answers (DX-17) --------------------------------------------------------------


def _asking(monkeypatch: pytest.MonkeyPatch, handler) -> list[str]:
    """Doctor's one request to the provider goes to ``handler`` instead of the network. Returns the addresses asked."""
    import httpx

    from contexer.cli import doctor_cli

    asked: list[str] = []
    real = doctor_cli.ask_provider

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return handler(request)

    monkeypatch.setattr(doctor_cli, "ask_provider", lambda choice: real(choice, httpx.MockTransport(answer)))
    return asked


def _ollama(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tests.opencode_models import nothing_chosen

    nothing_chosen(monkeypatch, tmp_path)
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("CONTEXER_LLM_MODEL", "llama3")


def test_doctor_warns_when_the_saved_provider_does_not_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from contexer.cli import doctor_cli

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("All connection attempts failed", request=request)

    _ollama(monkeypatch, tmp_path)
    asked = _asking(monkeypatch, refuse)

    findings = {f.area: f for f in doctor_cli._model_findings("ollama", "llama3")}

    provider = findings["Provider"]
    assert provider.status == "warn"
    assert "could not reach Ollama (local) at http://localhost:11434/v1" in provider.detail
    assert "contexer setup" in provider.fix and "contexer run" in provider.fix
    assert asked == ["http://localhost:11434/v1/models"]  # one request, and the model's record did not ask again
    assert findings["Tool calling"].status == "ok"  # what is not known stays assumed, as before
    assert doctor_cli.PROVIDER_TIMEOUT <= 10  # doctor stays quick when nothing answers


def test_doctor_says_the_provider_answers_and_reads_the_model_from_that_one_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from contexer.cli import doctor_cli

    _ollama(monkeypatch, tmp_path)
    asked = _asking(monkeypatch, lambda _request: httpx.Response(200, json={"data": [{"id": "llama3", "context_length": 8192}]}))

    findings = {f.area: f for f in doctor_cli._model_findings("ollama", "llama3")}

    assert findings["Provider"].status == "ok" and "http://localhost:11434/v1" in findings["Provider"].detail
    assert "8,192 tokens" in findings["Context window"].detail
    assert len(asked) == 1


def test_doctor_warns_when_the_provider_refuses_the_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from contexer.cli import doctor_cli
    from tests.opencode_models import nothing_chosen

    nothing_chosen(monkeypatch, tmp_path)
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-not-a-real-key-0000")
    _asking(monkeypatch, lambda _request: httpx.Response(401, json={"error": "invalid key"}))

    provider = {f.area: f for f in doctor_cli._model_findings("groq", "llama-x")}["Provider"]

    assert provider.status == "warn" and "Groq rejected the key (HTTP 401)" in provider.detail
    assert "gsk-not-a-real-key-0000" not in provider.detail + provider.fix


def test_doctor_asks_nothing_of_a_provider_with_no_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The `claude-code` provider is a CLI and a login: there is no address to ask, and doctor starts no `claude`."""
    import httpx

    from contexer.cli import doctor_cli
    from tests.opencode_models import nothing_chosen

    nothing_chosen(monkeypatch, tmp_path)
    monkeypatch.setenv("CONTEXER_LLM_PROVIDER", "claude-code")
    asked = _asking(monkeypatch, lambda _request: httpx.Response(500))

    areas = [f.area for f in doctor_cli._model_findings("claude-code", "default")]

    assert "Provider" not in areas and asked == []


def test_the_whole_doctor_is_ready_with_a_warning_that_names_the_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("All connection attempts failed", request=request)

    (tmp_path / "index.html").write_text("<h1>hi</h1>", encoding="utf-8")
    _ollama(monkeypatch, tmp_path)
    _asking(monkeypatch, refuse)

    result = CliRunner().invoke(app, ["doctor", "--dir", str(tmp_path)])
    out = _flat(result.output)

    assert result.exit_code == 0, result.output  # a warning: replaying approved checks needs no model
    assert "ollama · llama3" in out and "could not reach Ollama (local) at http://localhost:11434/v1" in out
