"""Chromium for a check, a probe or the tester, started and closed with a time limit (REL-18).

Playwright waits without a limit in three places, and each one has held a stopped run forever:

- Starting waits for its driver, which on a machine short of memory may never answer.
- Closing waits for the driver too.
- A call that is cancelled (``locator.count()`` in the middle of a check, say) tells the driver to abort and
  then waits again for its answer. When the event loop is ending, asyncio has cancelled Playwright's own
  reader in the same sweep, so the answer never comes and ``asyncio.run`` never returns.

Here the start and the close are bounded, a :class:`Guard` wakes the calls that wait when everything is
cancelled at once, and the driver's process tree is ended when a limit passes, so no browser is left behind.
Playwright's connection is reached through private names (``_connection``, ``cleanup``, ``_transport``); if a
later Playwright moves them, the guard does nothing and `tests/test_browser_stop.py` fails with a real browser.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.async_api import Browser

logger = logging.getLogger(__name__)

# Playwright gives a launch 30 s of its own; this also covers its driver, which has no limit.
START_TIMEOUT_SECONDS = 90.0
CLOSE_TIMEOUT_SECONDS = 5.0
# After a cancel the close usually cannot finish (see the module docstring), so it is not waited for long.
INTERRUPTED_CLOSE_TIMEOUT_SECONDS = 1.0


class BrowserStartError(RuntimeError):
    """The browser did not start within :data:`START_TIMEOUT_SECONDS`."""


class Guard:
    """Wakes the Playwright calls of one browser when the event loop cancels every task at once.

    It is a task that only waits. Nothing cancels it but :meth:`release` (the browser is being closed in the
    ordinary way) and the event loop's last sweep, and in the sweep it fails the connection, so each call
    that would have waited for the driver ends with an error and its task can finish.
    """

    def __init__(self, owner: Any) -> None:
        self._owner = owner
        self._released = False
        self._task = asyncio.ensure_future(self._watch())
        self._task.add_done_callback(lambda task: task.cancelled() or task.exception())

    async def _watch(self) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if not self._released:
                _wake_waiting_calls(self._owner, cause="the event loop ended with the browser still open")
            raise

    def release(self) -> None:
        self._released = True
        self._task.cancel()


async def start_chromium(manager: Any, headless: bool = True) -> tuple[Any, Any]:
    """Start Playwright (``manager`` is ``async_playwright()``) and Chromium: ``(playwright, browser)``.

    Raises :class:`BrowserStartError` when it takes longer than :data:`START_TIMEOUT_SECONDS`. The start runs
    beside the wait for it, because cancelling a Playwright call makes it wait for the driver once more.
    """
    started: dict[str, Any] = {}

    async def start() -> Any:
        started["playwright"] = await manager.start()
        return await started["playwright"].chromium.launch(headless=headless)

    starting = asyncio.ensure_future(start())
    starting.add_done_callback(lambda task: task.cancelled() or task.exception())
    try:
        done, _ = await asyncio.wait({starting}, timeout=START_TIMEOUT_SECONDS)
    except asyncio.CancelledError:
        _abandon(starting, manager)
        raise
    if not done:
        _abandon(starting, manager)
        raise BrowserStartError(
            f"the browser did not start within {START_TIMEOUT_SECONDS:.0f} s; "
            "the machine may be short of memory, or `contexer setup --browser` may be needed"
        )
    try:
        return started["playwright"], starting.result()
    except BaseException:
        # Playwright started and Chromium did not (not installed, say): the driver is not left running.
        if "playwright" in started:
            await close_browser(playwright=started["playwright"], manager=manager)
        raise


@asynccontextmanager
async def chromium(headless: bool = True) -> AsyncIterator[Browser]:
    """A started Chromium, closed on the way out. Neither the start nor the close can wait forever."""
    from playwright.async_api import async_playwright

    manager: Any = async_playwright()
    guard = Guard(manager)
    playwright: Any = None
    browser: Any = None
    try:
        playwright, browser = await start_chromium(manager, headless)
        yield browser
    finally:
        guard.release()
        if playwright is not None:
            await close_browser(browser, playwright=playwright, manager=manager)


async def close_browser(*closers: Any, playwright: Any = None, manager: Any = None) -> None:
    """Close ``closers`` in order (a page or a context, then its browser), then Playwright. It never hangs.

    The close runs beside the wait for it, because a wait that is cancelled must not cancel the close:
    Playwright answers a cancel by waiting again. With ``playwright`` or ``manager`` the whole browser is
    being closed: when the time is up, or the wait is cancelled, its waiting calls are woken and the driver's
    process tree is ended. Without them only a page or a context is closed, and one that gives no answer is
    left to the close of the browser it belongs to.
    """
    wanted = [closer for closer in closers if closer is not None]
    whole = playwright is not None or manager is not None
    if not wanted and playwright is None:
        _end_driver(manager)
        return

    async def close_all() -> None:
        for closer in wanted:
            try:
                await closer.close()
            except Exception:
                pass
        if playwright is not None:
            try:
                await playwright.stop()
            except Exception:
                pass

    closing = asyncio.ensure_future(close_all())
    closing.add_done_callback(lambda task: task.cancelled() or task.exception())
    current = asyncio.current_task()
    interrupted = current is not None and current.cancelling() > 0
    limit = INTERRUPTED_CLOSE_TIMEOUT_SECONDS if interrupted else CLOSE_TIMEOUT_SECONDS
    try:
        _, pending = await asyncio.wait({closing}, timeout=limit)
    except asyncio.CancelledError:
        if whole:
            _wake_waiting_calls(manager, playwright, cause="the browser was closed while it was being stopped")
            _end_driver(manager, playwright)
        raise
    if pending and whole:
        logger.debug("The browser did not close within %.0f s; ending its driver.", limit)
        _wake_waiting_calls(manager, playwright, cause="the browser did not close in time")
        _end_driver(manager, playwright)
        await asyncio.wait({closing}, timeout=1.0)  # woken, it ends by itself: no task is left when the loop ends


def _abandon(starting: asyncio.Future[Any], manager: Any) -> None:
    """Give up on a start: wake what it waits on, end the driver, and let the task end."""
    _wake_waiting_calls(manager, cause="the browser did not start")
    _end_driver(manager)
    starting.cancel()


def _connection(*owners: Any) -> Any:
    """Playwright's connection to its driver, from ``async_playwright()`` or from any object it gave out."""
    for owner in owners:
        found = getattr(owner, "_connection", None) or getattr(getattr(owner, "_impl_obj", None), "_connection", None)
        if found is not None:
            return found
    return None


def _wake_waiting_calls(*owners: Any, cause: str) -> None:
    """Fail every call still waiting for the driver's answer, so the tasks making them can end."""
    connection = _connection(*owners)
    if connection is None or getattr(connection, "_closed_error", None) is not None:
        return
    try:
        connection.cleanup(cause)
    except Exception as exc:
        logger.debug("Playwright's own cleanup failed (%s); failing its waiting calls one by one.", exc)
        for callback in list(getattr(connection, "_callbacks", {}).values()):
            future = getattr(callback, "future", None)
            if future is not None and not future.done():
                future.set_exception(RuntimeError(cause))


def _end_driver(*owners: Any) -> None:
    """End the process tree of Playwright's driver, which holds Chromium."""
    proc: Any = getattr(getattr(_connection(*owners), "_transport", None), "_proc", None)
    pid = getattr(proc, "pid", None)
    if proc is None or pid is None or getattr(proc, "returncode", None) is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
            )  # fmt: skip
        else:
            proc.kill()  # the driver's pipes close with it, and Chromium exits when they do
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Could not end the browser driver (pid %s): %s", pid, exc)
