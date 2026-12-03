"""A browser that does not start, or does not close, cannot hold a run forever (REL-18).

Seen on 2026-12-03 on a machine short of memory: a run that was stopped never returned. The event loop was
ending, and a task that still had a browser open waited on Playwright's own close, which waits for an answer
from a connection that had just been cancelled with it. Starting and closing the browser now have a time
limit, and the driver's process tree is ended when the limit passes.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest

from contexer.browser import launch
from contexer.verification.checks import Check
from contexer.verification.runner import CheckRunner

pytestmark = pytest.mark.anyio


async def _never() -> None:
    await asyncio.Event().wait()


class _Browser:
    version = "fake"

    def __init__(self, close_answers: bool = True) -> None:
        self.close_answers = close_answers
        self.closed = False

    async def close(self) -> None:
        if not self.close_answers:
            await _never()
        self.closed = True


class _Playwright:
    """What `async_playwright()` gives: a manager whose `start()` returns the object with `.chromium`."""

    def __init__(self, starts: bool = True, launches: bool = True, close_answers: bool = True) -> None:
        self.starts = starts
        self.launches = launches
        self.close_answers = close_answers
        self.browser = _Browser(close_answers)
        self.stopped = False
        self.chromium = self

    async def start(self) -> _Playwright:
        if not self.starts:
            await _never()
        return self

    async def launch(self, headless: bool = True) -> _Browser:
        if not self.launches:
            await _never()
        return self.browser

    async def stop(self) -> None:
        if not self.close_answers:
            await _never()
        self.stopped = True


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Put a fake Playwright in place; `ended` lists every time the driver's process tree was ended."""
    import playwright.async_api

    state: dict[str, Any] = {"ended": []}

    def install(**kwargs: Any) -> _Playwright:
        state["playwright"] = _Playwright(**kwargs)
        monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: state["playwright"])
        return state["playwright"]

    monkeypatch.setattr(launch, "_end_driver", lambda *owners: state["ended"].append(owners))
    state["install"] = install
    return state


async def test_a_browser_that_opens_and_closes_is_left_to_close_itself(fake: Any) -> None:
    playwright = fake["install"]()
    async with launch.chromium() as browser:
        assert browser is playwright.browser
    assert playwright.browser.closed and playwright.stopped
    assert fake["ended"] == []  # nothing was forced


async def test_a_browser_that_does_not_start_is_an_error_within_the_limit(fake: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    fake["install"](starts=False)  # Playwright's driver never answers
    monkeypatch.setattr(launch, "START_TIMEOUT_SECONDS", 0.2)
    began = time.monotonic()
    with pytest.raises(launch.BrowserStartError, match="did not start within"):
        async with launch.chromium():
            pytest.fail("the browser never started, so nothing may run in it")
    assert time.monotonic() - began < 5
    assert len(fake["ended"]) == 1  # the driver that was started for it is not left running


async def test_checks_say_the_browser_did_not_start(fake: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    fake["install"](launches=False)
    monkeypatch.setattr(launch, "START_TIMEOUT_SECONDS", 0.2)
    check = Check.model_validate({"steps": [], "expect": [{"kind": "visible", "target": {"text": "Tasks"}}]})
    [result] = await CheckRunner().run("http://127.0.0.1:9", [("tasks-shown", check)])
    assert not result.passed
    assert "browser launch" in (result.failed_step or "") and "did not start within" in (result.failed_step or "")


async def test_a_close_that_never_answers_is_not_waited_for_past_the_limit(fake: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    playwright = fake["install"](close_answers=False)
    monkeypatch.setattr(launch, "CLOSE_TIMEOUT_SECONDS", 0.2)
    began = time.monotonic()
    async with launch.chromium():
        pass
    assert time.monotonic() - began < 5
    assert not playwright.stopped and len(fake["ended"]) == 1  # the close gave no answer, so the driver was ended


async def test_a_cancelled_task_does_not_wait_on_a_close_that_never_answers(fake: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The stop itself: the task is cancelled once, and its clean-up must end without a second cancel."""
    fake["install"](close_answers=False)
    monkeypatch.setattr(launch, "INTERRUPTED_CLOSE_TIMEOUT_SECONDS", 0.2)
    opened = asyncio.Event()

    async def work() -> None:
        async with launch.chromium():
            opened.set()
            await _never()

    task = asyncio.create_task(work())
    await opened.wait()
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=5)
    assert done and task.cancelled()
    assert len(fake["ended"]) == 1


LEFT_OPEN = """
import asyncio, sys, tempfile
from pathlib import Path

from contexer.verification.checks import Check
from contexer.verification.runner import CheckRunner
from contexer.workflow.app_server import StaticAppServer


async def go(url: str) -> None:
    check = Check.model_validate({"steps": [], "expect": [{"kind": "visible", "target": {"text": "never shown"}}]})
    # Left running, as a node of the run's graph is when the run's own coroutine has ended.
    asyncio.create_task(CheckRunner(expect_timeout=600).run(url, [("waits", check)]))
    await asyncio.sleep(float(sys.argv[1]))


root = Path(tempfile.mkdtemp())
(root / "index.html").write_text("<p>hello</p>", encoding="utf-8")
with StaticAppServer(root) as server:
    asyncio.run(go(server.url))
print("the loop ended", flush=True)
"""


def test_a_check_still_in_its_browser_does_not_keep_the_event_loop_from_ending(request: pytest.FixtureRequest) -> None:
    """With a real browser, in its own process: before REL-18 `asyncio.run` never returned here."""
    if request.config.getoption("--no-browser"):
        pytest.skip("needs a browser (--no-browser)")
    src = Path(__file__).resolve().parents[1] / "src"
    try:
        done = subprocess.run(
            [sys.executable, "-c", textwrap.dedent(LEFT_OPEN), "6"],
            capture_output=True, text=True, timeout=150, env={**__import__("os").environ, "PYTHONPATH": str(src)},
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        pytest.fail("the process was still waiting on its browser 150 s after the event loop was told to end")
    assert "the loop ended" in done.stdout, done.stderr[-800:]
