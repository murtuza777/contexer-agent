"""Which address a started dev server is taken to have: its own, and not another program's that its log names.

Proven on 2026-12-04: a stand-in dev server printed ``[proxy] /api -> http://localhost:56238`` and opened its
own port 25 s later. ``DevServer.start()`` answered after 7.7 s with the other program's address, and every
check would have run against that program. An address in the log is still read, because a dev server that
moved to another port (the one it was given was taken a moment later, or the tool ignores ``--port``) has to
be found. Each test starts a real stand-in process.
"""

from __future__ import annotations

import http.server
import socket
import socketserver
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from contexer.appserver import devserver
from contexer.appserver.detect import StartPlan, free_port
from contexer.appserver.devserver import DevServer, DevServerError
from contexer.appserver.listener import listener_in_tree, listening_inodes
from contexer.procutil import spawn_tree

# Where the operating system can be asked which process listens on a port (appserver/listener.py).
CAN_ASK = sys.platform == "win32" or sys.platform.startswith("linux")

# Stands for a dev server. It is given the port Contexer chose and one other port, and does what the flags say.
STAND_IN = r"""
import argparse, http.server, socketserver, sys, threading, time


class Quick(http.server.ThreadingHTTPServer):
    # HTTPServer.server_bind looks the machine's own name up, which took about 30 s on a macOS runner: the
    # port then opened half a minute after the script said it would, and the timings of these tests were gone.
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

parser = argparse.ArgumentParser()
parser.add_argument("port", type=int)
parser.add_argument("other", type=int)
parser.add_argument("--say", default="")           # printed at once; {port} and {other} are filled in, | is a new line
parser.add_argument("--own-after", type=float, default=0.0)  # seconds until its own port opens; negative: never
parser.add_argument("--warm", type=float, default=0.0)       # seconds its own port answers 503 once it is open
parser.add_argument("--sidecar", action="store_true")        # it serves the other port itself, as a second server
parser.add_argument("--move", action="store_true")           # it serves the app on the other port, not on its own
parser.add_argument("--api", action="store_true")            # its own port is an API: it answers 404 there, at once
args = parser.parse_args()


def serve(port, body, warm=0.0, status=200):
    ready_at = time.monotonic() + warm

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            data = body.encode()
            self.send_response(status if time.monotonic() >= ready_at else 503)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            return

    server = Quick(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


if args.api:
    serve(args.port, "Cannot GET /", status=404)
if args.sidecar:
    serve(args.other, "SIDECAR")
if args.move:
    serve(args.other, "THE APP")
for line in args.say.format(port=args.port, other=args.other).split("|"):
    print(line, flush=True)
if args.own_after >= 0 and not args.move and not args.api:
    time.sleep(args.own_after)
    serve(args.port, "THE APP", args.warm)
    print("compiled", flush=True)
time.sleep(3600)
"""


class _SomeoneElse(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"SOMEONE ELSE"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


class _Quick(http.server.ThreadingHTTPServer):
    """Opens its port without looking the machine's own name up (see ``Quick`` in the stand-in)."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


@pytest.fixture
def someone_else() -> Iterator[int]:
    """Another program on this machine that answers every request: the port it listens on."""
    server = _Quick(("127.0.0.1", 0), _SomeoneElse)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def _stand_in(tmp_path: Path, other: int, *flags: str, ready_timeout: float = 60.0) -> tuple[DevServer, list[str]]:
    (tmp_path / "dev.py").write_text(STAND_IN, encoding="utf-8")
    port = free_port()
    said: list[str] = []
    plan = StartPlan(
        argv=[sys.executable, "dev.py", str(port), str(other), *flags],
        display="npm run dev",
        port=port,
        cwd=tmp_path,
        env={"PYTHONIOENCODING": "utf-8"},  # it prints Vite's arrow, which a Windows pipe cannot take otherwise
        ready_timeout=ready_timeout,
    )
    return DevServer(plan, on_status=said.append), said


def test_a_proxy_target_in_the_log_is_not_taken_for_the_app(tmp_path: Path, someone_else: int) -> None:
    server, said = _stand_in(tmp_path, someone_else, "--say", "[proxy] /api -> http://localhost:{other}|compiling...", "--own-after", "14")
    try:
        url = server.start()
        assert httpx.URL(url).port == server.plan.port
        assert httpx.get(url).text == "THE APP"
        assert said == [f"Starting `npm run dev` on port {server.plan.port}"]  # nothing unusual to report
    finally:
        server.stop()


def test_the_given_port_is_tried_alone_before_any_address_the_log_names(tmp_path: Path) -> None:
    """A second server the same command starts says where it is and answers at once; the app compiles for a while."""
    server, _ = _stand_in(tmp_path, free_port(), "--sidecar", "--say", "ready on http://localhost:{other}", "--own-after", "14")
    try:
        url = server.start()
        assert httpx.URL(url).port == server.plan.port
        assert httpx.get(url).text == "THE APP"
    finally:
        server.stop()


def test_a_given_port_that_is_open_and_not_ready_yet_is_waited_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The app listens and answers 503 while it builds. Something listening on the given port is the app (the port
    was free a moment before the start), so no other address stands in for it however long it takes."""
    monkeypatch.setattr(devserver, "_OWN_PORT_ALONE", 0.5)
    server, _ = _stand_in(tmp_path, free_port(), "--sidecar", "--say", "ready on http://localhost:{other}", "--warm", "8")
    try:
        url = server.start()
        assert httpx.URL(url).port == server.plan.port
        assert httpx.get(url).text == "THE APP"
    finally:
        server.stop()


def test_a_dev_server_that_moved_to_another_port_is_found_and_the_run_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devserver, "_OWN_PORT_ALONE", 1.0)
    moved = free_port()
    server, said = _stand_in(tmp_path, moved, "--move", "--say", "Port {port} is in use, trying another one...|  Local:   http://localhost:{other}/")
    try:
        url = server.start()
        assert httpx.URL(url).port == moved
        assert httpx.get(url).text == "THE APP"
        assert len(said) == 2 and str(server.plan.port) in said[1] and url in said[1], said
    finally:
        server.stop()


def test_a_command_whose_api_takes_the_given_port_is_found_at_the_app_it_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``npm run dev`` runs an API and Vite together. The API reads PORT and answers ``GET /`` with 404; Vite
    says where the app is. The 404 counted as "the app is building on its port", the address in the log was
    never tried, and the start ended "did not answer" with the app's own address in the log beside it."""
    monkeypatch.setattr(devserver, "_OWN_PORT_ALONE", 1.0)
    front = free_port()
    server, said = _stand_in(
        tmp_path, front, "--move", "--api", "--say", "[server] listening on port {port}|[client]   ➜  Local:   http://localhost:{other}/"
    )
    try:
        url = server.start()
        assert httpx.URL(url).port == front
        assert httpx.get(url).text == "THE APP"
        assert len(said) == 2 and str(server.plan.port) in said[1] and url in said[1], said
    finally:
        server.stop()


def test_a_given_port_with_no_page_does_not_make_a_proxy_target_the_app(
    tmp_path: Path, someone_else: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 404 lets an address from the log stand in. What its line says, and who listens there, still decide which."""
    monkeypatch.setattr(devserver, "_OWN_PORT_ALONE", 0.5)
    server, said = _stand_in(tmp_path, someone_else, "--api", "--say", "[proxy] /api -> http://localhost:{other}", ready_timeout=8)
    try:
        with pytest.raises(DevServerError, match=f"did not answer on port {server.plan.port}"):
            server.start()
        assert len(said) == 1
    finally:
        server.stop()


def test_a_server_that_ignores_its_port_and_calls_itself_a_backend_is_still_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``flask run`` that ignores PORT and whose only line is "Backend running on ...". The word set the address
    aside, nothing else named one, and the start failed after the whole wait."""
    monkeypatch.setattr(devserver, "_OWN_PORT_ALONE", 1.0)
    moved = free_port()
    server, said = _stand_in(tmp_path, moved, "--move", "--say", "Backend running on http://localhost:{other}")
    try:
        url = server.start()
        assert httpx.URL(url).port == moved
        assert httpx.get(url).text == "THE APP"
        assert len(said) == 2 and url in said[1] and "API or a backend" in said[1], said
        # Where the system cannot say who listens there, the run says that too.
        assert ("cannot say" in said[1]) == (not CAN_ASK), said
    finally:
        server.stop()


def test_a_proxy_target_never_stands_in_even_when_the_same_command_started_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An address a line points at is not a server saying where it is: it is no last resort either."""
    monkeypatch.setattr(devserver, "_OWN_PORT_ALONE", 0.5)
    server, said = _stand_in(
        tmp_path, free_port(), "--sidecar", "--say", "[proxy] /api -> http://localhost:{other}", "--own-after", "-1", ready_timeout=8
    )
    try:
        with pytest.raises(DevServerError, match=f"did not answer on port {server.plan.port}"):
            server.start()
        assert len(said) == 1
    finally:
        server.stop()


@pytest.mark.parametrize(
    ("line", "last_resort"),
    [
        ("API listening at http://localhost:{other}", True),
        ("Backend running on http://localhost:{other}", True),
        ("GraphQL server ready at http://localhost:{other}/", True),
        ("[api] Server listening at http://localhost:{other}", True),
        ("[proxy] /api -> http://localhost:{other}", False),
        ("Prisma Studio is up on http://localhost:{other}", False),
        ("View Emulator UI at http://127.0.0.1:{other}/", False),
    ],
)
def test_an_address_a_server_gives_itself_under_another_name_is_kept_as_a_last_resort(tmp_path: Path, line: str, last_resort: bool) -> None:
    server = DevServer(StartPlan(argv=["x"], display="x", port=5199, cwd=tmp_path))
    server._record(line.format(other=6001))
    assert server._announced() == ([], [6001] if last_resort else [])
    server._record("  Local:   http://localhost:6001/")  # a line that names it plainly makes it a candidate like any other
    assert server._announced() == ([6001], [])


@pytest.mark.skipif(not CAN_ASK, reason="this system is not asked which process listens on a port")
def test_an_address_another_program_listens_on_never_stands_in_for_the_app(
    tmp_path: Path, someone_else: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing on the line marks the address as another program's, and the app never opens its port."""
    monkeypatch.setattr(devserver, "_OWN_PORT_ALONE", 0.5)
    server, said = _stand_in(tmp_path, someone_else, "--say", "  Local:   http://localhost:{other}/", "--own-after", "-1", ready_timeout=12)
    try:
        with pytest.raises(DevServerError, match=f"did not answer on port {server.plan.port}"):
            server.start()
        assert len(said) == 1
    finally:
        server.stop()


@pytest.mark.parametrize(
    "line",
    [
        "[proxy] /api -> http://localhost:{other}",
        "Proxying /graphql to http://127.0.0.1:{other}",
        "[HPM] Proxy created: /socket  => http://localhost:{other}",
        "  API:      http://localhost:{other}/",
        "backend listening on http://0.0.0.0:{other}",
        "Prisma Studio is up on http://localhost:{other}",
        "View Emulator UI at http://127.0.0.1:{other}/",
        "  ➜  Vue DevTools: http://localhost:{other}/__devtools__/",
    ],
)
def test_an_address_its_line_gives_to_something_else_is_not_a_candidate(tmp_path: Path, line: str) -> None:
    server = DevServer(StartPlan(argv=["x"], display="x", port=5199, cwd=tmp_path))
    server._record(line.format(other=6001))
    assert server._announced_ports() == []


@pytest.mark.parametrize(
    "line",
    [
        "  ➜  Local:   http://localhost:{other}/",  # Vite: its arrow is not a proxy arrow
        "   - Local:        http://localhost:{other}",  # Next.js
        "=> Rails 7.1 application starting in development on http://localhost:{other}",
        "Server listening on http://127.0.0.1:{other}",
        "[remix-serve] http://localhost:{other} (http://192.168.1.2:{other})",
        "  API:  http://localhost:7001  |  Local:  http://localhost:{other}",
    ],
)
def test_the_lines_real_dev_servers_print_are_still_read(tmp_path: Path, line: str) -> None:
    server = DevServer(StartPlan(argv=["x"], display="x", port=5199, cwd=tmp_path))
    server._record(line.format(other=6001))
    server._record("  Network: http://localhost:5199/")  # the port it was given is not a second candidate
    assert server._announced_ports() == [6001]


@pytest.mark.skipif(not CAN_ASK, reason="this system is not asked which process listens on a port")
def test_who_listens_on_a_port_is_told_apart(tmp_path: Path) -> None:
    port = free_port()
    code = (
        "import socket, time\n"
        f"s = socket.socket(); s.bind(('127.0.0.1', {port})); s.listen()\n"
        "print('up', flush=True)\ntime.sleep(60)\n"
    )
    mine = socket.socket()
    mine.bind(("127.0.0.1", 0))
    mine.listen()
    tree = spawn_tree([sys.executable, "-c", code], tmp_path)
    try:
        assert tree.proc.stdout is not None and tree.proc.stdout.readline().strip() == b"up"
        assert listener_in_tree(port, tree) is True
        assert listener_in_tree(mine.getsockname()[1], tree) is False  # this test's own socket: another program's
        assert listener_in_tree(free_port(), tree) is None  # nobody listens: there is nothing to tell
    finally:
        tree.kill()
        mine.close()


def test_the_sockets_listening_on_a_port_are_read_from_the_kernel_table() -> None:
    table = (
        "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        "   0: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 31337 1 0000000000000000 100 0 0 10 0\n"
        "   1: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 2212 1 0000000000000000 100 0 0 10 0\n"
        "   2: 0100007F:1F90 0100007F:C3F2 01 00000000:00000000 00:00000000 00000000  1000        0 40404 1 0000000000000000 20 4 30 10 -1\n"
        "   3: 00000000000000000000000001000000:1F90 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 31338 1\n"
    )
    assert listening_inodes(table, 8080) == {"31337", "31338"}  # the connection on the same port is not a listener
    assert listening_inodes(table, 22) == {"2212"}
    assert listening_inodes(table, 3000) == set()
    assert listening_inodes("garbage\nmore garbage here that is not a table at all\n", 8080) == set()
