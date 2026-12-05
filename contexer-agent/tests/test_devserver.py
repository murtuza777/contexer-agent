"""Start plans and the dev-server lifecycle, against a real Node process tree."""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from contexer.appserver import AppStartError, open_app
from contexer.appserver.detect import StartPlan, detect_framework, package_manager, plan_start
from contexer.appserver.devserver import DevServer, DevServerError
from contexer.config.project import AppSettings
from contexer.verification.checks import MASK

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None or shutil.which("npm") is None, reason="node and npm are required")

# A dev server that, like real ones, spawns a long-lived child process and
# writes the child's pid where the test can find it.
SERVER_JS = r"""
const http = require("http");
const { spawn } = require("child_process");
const fs = require("fs");
const child = spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { stdio: "ignore" });
fs.writeFileSync("child.pid", String(child.pid));
const port = Number(process.env.PORT);
http.createServer((req, res) => {
  res.writeHead(200, { "content-type": "text/html" });
  res.end("<!doctype html><title>Node fixture</title><h1>Hello from node</h1>");
}).listen(port, "127.0.0.1", () => console.log(`listening on http://127.0.0.1:${port}`));
"""


def _node_project(root: Path, script: str = "node server.js") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(json.dumps({"name": "fixture", "scripts": {"dev": script}}), encoding="utf-8")
    (root / "server.js").write_text(SERVER_JS, encoding="utf-8")
    (root / "node_modules").mkdir()  # nothing to install
    return root


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        import os

        os.kill(pid, 0)
    except OSError:
        return False
    return True


# -- planning -------------------------------------------------------------------


def test_plan_pins_port_flags_per_framework(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"dev": "vite"}, "devDependencies": {"vite": "^6"}}), encoding="utf-8"
    )
    plan = plan_start(tmp_path, AppSettings(port=5199))
    assert plan.framework == "vite"
    assert plan.argv[-5:] == ["--port", "5199", "--strictPort", "--host", "127.0.0.1"]
    assert plan.argv[1:4] == ["run", "dev", "--"]  # npm needs the separator
    assert plan.install_argv is not None  # no node_modules yet
    assert plan.url == "http://127.0.0.1:5199/"


def test_plan_respects_a_port_already_in_the_script(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"dev": "next dev -p 4000"}}), encoding="utf-8")
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    plan = plan_start(tmp_path)
    assert plan.port == 4000
    assert plan.argv[1:] == ["run", "dev"]  # no duplicate port flags
    assert package_manager(tmp_path, None) == "pnpm"


def test_configured_start_command_substitutes_port(tmp_path: Path) -> None:
    plan = plan_start(tmp_path, AppSettings(start="python -m http.server {port}", port=8123))
    assert "8123" in plan.display
    assert plan.env["PORT"] == "8123"


def test_framework_detection_prefers_the_command() -> None:
    assert detect_framework("next dev --turbopack", {}) == "next"
    assert detect_framework("vite dev", {"dependencies": {"next": "1"}}) == "vite"
    assert detect_framework("node server.js", {"devDependencies": {"@vitejs/plugin-react": "1"}}) == "vite"
    assert detect_framework("node server.js", {}) == "unknown"


def test_no_way_to_start_is_a_clear_error(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    with pytest.raises(AppStartError, match="contexer.toml"):
        with open_app(tmp_path):
            pass


# -- lifecycle --------------------------------------------------------------------


@needs_node
def test_dev_server_starts_serves_and_kills_the_whole_tree(tmp_path: Path) -> None:
    project = _node_project(tmp_path / "app")
    log = tmp_path / "server.log"
    with open_app(project, log_path=log) as app:
        assert app.kind == "dev"
        assert "Hello from node" in httpx.get(app.url).text
        child_pid = int((project / "child.pid").read_text())
        assert _pid_alive(child_pid)
        assert "listening on" in app.log_tail()

    deadline = time.monotonic() + 10
    while _pid_alive(child_pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _pid_alive(child_pid), "grandchild process survived stop()"
    assert "listening on" in log.read_text(encoding="utf-8")


@needs_node
def test_server_that_crashes_reports_its_log(tmp_path: Path) -> None:
    project = _node_project(tmp_path / "app", script="node -e \"console.error('boom: missing module'); process.exit(3)\"")
    plan = plan_start(project, AppSettings(ready_timeout=20))
    with pytest.raises(DevServerError) as info:
        DevServer(plan).start()
    assert "exited with code 3" in str(info.value)
    assert "boom: missing module" in info.value.log_tail


def test_a_lockfile_is_installed_exactly_and_never_rewritten(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"dev": "vite"}}), encoding="utf-8")
    assert plan_start(tmp_path).install_argv[1:] == ["install"]  # type: ignore[index]
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    assert plan_start(tmp_path).install_argv[1:] == ["ci"]  # type: ignore[index]
    (tmp_path / "package-lock.json").unlink()
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    assert plan_start(tmp_path).install_argv[1:] == ["install", "--frozen-lockfile"]  # type: ignore[index]
    assert plan_start(tmp_path, AppSettings(install=False)).install_argv is None


@needs_node
def test_restart_reinstalls_when_dependencies_changed(tmp_path: Path) -> None:
    project = _node_project(tmp_path / "app")  # node_modules already present
    plan = plan_start(project)
    marker = project / "installs.txt"
    plan.install_argv = [str(NODE), "-e", "require('fs').appendFileSync('installs.txt', 'x')"]
    server = DevServer(plan)
    try:
        server.start()
        assert not marker.exists()  # dependencies were already installed
        server.restart(install=True)
        assert marker.read_text() == "x"
        assert server.is_alive()
    finally:
        server.stop()


def test_the_limit_on_the_install_ends_the_install_and_what_it_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``npm`` is a launcher that starts ``node``. The limit used to end the launcher alone: on Windows the
    read then waited for the real install with no limit, and elsewhere the install went on behind the run."""
    from contexer.appserver import devserver

    # The launcher and the program it starts, as two Python processes.
    (tmp_path / "install.py").write_text("import subprocess, sys\nsubprocess.run([sys.executable, 'slow.py'])\n", encoding="utf-8")
    (tmp_path / "slow.py").write_text(
        "import os, time\nprint('fetching packages', flush=True)\nopen('slow.pid', 'w').write(str(os.getpid()))\n"
        "time.sleep(30)\nopen('finished.txt', 'w').write('1')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(devserver, "_INSTALL_TIMEOUT", 3.0)
    plan = StartPlan(
        argv=[sys.executable, "-c", "pass"], display="x", port=5199, cwd=tmp_path, install_argv=[sys.executable, "install.py"]
    )
    server = DevServer(plan)

    started = time.monotonic()
    try:
        with pytest.raises(DevServerError) as info:
            server.start()  # no node_modules: the install runs first
    finally:
        server.stop()
    took = time.monotonic() - started

    assert "Dependency install failed" in str(info.value) and "timed out after 3" in str(info.value)
    assert took < 20, f"the limit was 3s and the answer came after {took:.1f}s"
    assert "fetching packages" in info.value.log_tail  # what the install printed before it was ended
    pid = int((tmp_path / "slow.pid").read_text())
    deadline = time.monotonic() + 10
    while _pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _pid_alive(pid), "the install outlived its limit"
    assert not (tmp_path / "finished.txt").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="process groups and SIGTERM are POSIX; Windows ends the job object")
def test_the_limit_ends_a_process_that_ignores_the_first_signal(tmp_path: Path) -> None:
    """At the limit the group gets SIGTERM. The shell ends at once, so the wait for it was over and SIGKILL was
    never sent: a process the shell started that handles SIGTERM went on, holding the output open."""
    from contexer.procutil import run_tree

    (tmp_path / "stubborn.py").write_text(
        "import os, signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "open('stubborn.pid', 'w').write(str(os.getpid()))\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_tree(["/bin/sh", "-c", f'"{sys.executable}" stubborn.py & wait'], tmp_path, timeout=4)
    took = time.monotonic() - started

    assert took < 20, f"the limit was 4s and the answer came after {took:.1f}s"
    pid = int((tmp_path / "stubborn.pid").read_text())
    deadline = time.monotonic() + 5
    while _pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _pid_alive(pid), "a process that ignores SIGTERM outlived the limit"


def test_a_configured_start_command_with_a_quoted_path_starts(tmp_path: Path) -> None:
    # cmd.exe used to get the quotes escaped as \" and answered "is not recognized".
    (tmp_path / "index.html").write_text("<h1>served</h1>", encoding="utf-8")
    start = f'"{sys.executable}" -m http.server {{port}} --bind 127.0.0.1'
    server = DevServer(plan_start(tmp_path, AppSettings(start=start, ready_timeout=30)))
    try:
        url = server.start()
        assert "served" in httpx.get(url).text
    finally:
        server.stop()


@needs_node
def test_ensure_running_restarts_a_dead_server(tmp_path: Path) -> None:
    project = _node_project(tmp_path / "app")
    plan = plan_start(project)
    server = DevServer(plan)
    try:
        url = server.start()
        server.stop()
        assert not server.is_alive()
        assert server.ensure_running() == url
        assert httpx.get(url).status_code == 200
    finally:
        server.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="Job Objects are Windows-only")
def test_a_launcher_that_starts_its_child_at_once_cannot_escape_the_kill(tmp_path: Path) -> None:
    # The shape of npm's opencode.cmd: cmd.exe starts the real program in its first instant.
    # Before processes were created suspended, that child landed outside the job and outlived stop().
    import ctypes
    from ctypes import wintypes

    from contexer.procutil import spawn_tree

    child = tmp_path / "child.py"
    child.write_text("import os, time\nopen('child.pid', 'w').write(str(os.getpid()))\ntime.sleep(60)\n", encoding="utf-8")
    launcher = tmp_path / "launch.cmd"
    launcher.write_text(f'@"{sys.executable}" "{child}"\r\n', encoding="utf-8")
    tree = spawn_tree([str(launcher)], tmp_path)
    try:
        deadline = time.monotonic() + 20
        while not (tmp_path / "child.pid").exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        pid = int((tmp_path / "child.pid").read_text())
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        member = wintypes.BOOL()
        kernel32.IsProcessInJob(handle, tree._job._handle, ctypes.byref(member))  # type: ignore[union-attr]
        kernel32.CloseHandle(handle)
        assert member.value, "the launched program escaped the kill-on-close job"
    finally:
        tree.kill()
    deadline = time.monotonic() + 10
    while _pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _pid_alive(pid)


def test_the_app_is_not_told_it_runs_inside_an_agent_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Started from a coding agent's terminal, Contexer inherits that session's markers.

    Dev tooling reacts to them: Next.js stopped `next dev` to show an agent an upgrade notice, so the app
    "did not start". The app under test gets the environment a person's terminal would give it.
    """
    for name in ("AI_AGENT", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_AGENT_SDK_VERSION", "CLAUDE_PID"):
        monkeypatch.setenv(name, "1")
    monkeypatch.setenv("MY_APP_SETTING", "kept")
    plan = StartPlan(argv=["node", "server.js"], display="node server.js", port=3000, cwd=tmp_path, env={"PORT": "3000"})

    env = DevServer(plan)._env()

    assert not [name for name in env if name == "AI_AGENT" or name.startswith("CLAUDE")]
    assert env["MY_APP_SETTING"] == "kept" and env["PORT"] == "3000" and env["CI"]  # CI may already be set
    assert "PATH" in env or "Path" in env


# -- what the app prints ----------------------------------------------------------

API_KEY = "sk-or-v1-" + "t3stK3y0" * 5
PASSWORD = "made-up-Passw0rd-417"
PASSWORD_VARIABLE = "CONTEXER_TEST_PASSWORD"

# An app that prints a key and its seeded account's password when it starts, as real ones do.
NOISY_SERVER = f"""
import http.server, os, sys
print("booting with provider key {API_KEY}", flush=True)
print("seeded the admin account, password " + os.environ["{PASSWORD_VARIABLE}"], flush=True)
if "--crash" in sys.argv:
    sys.exit(3)
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), http.server.SimpleHTTPRequestHandler).serve_forever()
"""


def _noisy_app(root: Path, monkeypatch: pytest.MonkeyPatch, crash: bool = False) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text("<!doctype html><title>Noisy</title><h1>Noisy</h1>", encoding="utf-8")
    (root / "server.py").write_text(NOISY_SERVER, encoding="utf-8")
    start = f'"{sys.executable}" server.py {{port}}' + (" --crash" if crash else "")
    (root / "contexer.toml").write_text(
        f"[app]\nstart = '{start}'\nready_timeout = 30\n\n"
        '[auth]\nurl = "/"\n'
        "steps = [\n"
        '  { action = "fill", target = { label = "Email" }, value = "ada@example.com" },\n'
        f'  {{ action = "fill", target = {{ label = "Password" }}, value = "${{{PASSWORD_VARIABLE}}}" }},\n'
        "]\n"
        'expect = [{ kind = "visible", target = { role = "heading", name = "Noisy" } }]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(PASSWORD_VARIABLE, PASSWORD)
    return root


def test_what_the_app_prints_is_masked_in_the_log_tail_and_in_the_log_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _noisy_app(tmp_path / "app", monkeypatch)
    log = tmp_path / "server.log"
    with open_app(project, log_path=log) as app:
        deadline = time.monotonic() + 10
        while "seeded the admin account" not in app.log_tail() and time.monotonic() < deadline:
            time.sleep(0.1)
        tail = app.log_tail()  # what result.json, the report, the Diagnoser and the repair prompt are given
    assert "booting with provider key" in tail and "seeded the admin account" in tail
    assert API_KEY not in tail and PASSWORD not in tail
    assert "password " + MASK in tail
    on_disk = log.read_text(encoding="utf-8")
    assert "seeded the admin account" in on_disk
    assert API_KEY not in on_disk and PASSWORD not in on_disk


def test_the_log_of_an_app_that_did_not_start_is_masked_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _noisy_app(tmp_path / "app", monkeypatch, crash=True)
    with pytest.raises(AppStartError) as info, open_app(project):
        pass
    assert "seeded the admin account" in info.value.log_tail
    assert API_KEY not in info.value.log_tail and PASSWORD not in info.value.log_tail


class _Running:
    """A process that is still running, as far as the readiness wait can tell."""

    def poll(self) -> None:
        return None


def _answering(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    from contexer.appserver import devserver

    real = httpx.Client
    monkeypatch.setattr(devserver.httpx, "Client", lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs))


def test_the_app_address_does_not_depend_on_which_name_answers_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Found on a real app: the first request timed out while the app compiled, ``localhost`` answered next,
    and the run used ``localhost`` where the run before it used ``127.0.0.1``. The app only let people sign
    in from one of them, so the same project signed in on one run and not on the next."""
    asked: list[str] = []

    def slow_first(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if len(asked) == 1:
            raise httpx.ReadTimeout("still compiling")
        return httpx.Response(200)

    _answering(monkeypatch, slow_first)
    server = DevServer(StartPlan(argv=["x"], display="x", port=5199, cwd=tmp_path))
    server._proc = _Running()  # type: ignore[assignment]

    assert server._wait_until_ready() == "http://127.0.0.1:5199/"
    assert asked[:2] == ["127.0.0.1", "localhost"]


def test_a_project_can_name_the_address_its_app_is_opened_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An app that only accepts sign-in from http://localhost:PORT is opened there when the project says so."""
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"dev": "vite"}, "devDependencies": {"vite": "^6"}}), encoding="utf-8")

    plan = plan_start(tmp_path, AppSettings(port=5199, host="localhost"))

    assert plan.url == "http://localhost:5199/"
    assert plan.argv[-2:] == ["--host", "127.0.0.1"]  # where it listens does not change
    _answering(monkeypatch, lambda request: httpx.Response(200))
    server = DevServer(plan)
    server._proc = _Running()  # type: ignore[assignment]
    assert server._wait_until_ready() == "http://localhost:5199/"

    configured = plan_start(tmp_path, AppSettings(start="node server.js", port=5198, host="localhost"))
    assert configured.url == "http://localhost:5198/"


def test_an_address_that_is_not_this_machine_is_refused(tmp_path: Path) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AppSettings(host="example.com")
