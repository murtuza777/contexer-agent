"""``--sample N``: a part of a suite small enough to run twice, and the same part every time.

A full tester suite is about 14 million tokens on one model, so it is run
once and never again, and a change is then judged against nothing. A sample
is there to be run before and after a change.

The rule has no randomness and no seed. The suite's cases are put in groups
(the apps; for the reviewer suite, planted and clean), each group in its
fixed order, and the sample goes round the groups taking one case from each
until it has N. So the first N cases are not all from the first app, the
sample can be read off the fixture folders by hand, and it does not depend
on a random number generator staying the same between Python versions. What
it costs: a sample is the first cases of each group, not a random draw, so
its rates say how a change moved those cases and are not an estimate for
the whole suite.

A report says that it is a sample and names its cases. Two reports are
compared only like for like (:func:`unlike`).
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import zip_longest
from typing import TypeVar

T = TypeVar("T")
_NONE = object()


def spread(groups: Sequence[Sequence[T]], n: int) -> list[T]:
    """The first ``n`` cases going round ``groups``, one from each in turn. All of them when there are no more."""
    picked: list[T] = []
    for row in zip_longest(*groups, fillvalue=_NONE):
        for case in row:
            if case is _NONE:  # this group has run out
                continue
            if len(picked) == n:
                return picked
            picked.append(case)  # type: ignore[arg-type]
    return picked


def unlike(sample: int | None, cases: Sequence[str], other_sample: int | None, other_cases: Sequence[str]) -> str:
    """Why this run and that report are not like for like. Empty when they are."""
    if sample is None and other_sample is None:
        return ""
    if sample is None:
        return f"this run is not a sample and that report is a sample of {other_sample} cases"
    if other_sample is None:
        return f"this run is a sample of {sample} cases and that report is not a sample"
    if set(cases) != set(other_cases):
        here, there = len(set(cases) - set(other_cases)), len(set(other_cases) - set(cases))
        return f"the two are samples of different cases ({here} only in this run, {there} only in that report)"
    return ""


def sample_line(sample: int | None, cases: Sequence[str]) -> list[str]:
    """What a results page says of a sample: nothing when the run was not one."""
    if sample is None:
        return []
    named = ", ".join(f"`{case}`" for case in cases)
    return ["", f"A sample of {sample} cases (`--sample {sample}`), not the whole suite: {named}. Compare it only with the same sample."]
