"""REL-13: a CI run that is red only because GitHub had no runner for a job is run again by itself.

Seen on six runs between 2026-11-28 and 2026-12-02: the macOS jobs were cancelled after 15 minutes
with "The job was not acquired by Runner of type hosted", every other job passed, and the run was
marked failed. A job that really failed is never run again: that would hide a flaky test.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / ".github" / "scripts" / "rerun_cancelled.py"
WORKFLOW = REPO / ".github" / "workflows" / "rerun-cancelled.yml"


def _decide() -> Any:
    spec = importlib.util.spec_from_file_location("rerun_cancelled", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.decide


def test_a_run_with_only_cancelled_jobs_beside_passed_ones_is_run_again() -> None:
    again, why = _decide()(["success", "cancelled", "success", "cancelled"], attempt=1)
    assert again and "2 cancelled" in why


@pytest.mark.parametrize(
    ("conclusions", "attempt", "says"),
    [
        (["success", "failure", "cancelled"], 1, "failed"),
        (["success", "timed_out", "cancelled"], 1, "failed"),
        (["success", "success"], 1, "nothing was cancelled"),
        (["success", "cancelled"], 3, "attempt 3"),
        ([], 1, "nothing was cancelled"),
    ],
)
def test_a_real_failure_a_green_run_and_a_third_attempt_are_left_alone(conclusions: list[str], attempt: int, says: str) -> None:
    again, why = _decide()(conclusions, attempt=attempt)
    assert not again and says in why


def test_skipped_jobs_do_not_stop_a_rerun() -> None:
    again, _ = _decide()(["success", "skipped", "cancelled"], attempt=2)
    assert again


def test_the_workflow_follows_ci_only_when_it_failed_and_may_do_nothing_but_rerun() -> None:
    flow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    on = flow[True] if True in flow else flow["on"]
    assert on == {"workflow_run": {"workflows": ["CI"], "types": ["completed"]}}
    assert flow["permissions"] == {"actions": "write", "contents": "read"}
    (job,) = flow["jobs"].values()
    # A run cancelled by a person or by a newer push ends "cancelled", not "failure": it is not this job's business.
    assert "github.event.workflow_run.conclusion == 'failure'" in job["if"]
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "rerun_cancelled.py" in text and "--failed" in text
    # The code that decides comes from the default branch, never from the branch whose run failed.
    assert "workflow_run.head" not in text
