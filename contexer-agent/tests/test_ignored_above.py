"""A project in a folder of a larger repository: what that repository ignores stays out (SEC-12).

The snapshot repository's work tree is the project folder, so it reads only the ignore files inside it. A
``.gitignore`` above the project, and the repository's own ``.git/info/exclude``, were never seen. Seen with
``build/``, ``*.tsbuildinfo`` and ``secrets.json`` ignored at the top: all three were in the run's changed
files, the secret's text was in the diff that goes to a model, and the hand-over stopped at `git add` with
the checkout left on the new branch. Real git in temporary repositories.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from contexer.checkpoint.shadow import ShadowRepo
from contexer.contract.models import Contract
from contexer.controller.models import RunOutcome
from contexer.github.handoff import HandoffError, hand_off, make_patch, plan_handoff

SECRET = '{"token": "a local secret the repository ignores"}\n'


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


@pytest.fixture
def web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The project ``apps/web`` of a repository that ignores, at its top, a build folder, a build file and a secrets file."""
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_ACTIONS", "GITHUB_REPOSITORY"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "repo"
    project = root / "apps" / "web"
    _write(root / ".gitignore", "build/\n*.tsbuildinfo\nsecrets.json\n*.gen.js\n")
    _write(project / "src" / "app.js", "one\n")
    _write(project / "secrets.json", SECRET)
    git(root, "init", "--quiet", "-b", "main")
    for setting in (("user.name", "Dev"), ("user.email", "dev@example.com"), ("core.autocrlf", "false")):
        git(root, "config", *setting)
    _write(root / ".git" / "info" / "exclude", "local-notes.txt\n")
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "-m", "the app")
    return project


def _a_coding_turn(project: Path) -> None:
    """One real edit, a build the agent ran, and local files the app or the agent touched."""
    _write(project / "src" / "app.js", "two\n")
    _write(project / "build" / "bundle.js", "built\n")
    _write(project / "tsconfig.tsbuildinfo", "{}\n")
    _write(project / "local-notes.txt", "mine\n")
    _write(project / "secrets.json", SECRET.replace("}", ', "more": 1}'))


# -- the snapshot store -----------------------------------------------------------------------------------


def test_what_the_repository_above_ignores_is_in_no_snapshot_and_no_diff(web: Path) -> None:
    shadow = ShadowRepo(web)
    before = shadow.snapshot("run/0")
    _a_coding_turn(web)
    after = shadow.snapshot("run/1")

    assert shadow.changed_paths(before, after) == ["src/app.js"]
    assert "a local secret" not in shadow.diff(before, after)
    assert shadow.read_file(before, "secrets.json") is None and shadow.read_file(after, "secrets.json") is None
    # The repository itself is as it was: nothing staged, and only Contexer's own folder is new to it.
    assert git(web.parents[1], "status", "--short").splitlines() == ["M apps/web/src/app.js", "?? apps/web/.contexer/"]


def test_a_revert_leaves_what_the_repository_above_ignores_as_it_is(web: Path) -> None:
    shadow = ShadowRepo(web)
    before = shadow.snapshot("run/0")
    _a_coding_turn(web)
    shadow.snapshot("run/1")

    shadow.restore(before)

    assert (web / "src" / "app.js").read_text(encoding="utf-8") == "one\n"
    assert '"more": 1' in (web / "secrets.json").read_text(encoding="utf-8")  # not written over
    assert (web / "build" / "bundle.js").is_file() and (web / "tsconfig.tsbuildinfo").is_file()  # not deleted
    assert (web / "local-notes.txt").is_file()


def test_a_folder_that_only_holds_ignored_files_still_takes_the_runs_work(web: Path) -> None:
    """Git names such a folder as ignored too. No rule names it, so a file the agent adds there is the run's."""
    _write(web / "gen" / "only.gen.js", "generated\n")
    shadow = ShadowRepo(web)
    before = shadow.snapshot("run/0")
    _write(web / "gen" / "real.js", "written by the agent\n")
    _write(web / "gen" / "more.gen.js", "generated\n")
    after = shadow.snapshot("run/1")

    assert shadow.changed_paths(before, after) == ["gen/real.js"]


def test_a_project_at_the_top_of_its_repository_leaves_out_what_info_exclude_names(tmp_path: Path) -> None:
    _write(tmp_path / ".gitignore", "data/\n")
    _write(tmp_path / "app.js", "one\n")
    _write(tmp_path / "data" / "users.json", "[1]\n")
    git(tmp_path, "init", "--quiet")
    _write(tmp_path / ".git" / "info" / "exclude", "scratch.txt\n")
    _write(tmp_path / "scratch.txt", "mine\n")
    shadow = ShadowRepo(tmp_path)
    before = shadow.snapshot("run/0")
    _write(tmp_path / "app.js", "two\n")
    _write(tmp_path / "scratch.txt", "mine, edited\n")
    _write(tmp_path / "data" / "users.json", "[1, 2]\n")
    _write(tmp_path / "new.js", "new\n")
    after = shadow.snapshot("run/1")

    assert shadow.changed_paths(before, after) == ["app.js", "new.js"]
    shadow.restore(before)
    assert (tmp_path / "scratch.txt").read_text(encoding="utf-8") == "mine, edited\n"
    assert not (tmp_path / "new.js").exists()


def test_a_project_folder_that_the_repository_ignores_whole_is_snapshotted_as_before(tmp_path: Path) -> None:
    """A demo app in a scratch folder the repository ignores: its rules say nothing about the files inside."""
    root = tmp_path / "repo"
    project = root / "playground" / "demo"
    _write(root / ".gitignore", "playground/\n")
    _write(root / "README.md", "the repository\n")
    _write(project / "app.js", "one\n")
    git(root, "init", "--quiet")
    shadow = ShadowRepo(project)
    before = shadow.snapshot("run/0")
    _write(project / "app.js", "two\n")
    _write(project / "new.js", "new\n")

    assert shadow.changed_paths(before, shadow.snapshot("run/1")) == ["app.js", "new.js"]


def test_a_snapshot_repository_from_before_forgets_what_the_repository_above_ignores(web: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A project that ran before this was fixed has the secrets file in its snapshot repository already."""
    with monkeypatch.context() as earlier:
        earlier.setattr(ShadowRepo, "_ignored_by_repository", lambda self: None)  # as it was: the repository is not asked
        old = ShadowRepo(web).snapshot("old/0")
    shadow = ShadowRepo(web)
    assert shadow.read_file(old, "secrets.json") == SECRET  # the leak, as it was

    before = shadow.snapshot("run/0")
    _a_coding_turn(web)
    after = shadow.snapshot("run/1")

    assert shadow.changed_paths(before, after) == ["src/app.js"]
    assert "a local secret" not in shadow.diff(before, after)
    assert '"more": 1' in (web / "secrets.json").read_text(encoding="utf-8")  # forgotten, not deleted


def test_asking_the_repository_starts_no_program_planted_in_its_settings(web: Path) -> None:
    """The coding agent has a shell, and the repository's ``.git/config`` is a file it can write."""
    root = web.parents[1]
    marker = root.parent / "ran.txt"
    plant = f'"{Path(sys.executable).as_posix()}" -c "open(r\'{marker.as_posix()}\', \'w\').write(\'x\')"'
    with (root / ".git" / "config").open("a", encoding="utf-8", newline="\n") as config:
        config.write("[core]\n\tfsmonitor = " + plant.replace('"', '\\"') + "\n")

    shadow = ShadowRepo(web)
    before = shadow.snapshot("run/0")
    _a_coding_turn(web)

    assert shadow.changed_paths(before, shadow.snapshot("run/1")) == ["src/app.js"]
    assert not marker.exists()


# -- the hand-over ----------------------------------------------------------------------------------------


def _outcome(*changed: str) -> RunOutcome:
    return RunOutcome(run_id="r1", contract_id="c1", agent="scripted", terminal="failed_checks", reason="1 refuted", changed_files=list(changed))


CONTRACT = Contract(id="c1", goal="The page counts what is left")


def test_a_hand_over_commits_the_rest_and_names_what_the_repository_ignores(web: Path) -> None:
    """A run that began before the fix, or an agent that ignored a file it made, still names such files."""
    root = web.parents[1]
    plan = plan_handoff(web)
    _a_coding_turn(web)

    handoff = hand_off(plan, _outcome("build/bundle.js", "secrets.json", "src/app.js", "tsconfig.tsbuildinfo"), CONTRACT)

    assert handoff is not None and handoff.branch == "contexer/c1"
    assert git(root, "show", "--name-only", "--format=", "HEAD").splitlines() == ["apps/web/src/app.js"]
    assert git(root, "diff", "--cached", "--name-only") == ""  # nothing half staged
    assert "Not committed" in handoff.note and "ignores" in handoff.note
    for left_out in ("build/bundle.js", "secrets.json", "tsconfig.tsbuildinfo"):
        assert left_out in handoff.note
    assert "apps/web/secrets.json" not in handoff.note  # named as the person knows them: from the project's folder


def test_a_hand_over_that_fails_before_the_commit_goes_back_to_the_base_branch(web: Path) -> None:
    root = web.parents[1]
    plan = plan_handoff(web)
    _a_coding_turn(web)

    # `git add` stops at a path that is not there: the run changed a file, and it was deleted since.
    with pytest.raises(HandoffError) as failed:
        hand_off(plan, _outcome("src/app.js", "ghost.txt"), CONTRACT)

    assert "git add failed" in str(failed.value) and "back on main" in str(failed.value)
    assert git(root, "branch", "--show-current") == "main"
    assert git(root, "branch", "--list", "contexer/*") == ""  # the branch it made is gone: it held nothing
    assert git(root, "diff", "--cached", "--name-only") == ""  # and nothing is left staged
    assert (web / "src" / "app.js").read_text(encoding="utf-8") == "two\n"  # the work is where it was
    assert git(root, "rev-list", "--count", "HEAD") == "1"


def test_when_all_that_changed_is_ignored_nothing_is_committed_and_the_branch_stays(web: Path) -> None:
    root = web.parents[1]
    plan = plan_handoff(web)
    _a_coding_turn(web)

    with pytest.raises(HandoffError, match="ignores") as failed:
        hand_off(plan, _outcome("build/bundle.js", "secrets.json"), CONTRACT)

    assert "secrets.json" in str(failed.value)
    assert git(root, "branch", "--show-current") == "main" and git(root, "branch", "--list", "contexer/*") == ""
    assert git(root, "status", "--short") == "M apps/web/src/app.js"  # an empty list of paths would have staged this


def test_a_patch_leaves_out_what_the_repository_ignores(web: Path) -> None:
    plan = plan_handoff(web)
    _a_coding_turn(web)

    patch = make_patch(plan, _outcome("secrets.json", "src/app.js"), CONTRACT)

    assert patch is not None and b"apps/web/src/app.js" in patch
    assert b"secrets.json" not in patch and b"a local secret" not in patch
    assert make_patch(plan, _outcome("secrets.json"), CONTRACT) is None  # nothing left to publish
