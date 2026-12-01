"""Should a failed CI run be run again? Only when no job failed and some were cancelled (REL-13).

GitHub cancels a job it finds no runner for and marks the whole run failed. That is not a failure of
the code. A job that failed or timed out is: it is never run again here.

Reads the job conclusions, one per line, from standard input; the attempt number is the argument.
Exit code 0 and the word ``rerun`` on the first line when the run should be run again.
"""

from __future__ import annotations

import sys

ATTEMPTS = 3
_FAILED = {"failure", "timed_out", "startup_failure", "action_required"}


def decide(conclusions: list[str], attempt: int) -> tuple[bool, str]:
    failed = sum(1 for c in conclusions if c in _FAILED)
    cancelled = sum(1 for c in conclusions if c == "cancelled")
    if failed:
        return False, f"{failed} job(s) failed: a real failure is not run again"
    if not cancelled:
        return False, "nothing was cancelled"
    if attempt >= ATTEMPTS:
        return False, f"{cancelled} cancelled, but this was attempt {attempt}: giving up"
    return True, f"{cancelled} cancelled and none failed on attempt {attempt}"


if __name__ == "__main__":
    again, why = decide([line.strip() for line in sys.stdin if line.strip()], int(sys.argv[1]))
    print("rerun" if again else "leave")
    print(why)
