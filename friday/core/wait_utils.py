"""Responsive monotonic polling helpers replacing blind fixed-duration sleeps."""

from __future__ import annotations

import time
from typing import TypeVar
from collections.abc import Callable

_T = TypeVar("_T")


def poll_until(
    predicate: Callable[[], _T | None],
    *,
    timeout: float,
    interval: float = 0.05,
    initial_delay: float = 0.0,
) -> _T | None:
    """Poll predicate until it returns a truthy value or monotonic timeout expires."""
    budget = max(0.0, float(timeout))
    deadline = time.monotonic() + budget
    if initial_delay > 0.0:
        first_wait = min(float(initial_delay), max(0.0, deadline - time.monotonic()))
        if first_wait > 0.0:
            time.sleep(first_wait)

    step = max(0.005, float(interval))
    while True:
        res = predicate()
        if res:
            return res
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return None
        time.sleep(min(step, remaining))


def poll_value(
    getter: Callable[[], _T],
    ready: Callable[[_T], bool],
    *,
    timeout: float,
    interval: float = 0.08,
    initial_delay: float = 0.0,
) -> _T:
    """Poll getter until ready(value) holds or monotonic timeout expires, returning latest value."""
    budget = max(0.0, float(timeout))
    deadline = time.monotonic() + budget
    if initial_delay > 0.0:
        first_wait = min(float(initial_delay), max(0.0, deadline - time.monotonic()))
        if first_wait > 0.0:
            time.sleep(first_wait)

    step = max(0.005, float(interval))
    while True:
        value = getter()
        if ready(value):
            return value
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return value
        time.sleep(min(step, remaining))
