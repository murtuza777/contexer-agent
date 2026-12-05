"""Run a project's dev server for the duration of a verification.

Readiness follows Playwright's ``webServer`` rule: a 2xx, 3xx or 400-403
response means the server is up. Both ``127.0.0.1`` and ``localhost`` are
probed on the port the server was given. A server that moved to another port
is found through the address its log names, but only when that address can be
the app's (``_wait_until_ready``). If the process exits first, the error
carries the last log lines, because build errors are the most common reason a
dev server never becomes ready.

What the app prints is masked as each line is recorded (``_record``), before
it is kept in memory or written to ``server.log``. Every reader of the log
(the result, the report, a repair prompt, an agent, the error of a server
that did not start) is given the masked text, and none has to remember to.
"""

from __future__ import annotations

import collections
import re
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import IO

import httpx

from contexer.appserver.detect import StartPlan
from contexer.appserver.listener import listener_in_tree
from contexer.crew.transcript import Masker
from contexer.procutil import ProcessTree, child_env, run_tree, spawn_tree

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANNOUNCED_URL = re.compile(r"https?://(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0):(\d{2,5})")
# What the words in front of an address say when the address is not the app's: it is where something points
# (`/api -> http://...`, an arrow with text before it; Vite's own `➜  Local:` is another character), or it is
# the address of a tool started beside the app. Cheap and not complete: a line this does not know is still
# held back by the three other conditions in `_wait_until_ready`.
_NOT_THE_APP = re.compile(
    r"\S\s*(?:->|=>|→)"
    r"|\b(?:prox(?:y|ying|ied)|upstream|target|forward(?:ing|ed|s)?|studio|emulators?|inspector|devtools)\b",
    re.IGNORECASE,
)
# Words a server uses for itself that usually mean "the API beside the app". An app that is only an API, or that
# calls itself a backend, says the same, so such an address is set aside and not dropped: it is the last resort
# of a server that opened no other port (`DevServer._moved`).
_AN_API = re.compile(r"\b(?:api|backend|graphql)\b", re.IGNORECASE)
# How long the port the dev server was given is tried alone, before an address its log names may stand in
# for it. Dev servers listen within a few seconds, and one that builds first (Angular, a large webpack app)
# within half a minute; until then an address in the log is more likely another program's than the app's.
# A dev server that really moved to another port costs this wait once per start, so it is not longer.
_OWN_PORT_ALONE = 30.0
# What a port says when it does not answer as ready (`DevServer._answering`).
_CLOSED, _BUILDING, _NO_PAGE = "closed", "building", "no page"
_READY_STATUSES = set(range(200, 400)) | {400, 401, 402, 403}
_LOG_LINES = 400
_INSTALL_TIMEOUT = 900.0


def port_in_use(port: int) -> bool:
    """Whether something accepts connections on ``port`` of this machine right now."""
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            continue
    return False


class DevServerError(Exception):
    def __init__(self, message: str, log_tail: str = "") -> None:
        super().__init__(message)
        self.log_tail = log_tail


class DevServer:
    """Starts, watches and stops one dev-server process tree."""

    def __init__(
        self,
        plan: StartPlan,
        log_path: Path | None = None,
        on_status: Callable[[str], None] | None = None,
        secrets: Sequence[str] = (),
    ) -> None:
        self.plan = plan
        # ``secrets``: values the caller knows must not be kept (the [auth] password). The masker adds
        # the keys in the environment and anything shaped like one.
        self._masker = Masker(secrets)
        self.log_path = log_path
        self.on_status = on_status or (lambda _msg: None)
        self.url: str | None = None
        self._proc: ProcessTree | None = None
        self._lines: collections.deque[str] = collections.deque(maxlen=_LOG_LINES)
        self._lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self._log_file: IO[str] | None = None

    # -- lifecycle -------------------------------------------------------------

    def start(self, install: bool = False) -> str:
        """Install dependencies if missing (or ``install``), start the server, and wait until it answers."""
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log_file = open(self.log_path, "a", encoding="utf-8")  # noqa: SIM115 - closed in stop()
        if self.plan.install_argv and (install or not (self.plan.cwd / "node_modules").is_dir()):
            self._install()
        # Something already answering on the port would be taken for the app, and every check would run against it.
        deadline = time.monotonic() + 5  # a server just stopped may hold the port for a moment
        while port_in_use(self.plan.port):
            if time.monotonic() > deadline:
                raise DevServerError(
                    f"port {self.plan.port} is already in use, so `{self.plan.display}` cannot start there. Stop what is "
                    "running on it (your own dev server?), or pass --url to check an app you already run."
                )
            time.sleep(0.25)
        self.on_status(f"Starting `{self.plan.display}` on port {self.plan.port}")
        self._spawn()
        self.url = self._wait_until_ready()
        return self.url

    def stop(self) -> None:
        if self._proc is not None:
            self._proc.kill()
        if self._reader is not None:
            self._reader.join(timeout=5)
            self._reader = None
        self._proc = None
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None

    def restart(self, install: bool = False) -> str:
        """Stop and start again; ``install`` reinstalls first (dependencies changed)."""
        self.stop()
        return self.start(install=install)

    def ensure_running(self) -> str:
        """Restart the server if it died (an agent edit can crash it)."""
        if self.is_alive() and self.url:
            return self.url
        self.on_status("Dev server is not running; restarting it")
        return self.restart()

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def log_tail(self, lines: int = 80) -> str:
        with self._lock:
            return "\n".join(list(self._lines)[-lines:])

    def __enter__(self) -> DevServer:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # -- internals ---------------------------------------------------------------

    def _install(self) -> None:
        assert self.plan.install_argv is not None
        display = " ".join([Path(self.plan.install_argv[0]).stem, *self.plan.install_argv[1:]])
        self.on_status(f"Installing dependencies (`{display}`)")
        self._record(f"$ {display}")
        try:
            # npm is a launcher that starts node: the limit has to end the whole tree (procutil.run_tree).
            proc = run_tree(self.plan.install_argv, self.plan.cwd, self._env(), timeout=_INSTALL_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            for line in (exc.output or b"").decode("utf-8", errors="replace").splitlines():
                self._record(line)  # where the install stood when it was ended
            raise DevServerError(f"Dependency install failed: {exc}", self.log_tail()) from exc
        except OSError as exc:
            raise DevServerError(f"Dependency install failed: {exc}", self.log_tail()) from exc
        for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
            self._record(line)
        if proc.returncode != 0:
            raise DevServerError(f"`{display}` exited with code {proc.returncode}", self.log_tail())

    def _spawn(self) -> None:
        self._record(f"$ {self.plan.display}")
        try:
            self._proc = spawn_tree(self.plan.argv, self.plan.cwd, self._env())
        except OSError as exc:
            raise DevServerError(f"Could not run `{self.plan.display}`: {exc}") from exc
        self._reader = threading.Thread(target=self._pump, args=(self._proc.proc,), name="contexer-devserver-log", daemon=True)
        self._reader.start()

    def _pump(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdout is not None
        for raw in iter(proc.stdout.readline, b""):
            self._record(_ANSI.sub("", raw.decode("utf-8", errors="replace")).rstrip())

    def _record(self, line: str) -> None:
        line = self._masker.text(line)  # an app may print a key or a password when it starts
        with self._lock:
            self._lines.append(line)
            if self._log_file is not None:
                self._log_file.write(line + "\n")
                self._log_file.flush()

    def _wait_until_ready(self) -> str:
        """The address the app answers at: the port it was given, or one its log names when it moved.

        An address in the log is not proof that it is the app's. A dev server prints where its proxy
        points, and where the API or the database tool it starts beside the app listens; such an address
        answered first and was taken for the app, and the checks ran against another program. So an
        address the log names is tried only when all of this holds: the port the server was given has been
        tried alone for a while (``_OWN_PORT_ALONE``); the app is not building on that port; its line does
        not give it to something else (``_announced_ports``); and where the system can say, a process of
        the started tree is the one that listens there (``appserver/listener.py``). The run is told when
        it is used.

        What the given port says decides "building". It took the connection and has not answered, or it
        answers 5xx: the app is there and not ready, and it is waited for however long it takes. It
        answers the ready path with a 4xx outside the ready set (404, 405): whatever listens there has
        answered, and it has no page. That is the API of a command that starts an API and a front end
        together, where the API takes ``PORT`` and the front end says in the log where it is. It can
        also be an app whose files are not in place yet, which is why it still gets the wait and is still
        asked first on every round. An app on the given port whose only page is somewhere else has to say
        so with ``[app] ready_path``: without that its 404 cannot be told from an API's.
        """
        started = time.monotonic()
        deadline = started + self.plan.ready_timeout
        alone_until = started + min(_OWN_PORT_ALONE, self.plan.ready_timeout / 2)
        path = self.plan.ready_path if self.plan.ready_path.startswith("/") else f"/{self.plan.ready_path}"
        with httpx.Client(timeout=10.0, follow_redirects=False) as client:
            while time.monotonic() < deadline:
                proc = self._proc
                code = proc.poll() if proc is not None else "?"
                if code is not None:
                    if self._reader is not None:
                        self._reader.join(timeout=2)  # let the last log lines land
                    raise DevServerError(
                        f"`{self.plan.display}` exited with code {code} before it was ready", self.log_tail()
                    )
                base, port_says = self._answering(client, self.plan.port, path)
                if base is not None:
                    return self._settled(client, base, path)
                # Another program can take the port in the moment after it was seen free: then it is not the app's.
                if time.monotonic() >= alone_until and (port_says != _BUILDING or self._ours(self.plan.port) is False):
                    moved = self._moved(client, path, last_resort=port_says == _CLOSED)
                    if moved is not None:
                        return moved
                time.sleep(0.5)
        raise DevServerError(
            f"`{self.plan.display}` did not answer on port {self.plan.port} within {self.plan.ready_timeout:.0f}s",
            self.log_tail(),
        )

    def _answering(self, client: httpx.Client, port: int, path: str) -> tuple[str | None, str]:
        """The address on ``port`` that answers as ready, if one does, and else what the port says.

        ``_CLOSED``: nothing takes a connection. ``_BUILDING``: it took one and has not answered, or it
        answers 5xx. ``_NO_PAGE``: it answers, and not with a page (a 4xx outside the ready set). When the
        names of this machine differ, building wins: that is the answer that waits.
        """
        says = _CLOSED
        for base in self._bases(port):
            try:
                response = client.get(base.rstrip("/") + path)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue
            except httpx.HTTPError:
                says = _BUILDING  # it took the connection and has no answer yet
                continue
            if response.status_code in _READY_STATUSES:
                return base, _BUILDING
            if response.status_code >= 500:
                says = _BUILDING
            elif says == _CLOSED:
                says = _NO_PAGE
        return None, says

    def _moved(self, client: httpx.Client, path: str, last_resort: bool = False) -> str | None:
        """The address of an app that is not on the port its command was given, when the log names one that answers.

        ``last_resort``: nothing listens on the given port. If the log then names no address that may be the
        app's, the ones a server gave itself as an API or a backend are tried: a server that ignores ``PORT``
        and says only "Backend running on ..." is the app, and was not found at all. Such an address is
        used when a process of the started tree listens there, or when the system cannot say who does, and
        the run is told which of the two it was.
        """
        ports, set_aside = self._announced()
        not_here = f"`{self.plan.display}` does not serve the app on port {self.plan.port}, the port it was given. "
        for port in ports:
            if self._ours(port) is False:
                continue  # another program listens there
            base, _ = self._answering(client, port, path)
            if base is not None:
                url = self._settled(client, base, path)
                self.on_status(not_here + f"Its log names {url} and the app answers there, so the run uses that address")
                return url
        for port in set_aside if last_resort and not ports else []:
            ours = self._ours(port)
            if ours is False:
                continue
            base, _ = self._answering(client, port, path)
            if base is not None:
                url = self._settled(client, base, path)
                whose = (
                    "a process it started listens there"
                    if ours
                    else "this system cannot say which program listens there (pass --url if it is not the app)"
                )
                self.on_status(
                    not_here + f"The only address its log names is {url}, on a line that calls it an API or a backend: "
                    f"it answers and {whose}, so the run uses that address"
                )
                return url
        return None

    def _announced_ports(self) -> list[int]:
        """The ports of this machine the log names, other than the given one, that may be the app's."""
        return self._announced()[0]

    def _announced(self) -> tuple[list[int], list[int]]:
        """The ports the log names that may be the app's, and the ones set aside as a last resort.

        Read from the words between the address before it on the line (or the start of the line) and the
        address itself. Left out of both: an address those words give to something else (``_NOT_THE_APP``).
        Set aside: one a server gives itself under a name an app rarely has (``_AN_API``), unless
        another line names it plainly.
        """
        ports: list[int] = []
        set_aside: list[int] = []
        for line in self.log_tail(200).splitlines():
            label_from = 0
            for match in _ANNOUNCED_URL.finditer(line):
                label, label_from = line[label_from : match.start()], match.end()
                port = int(match.group(1))
                if port == self.plan.port or _NOT_THE_APP.search(label):
                    continue
                into = set_aside if _AN_API.search(label) else ports
                if port not in into:
                    into.append(port)
        return ports, [port for port in set_aside if port not in ports]

    def _ours(self, port: int) -> bool | None:
        """Whether a process this server started listens on ``port``; ``None`` when that cannot be told."""
        return listener_in_tree(port, self._proc) if self._proc is not None else None

    def _settled(self, client: httpx.Client, base: str, path: str) -> str:
        """The address a run uses: the project's own name for the app whenever the app answers there.

        The first request can time out while the app compiles and the other name answer next. Taking
        whichever answered first gave one project two addresses on two runs, and an app that lets
        people sign in from one address only then signed in on one run and not on the next.
        """
        port = httpx.URL(base).port
        wanted = f"http://{self.plan.host}:{port}/"
        if base != wanted:
            try:
                if client.get(wanted.rstrip("/") + path).status_code in _READY_STATUSES:
                    return wanted
            except httpx.HTTPError:
                pass
        return base

    def _bases(self, port: int) -> list[str]:
        """``port`` under each name of this machine, the project's own name for the app first."""
        names = [self.plan.host, *(name for name in ("127.0.0.1", "localhost") if name != self.plan.host)]
        return [f"http://{name}:{port}/" for name in names]

    def _env(self) -> dict[str, str]:
        # Dev tooling behaves differently when it thinks an agent is driving it (Next.js stops to show
        # an upgrade notice); the app is started the way the person's own terminal would start it.
        # No repository token either: this runs code the coding agent may have just written.
        env = child_env(self.plan.env)
        env.setdefault("FORCE_COLOR", "0")
        env.setdefault("CI", "1")  # no interactive prompts from dev tooling
        return env
