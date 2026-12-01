"""What a coding agent's tools leave in a project, and the project's secrets (SEC-11).

Found in a field test on a real app: the coding agent ran ``cat .env``, signed in with the test account
through a browser tool from the person's own OpenCode configuration, and that tool left
``.playwright-mcp/page-*.yml`` (dumps of signed-in pages) in the project. The hand-over commit staged
them, and they were pushed to a public repository.
"""

from pathlib import Path

import pytest

from contexer.checkpoint import ShadowRepo
from contexer.checkpoint.shadow import DEFAULT_EXCLUDES
from contexer.controller.prompts import implement_prompt
from contexer.github.handoff import hand_off, plan_handoff
from contexer.workflow.inspector import RepositoryInspector
from tests.loop_helpers import contract, copy_todo
from tests.test_handoff import GOOD_JS, FakeGitHub, _run, git, repo  # noqa: F401  (a fixture and helpers)

pytestmark = pytest.mark.anyio

DUMP = '- textbox "Email": someone@example.com\n- heading "Your account"\n'
PLUGIN = ".opencode/plugins/contexer.js"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def test_what_a_tool_left_is_in_no_snapshot_and_no_diff(tmp_path: Path) -> None:
    _write(tmp_path, "index.html", "<h1>hi</h1>\n")
    shadow = ShadowRepo(tmp_path)
    before = shadow.snapshot()

    _write(tmp_path, "src/new.py", "print('new')\n")
    _write(tmp_path, ".playwright-mcp/page-1.yml", DUMP)
    _write(tmp_path, "web/.playwright-mcp/page-2.yml", DUMP)  # a tool started in a folder of the project
    _write(tmp_path, "playwright-report/index.html", "<p>someone@example.com</p>\n")
    _write(tmp_path, "test-results/sign-in/trace.txt", "someone@example.com\n")
    _write(tmp_path, PLUGIN, "// contexer: OpenCode plugin\n")  # `contexer init --agent opencode` wrote it: it is the project's
    after = shadow.snapshot()

    assert shadow.changed_paths(before, after) == [PLUGIN, "src/new.py"]
    assert "someone@example.com" not in shadow.diff(before, after)


def test_a_revert_leaves_those_folders_as_they_are(tmp_path: Path) -> None:
    _write(tmp_path, "index.html", "<h1>hi</h1>\n")
    _write(tmp_path, "test-results/mine.txt", "the person's own file, written before the run\n")
    shadow = ShadowRepo(tmp_path)
    before = shadow.snapshot()

    _write(tmp_path, "src/new.py", "print('new')\n")
    _write(tmp_path, ".playwright-mcp/page-1.yml", DUMP)
    _write(tmp_path, "test-results/mine.txt", "changed while the agent worked\n")
    shadow.restore(before)

    assert not (tmp_path / "src" / "new.py").exists()  # the agent's work is reverted
    assert (tmp_path / "test-results" / "mine.txt").read_text(encoding="utf-8") == "changed while the agent worked\n"
    assert (tmp_path / ".playwright-mcp" / "page-1.yml").is_file()  # never recorded, so never deleted


def test_a_snapshot_repository_made_before_this_stops_recording_them(tmp_path: Path) -> None:
    """The project the leak was found in already has a snapshot repository, with the dumps in it."""
    _write(tmp_path, "index.html", "<h1>hi</h1>\n")
    shadow = ShadowRepo(tmp_path)
    shadow.snapshot()
    exclude = shadow.git_dir / "info" / "exclude"
    earlier = [line for line in DEFAULT_EXCLUDES if "playwright" not in line and "test-results" not in line]
    exclude.write_text("\n".join(earlier) + "\n", encoding="utf-8")  # the list as it was written before this ticket
    _write(tmp_path, ".playwright-mcp/page-1.yml", DUMP)
    shadow._git("add", "--force", "--", ".playwright-mcp/page-1.yml")  # and a dump an earlier run recorded

    before = shadow.snapshot()
    assert ".playwright-mcp/" in exclude.read_text(encoding="utf-8").splitlines()
    _write(tmp_path, ".playwright-mcp/page-1.yml", DUMP + "- button \"Sign out\"\n")
    _write(tmp_path, ".playwright-mcp/page-2.yml", DUMP)
    _write(tmp_path, "src/new.py", "print('new')\n")
    after = shadow.snapshot()

    assert shadow.changed_paths(before, after) == ["src/new.py"]
    shadow.restore(before)
    assert (tmp_path / ".playwright-mcp" / "page-1.yml").is_file() and (tmp_path / ".playwright-mcp" / "page-2.yml").is_file()


async def test_the_hand_over_leaves_the_dump_out_and_says_so(repo: Path) -> None:  # noqa: F811
    plan = plan_handoff(repo)
    turn = {"app.js": GOOD_JS, "src/new.py": "print('new')\n", ".playwright-mcp/page-1.yml": DUMP, PLUGIN: "// contexer: OpenCode plugin\n"}
    outcome, approved = await _run(repo, [turn])
    assert outcome.terminal == "succeeded"
    assert sorted(outcome.changed_files) == [PLUGIN, "app.js", "src/new.py"]

    handoff = hand_off(plan, outcome, approved, client_factory=FakeGitHub().factory)

    assert handoff is not None and handoff.pushed
    committed = git(repo, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert sorted(committed) == [".contexer/contracts/todo-basics.json", PLUGIN, "app.js", "src/new.py"]
    assert ".playwright-mcp" not in git(repo, "ls-tree", "-r", "--name-only", "origin/contexer/todo-basics")
    assert (repo / ".playwright-mcp" / "page-1.yml").is_file()  # left where it is: it is not Contexer's to delete
    assert ".playwright-mcp/" in handoff.note and "not committed" in handoff.note.lower()
    assert handoff.note.count("\n") == 0


def test_only_folders_that_hold_files_git_would_take_are_named(tmp_path: Path) -> None:
    from contexer.github.handoff import left_by_tools

    git(tmp_path, "init", "--quiet", "-b", "main")
    _write(tmp_path, ".gitignore", "playwright-report/\n")
    _write(tmp_path, "playwright-report/index.html", "<p>ignored by the person: nothing to say</p>\n")
    _write(tmp_path, "src/app.py", "print('hi')\n")
    assert left_by_tools(tmp_path) == []

    _write(tmp_path, "web/.playwright-mcp/page-1.yml", DUMP)
    _write(tmp_path, "test-results/a/trace.txt", "x\n")
    _write(tmp_path, "test-results/b/trace.txt", "x\n")
    assert left_by_tools(tmp_path) == ["test-results/", "web/.playwright-mcp/"]


def test_the_first_instruction_does_not_point_at_the_secrets(tmp_path: Path) -> None:
    project = copy_todo(tmp_path)
    _write(project, ".env", "CONTEXER_TEST_PASSWORD=made-up\n")
    _write(project, ".dev.vars", "API_TOKEN=made-up\n")
    _write(project, ".env.local", "API_TOKEN=made-up\n")
    _write(project, ".env.example", "API_TOKEN=\n")
    _write(project, ".playwright-mcp/page-1.yml", DUMP)

    context = RepositoryInspector().inspect(project)
    prompt = implement_prompt(contract(project), context, [])

    files = next(line for line in prompt.splitlines() if line.startswith("Files: ")).removeprefix("Files: ").split(", ")
    assert ".env.example" in files and "app.js" in files  # an example holds no value, and says which names the app reads
    assert not {".env", ".dev.vars", ".env.local"} & set(files)
    assert not any(name.startswith(".playwright-mcp/") for name in context.key_files)
    rule = next(line for line in prompt.splitlines() if "secrets" in line)
    assert ".env" in rule and ".dev.vars" in rule and "Do not read or print" in rule
    assert "test account" in prompt and "Contexer signs in" in prompt
