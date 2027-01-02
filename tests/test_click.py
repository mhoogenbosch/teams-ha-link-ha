"""The age of a click in a toast or a camera popup."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from custom_components.teams_ha_link import click
from custom_components.teams_ha_link.click import click_problem


@pytest.mark.parametrize(
    ("elapsed", "waited", "counts"),
    [
        (3000, 3.2, True),
        (0, 0.0, True),
        # A long popup, or a toast clicked in the notification centre just before its time
        # was up: what the user waited is no delay.
        (110_000, 110.4, True),
        (299_000, 300.1, True),
        (299_000, 309.9, False),
        # The PC slept in between: both clocks ran on.
        (95_000, 95.1, True),
        # A slow request and a slow click count together.
        (3000, 12.9, True),
        (3000, 13.1, False),
        # The click was sent after the PC woke up, or the network came back.
        (4000, 56.0, False),
        # Two clocks that differ a little, and one that cannot be true.
        (3900, 3.0, True),
        (4100, 3.0, False),
        (10**400, 3.0, False),
        (-1, 3.0, False),
        ("3000", 3.0, False),
        (3000.0, 3.0, False),
        (True, 3.0, False),
        (None, 3.0, False),
        ([], 3.0, False),
    ],
)
def test_click_problem(
    monkeypatch: pytest.MonkeyPatch, elapsed: Any, waited: float, counts: bool
) -> None:
    monkeypatch.setattr(click, "now", lambda: 1000.0 + waited)
    payload = json.dumps({"id": "a", "reason": "clicked", "elapsed_ms": elapsed})
    assert (click_problem(payload.encode(), 1000.0) is None) is counts


def test_an_older_app_says_no_time() -> None:
    assert click_problem(b'{"id": "a", "reason": "clicked"}', click.now() - 130) is None


def test_a_suspend_of_home_assistant_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The clock of the event loop stands still then; this one must not."""
    boot, loop = 1000.0, 500.0
    monkeypatch.setattr(
        time, "clock_gettime", lambda c: boot if c == time.CLOCK_BOOTTIME else loop
    )
    sent = click.now()
    payload = b'{"id": "a", "reason": "clicked", "elapsed_ms": 4000}'
    # Clicked after 4 s; the machine slept for a minute before the click was read.
    boot, loop = boot + 65, loop + 5
    problem = click_problem(payload, sent)
    assert problem is not None
    assert "61.0 s on its way" in problem


def test_the_clock_is_not_the_time_of_day() -> None:
    assert abs(click.now() - time.clock_gettime(time.CLOCK_BOOTTIME)) < 5
