"""`contexer.toml` is read strictly: a name Contexer does not know is an error, not a setting that is quietly dropped.

Seen on 2026-12-04: `[apps]` for `[app]`, `rest` for `reset`, `[login]` for `[auth]` and the names of the
command-line flags used as keys all gave "Ready" from `contexer doctor` and a passing replay, while the
reset never ran, the checks ran signed out and no limit applied.
"""

from __future__ import annotations

import re
import shutil
import textwrap
from pathlib import Path

import pytest
from typer.testing import CliRunner

from contexer.cli import app as cli
from contexer.config.project import ProjectConfigError, load_project_config
from contexer.verification.checks import Expectation, Step

PACKAGE = Path(__file__).resolve().parents[1]
TODO = PACKAGE / "bench" / "fixtures" / "todo" / "app"

SIGN_IN = """\
url = "/login"
steps = [
  { action = "fill", target = { label = "Password" }, value = "hunter2-the-password" },
  { action = "click", target = { role = "button", name = "Sign in" } },
]
expect = [{ kind = "url", contains = "/dashboard" }]
"""


def _refusal(tmp_path: Path, text: str) -> str:
    (tmp_path / "contexer.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ProjectConfigError) as refused:
        load_project_config(tmp_path)
    return str(refused.value)


def _said(result: object) -> str:
    return " ".join(str(getattr(result, "output", "")).split())


# -- what the audit wrote, one at a time ----------------------------------------------------------

MISSPELT = [
    ('[apps]\nreset = "exit 1"\nport = 5173\n', ["[apps] is not a section; did you mean [app]?"]),
    (
        '[app]\nprot = 5173\nrest = "exit 1"\n',
        ["[app] prot is not a setting; did you mean port?", "[app] rest is not a setting; did you mean reset?"],
    ),
    (f"[login]\n{SIGN_IN}", ["[login] is not a section; did you mean [auth]?"]),
    ("[agent]\nmax_repair_round = 5\n", ["[agent] max_repair_round is not a setting; did you mean max_repair_rounds?"]),
    ("[agent]\nbudget = 1.0\n", ["[agent] budget is not a setting; did you mean budget_usd?"]),
    ("[limits]\ntoken = 200000\n", ["[limits] token is not a setting; did you mean tokens?"]),
    ('[compiler]\nprovidr = "anthropic"\n', ["[compiler] providr is not a setting; did you mean provider?"]),
    (f"[auth]\n{SIGN_IN}".replace("steps =", "step ="), ["[auth] step is not a setting; did you mean steps?"]),
    (f"[auth]\n{SIGN_IN}".replace("expect =", "expects ="), ["[auth] expects is not a setting; did you mean expect?"]),
    (f"[auth]\n{SIGN_IN}".replace("value =", "valeu ="), ["[auth] steps.0.valeu is not a setting; did you mean value?"]),
    # The names of the command-line flags, written as keys.
    ("[agent]\nbudget = 5\n", ["[agent] budget is not a setting; did you mean budget_usd?"]),
    ("[limits]\nmax_usd = 2\n", ["[limits] max_usd is not a setting; did you mean [agents] max_usd?"]),
    ("[limits]\nmax_tokens = 9\n", ["[limits] max_tokens is not a setting; did you mean tokens?"]),
    ("[agent]\nrounds = 3\n", ["[agent] rounds is not a setting; did you mean max_repair_rounds?"]),
]


@pytest.mark.parametrize(("text", "sentences"), MISSPELT, ids=[sentences[0] for _, sentences in MISSPELT])
def test_a_misspelt_section_or_key_is_refused_with_the_nearest_name(tmp_path: Path, text: str, sentences: list[str]) -> None:
    said = _refusal(tmp_path, text)
    assert said.startswith(f"Invalid {tmp_path / 'contexer.toml'}: ")
    for sentence in sentences:
        assert sentence in said


def test_the_sections_that_already_refused_say_it_the_same_way(tmp_path: Path) -> None:
    assert "[agents] max_usdd is not a setting; did you mean max_usd?" in _refusal(tmp_path, "[agents]\nmax_usdd = 2\n")
    assert "[review] dependency_lookupp is not a setting; did you mean dependency_lookup?" in _refusal(
        tmp_path, "[review]\ndependency_lookupp = false\n"
    )
    assert "extra inputs" not in _refusal(tmp_path, "[agents]\nmax_usdd = 2\n")


def test_the_tables_inside_a_section_are_read_as_strictly(tmp_path: Path) -> None:
    assert "[agents] triage.modle is not a setting; did you mean model?" in _refusal(tmp_path, '[agents.triage]\nmodle = "x"\n')
    assert "[agents] triag is not a setting; did you mean triage?" in _refusal(tmp_path, '[agents.triag]\nmodel = "x"\n')
    in_a_target = f"[auth]\n{SIGN_IN}".replace("label =", "labl =")
    assert "[auth] steps.0.target.labl is not a setting; did you mean label?" in _refusal(tmp_path, in_a_target)
    in_an_expectation = f"[auth]\n{SIGN_IN}".replace("contains =", "contain =")
    assert "[auth] expect.0.contain is not a setting; did you mean contains?" in _refusal(tmp_path, in_an_expectation)


def test_a_name_that_is_right_somewhere_else_is_pointed_there_before_a_guess_at_the_spelling(tmp_path: Path) -> None:
    # `max_steps` is near `max_usd`, but it is one agent's setting, written one table too high.
    assert (
        "[agents] max_steps is not a setting; it is a setting of the tables under it "
        "(intent, planner, tester, challenger, triage, diagnoser, reviewer)"
    ) in _refusal(tmp_path, "[agents]\nmax_steps = 8\n")
    assert "[agent] provider is not a setting; did you mean [compiler] provider?" in _refusal(tmp_path, '[agent]\nprovider = "azure"\n')
    assert "[limits] model is not a setting; did you mean [compiler] model or [agent] model?" in _refusal(
        tmp_path, '[limits]\nmodel = "gpt-5.4"\n'
    )
    # Inside a step, a name is a step's: one written a table too high is pointed down, and no other section is offered.
    step = '[auth]\nsteps = [{ action = "click", name = "Sign in", model = "x", target = { role = "button" } }]\nexpect = [{ kind = "no_errors" }]\n'
    said = _refusal(tmp_path, step)
    assert "[auth] steps.0.name is not a setting; it is a setting of the tables under it (target)" in said
    assert "[auth] steps.0.model is not a setting; the settings there are action, target, value" in said


def test_a_name_with_nothing_near_it_is_shown_the_names_there_are(tmp_path: Path) -> None:
    said = _refusal(tmp_path, '[gate]\ncolour = "red"\n')
    assert "[gate] colour is not a setting; the settings there are judged" in said
    said = _refusal(tmp_path, "[zzz]\nx = 1\n")
    assert "[zzz] is not a section; the sections are [app], [auth], [compiler], [gate], [agent], [agents], [limits], [review]" in said


def test_a_key_above_the_first_section_belongs_to_none(tmp_path: Path) -> None:
    said = _refusal(tmp_path, 'port = 5173\n\n[app]\nstart = "npm run dev"\n')
    assert "port is outside any section; did you mean [app] port?" in said


def test_every_unknown_name_is_said_up_to_five(tmp_path: Path) -> None:
    said = _refusal(tmp_path, "[app]\n" + "".join(f"zz{n} = 1\n" for n in range(7)))
    assert said.count("is not a setting") == 5 and said.endswith("; and 2 more")
    assert said.count("the settings there are start, port, host,") == 1  # the names of [app], once


def test_what_a_sign_in_types_is_never_quoted(tmp_path: Path) -> None:
    said = _refusal(tmp_path, f"[auth]\n{SIGN_IN}".replace("value =", "valeu ="))
    assert "valeu" in said and "hunter2" not in said


# -- what must still load -------------------------------------------------------------------------


def test_names_a_person_chooses_are_not_settings(tmp_path: Path) -> None:
    (tmp_path / "contexer.toml").write_text(
        '[app]\nstart = "npm run dev"\n\n[app.env]\nANY_NAME = "1"\nanother-one = "2"\n\n[app.data]\nno-reports = "npm run db:empty"\n',
        encoding="utf-8",
    )
    settings = load_project_config(tmp_path).app
    assert settings.env == {"ANY_NAME": "1", "another-one": "2"} and settings.data == {"no-reports": "npm run db:empty"}


def test_the_other_names_a_check_takes_are_taken_under_auth_too(tmp_path: Path) -> None:
    (tmp_path / "contexer.toml").write_text(
        "[auth]\n"
        'steps = [{ action = "click", target = { testid = "sign-in" } }, { action = "click", target = { selector = "#go" } }]\n'
        'expect = [{ kind = "css", target = { "data-testid" = "panel" }, property = "display", equals = "block" }]\n',
        encoding="utf-8",
    )
    auth = load_project_config(tmp_path).auth
    assert auth is not None
    assert [step.target.describe() for step in auth.steps if step.target] == ['[data-testid="sign-in"]', "css `#go`"]
    assert auth.expect[0].css_property == "display"


def test_what_a_model_drafts_for_a_check_is_read_as_before() -> None:
    """The strictness belongs to reading ``contexer.toml``. A model's extra field is still dropped, not an error."""
    step = Step.model_validate({"action": "click", "target": {"role": "button", "why": "it is the only one"}, "note": "x"})
    assert step.describe() == "click any button"
    assert Expectation.model_validate({"kind": "url", "contains": "/x", "confidence": 0.9}).contains == "/x"


def test_every_contexer_toml_in_the_repository_loads() -> None:
    found = [
        path
        for root in (PACKAGE / "bench", PACKAGE / "tests" / "fixtures", PACKAGE / "src" / "contexer" / "demo")
        if root.is_dir()
        for path in sorted(root.rglob("contexer.toml"))
        if "node_modules" not in path.parts
    ]
    assert len(found) >= 2  # guestbook-next and members
    for path in found:
        load_project_config(path.parent)


SECTION = re.compile(r"^\[(app|auth|compiler|gate|agent|agents|limits|review)[.\]]", re.MULTILINE)
TOML_BLOCK = re.compile(r"^[ \t]*```toml\n(.*?)^[ \t]*```", re.MULTILINE | re.DOTALL)  # also one indented under a list item
DOCUMENTS = [PACKAGE / "README.md", *sorted((PACKAGE / "docs").glob("*.md"))]


def _documented() -> list[tuple[str, str]]:
    """Every ```toml block of the README and docs/*.md that is a ``contexer.toml`` example: it has one of its sections."""
    examples: list[tuple[str, str]] = []
    for document in DOCUMENTS:
        blocks = [textwrap.dedent(block) for block in TOML_BLOCK.findall(document.read_text(encoding="utf-8"))]
        examples += [(f"{document.name}#{n}", block) for n, block in enumerate(blocks, 1) if SECTION.search(block)]
    return examples


def test_the_documents_have_examples_to_check() -> None:
    assert len(_documented()) >= 11  # 2 in the README, 6 in the guide, 3 in usage.md when this was written


@pytest.mark.parametrize(("name", "text"), _documented(), ids=[name for name, _ in _documented()])
def test_every_documented_contexer_toml_example_loads(tmp_path: Path, name: str, text: str) -> None:
    (tmp_path / "contexer.toml").write_text(text, encoding="utf-8")
    load_project_config(tmp_path)


# -- the commands ---------------------------------------------------------------------------------


@pytest.fixture
def todo_app(tmp_path: Path) -> Path:
    target = tmp_path / "todo"
    shutil.copytree(TODO, target, ignore=shutil.ignore_patterns("runs"))
    return target


@pytest.mark.parametrize("command", [("replay",), ("verify", "--all"), ("replay", "--url", "http://127.0.0.1:9")])
def test_replay_and_verify_stop_on_a_misspelt_key_before_the_app_starts(todo_app: Path, command: tuple[str, ...]) -> None:
    (todo_app / "contexer.toml").write_text('[app]\nrest = "exit 1"\n', encoding="utf-8")

    result = CliRunner().invoke(cli, [*command, "--dir", str(todo_app), "--trace", "off"])

    said = _said(result)
    assert result.exit_code == 3, result.output
    assert "[app] rest is not a setting; did you mean reset?" in said
    # No app was opened, served or asked: the line that names the app is not there, and nothing was checked.
    assert "ERROR: 0 verified" in said and "(static)" not in said and "(external)" not in said and "unreachable" not in said


def test_contexer_test_stops_on_a_misspelt_section(todo_app: Path) -> None:
    (todo_app / "contexer.toml").write_text(f"[login]\n{SIGN_IN}", encoding="utf-8")

    result = CliRunner().invoke(cli, ["test", "tasks can be added", "--dir", str(todo_app)])

    assert result.exit_code == 2, result.output
    assert "[login] is not a section; did you mean [auth]?" in _said(result)


def test_contexer_run_stops_on_a_misspelt_key_before_anything_is_drafted(todo_app: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("contexer run asks for git before it reads contexer.toml")
    (todo_app / "contexer.toml").write_text("[agent]\nbudget = 5\n", encoding="utf-8")

    result = CliRunner().invoke(cli, ["run", "--dir", str(todo_app), "--agent", "scripted", "tasks can be added"])

    said = _said(result)
    assert result.exit_code == 2, result.output
    assert "Not started" in said and "[agent] budget is not a setting; did you mean budget_usd?" in said
    assert not (todo_app / ".contexer" / "runs").exists()


# -- a file saved by Windows tools ----------------------------------------------------------------
# Windows PowerShell 5.1's `>` writes UTF-16 with a byte-order mark, and its `Set-Content -Encoding utf8`
# writes UTF-8 with one. The first ended `doctor` and `replay` in a traceback; the second was refused as
# "Invalid statement (at line 1, column 1)" for a first line that reads `[app]`.

SAVED_BY_WINDOWS = "[app]\r\nport = 5173\r\n"
NOT_UTF_8 = "it is not saved as UTF-8 (Windows PowerShell's `>` writes UTF-16); save it as UTF-8 and run again"


def test_a_byte_order_mark_is_read_past(tmp_path: Path) -> None:
    (tmp_path / "contexer.toml").write_bytes(b"\xef\xbb\xbf" + SAVED_BY_WINDOWS.encode("utf-8"))
    assert load_project_config(tmp_path).app.port == 5173


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "utf-32", "cp1252"])
def test_a_file_that_is_not_utf_8_is_one_sentence_that_says_how_to_save_it(tmp_path: Path, encoding: str) -> None:
    text = SAVED_BY_WINDOWS + '\r\n[app.env]\r\nGREETING = "café"\r\n'  # "é" is one byte in cp1252, and not UTF-8
    (tmp_path / "contexer.toml").write_bytes(text.encode(encoding))

    with pytest.raises(ProjectConfigError) as refused:
        load_project_config(tmp_path)

    said = str(refused.value)
    assert said == f"Invalid {tmp_path / 'contexer.toml'}: {NOT_UTF_8}"
    assert "save it as UTF-8" in said and "\n" not in said


def test_utf_16_with_no_mark_and_only_plain_letters_is_the_same_sentence(tmp_path: Path) -> None:
    """Every byte of it is valid UTF-8, so nothing fails to decode: it read as a TOML error about a character nobody typed."""
    (tmp_path / "contexer.toml").write_bytes(SAVED_BY_WINDOWS.encode("utf-16-le"))
    with pytest.raises(ProjectConfigError) as refused:
        load_project_config(tmp_path)
    assert str(refused.value) == f"Invalid {tmp_path / 'contexer.toml'}: {NOT_UTF_8}"


@pytest.mark.parametrize(
    ("command", "code"),
    [(("doctor",), 1), (("replay", "--trace", "off"), 3), (("verify", "--all"), 3), (("test", "tasks can be added"), 2)],
)
def test_the_commands_say_the_sentence_for_a_utf_16_file_and_show_no_traceback(todo_app: Path, command: tuple[str, ...], code: int) -> None:
    (todo_app / "contexer.toml").write_bytes(SAVED_BY_WINDOWS.encode("utf-16"))

    result = CliRunner().invoke(cli, [*command, "--dir", str(todo_app)])

    said = _said(result)
    assert result.exit_code == code, result.output
    assert not isinstance(result.exception, UnicodeDecodeError) and "Traceback" not in said
    assert "is not saved as UTF-8" in said and "save it as UTF-8" in said


def test_the_commands_read_a_file_with_a_byte_order_mark(todo_app: Path) -> None:
    (todo_app / "contexer.toml").write_bytes(b"\xef\xbb\xbf" + SAVED_BY_WINDOWS.encode("utf-8"))

    result = CliRunner().invoke(cli, ["doctor", "--dir", str(todo_app)])

    said = _said(result)
    assert "Invalid" not in said and "static site, served by Contexer" in said  # the file was read: the app is the finding
