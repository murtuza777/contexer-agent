"""What a person sees when they give Contexer something it cannot use. Each case was run by hand first
(2026-11-29) and showed a library's error text, did the wrong thing quietly, or said nothing."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from contexer.cli import app as cli
from contexer.config.project import ProjectConfigError, load_project_config

PAGE = "<!doctype html><title>Hi</title><h1>Hi</h1>"


@pytest.fixture
def site(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text(PAGE, encoding="utf-8")
    return tmp_path


def _said(result: object) -> str:
    return " ".join(str(getattr(result, "output", "")).split())


def test_a_wrong_value_in_contexer_toml_is_said_in_the_files_own_words(site: Path) -> None:
    (site / "contexer.toml").write_text('[app]\nhost = "example.com"\nport = "eighty"\n', encoding="utf-8")

    with pytest.raises(ProjectConfigError) as caught:
        load_project_config(site)

    said = str(caught.value)
    assert "[app] host" in said and "'127.0.0.1' or 'localhost'" in said and "example.com" in said
    assert "[app] port" in said
    assert "pydantic" not in said and "validation error" not in said and "type=" not in said


def test_a_wrong_value_under_auth_is_named_and_not_quoted(site: Path) -> None:
    (site / "contexer.toml").write_text('[auth]\nurl = "/login"\nsteps = "hunter2-the-password"\nexpect = []\n', encoding="utf-8")

    with pytest.raises(ProjectConfigError) as caught:
        load_project_config(site)

    assert "[auth] steps" in str(caught.value) and "hunter2" not in str(caught.value)


def test_a_url_that_is_not_an_address_is_refused_before_a_browser_starts(site: Path) -> None:
    result = CliRunner().invoke(cli, ["verify", "--all", "--url", "not a url", "--dir", str(site)])

    said = _said(result)
    assert result.exit_code == 3
    assert "--url" in said and "http://" in said and "not a url" in said
    assert "Playwright" not in said and "Protocol error" not in said


def test_an_app_nobody_answers_at_is_said_without_the_browsers_call_log(site: Path) -> None:
    result = CliRunner().invoke(cli, ["verify", "--all", "--url", "http://127.0.0.1:9", "--dir", str(site)])

    said = _said(result)
    assert result.exit_code == 3 and "unreachable at http://127.0.0.1:9" in said
    assert "Call log" not in said and "waiting until" not in said


def test_a_goal_of_only_spaces_is_no_goal(site: Path) -> None:
    result = CliRunner().invoke(cli, ["run", "   ", "--yes", "--dir", str(site)])

    assert result.exit_code == 2 and "what should be true when the work is done" in _said(result)
    assert not (site / ".contexer" / "contracts").exists()  # nothing was drafted from nothing


def test_the_mcp_server_says_when_its_folder_does_not_exist(tmp_path: Path) -> None:
    result = CliRunner().invoke(cli, ["mcp", "--dir", str(tmp_path / "gone")])

    assert result.exit_code == 2
    assert "gone" in _said(result) and "does not exist" in _said(result)
