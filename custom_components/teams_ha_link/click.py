"""Whether a click in a toast or a camera popup reached Home Assistant in time.

A click that was stuck on the network can arrive up to about a minute late, and must not open
a door by then. So every answer `clicked` of a newer app holds `elapsed_ms`: the time between
its getting the request and the click, on its own clock. The time here since the request was
sent, minus that, is what both were on their way. What the user waited before the click is in
both, so it is no delay: not in the notification centre, and not while the PC slept.

An app that does not send the time works as before.
"""

from __future__ import annotations

import json
import time
from typing import Final

# A click counts when it and its request were at most this many seconds on their way.
MAX_CLICK_DELAY: Final = 10.0
# The app cannot have waited longer than this integration did, apart from two clocks that
# run at a slightly different speed.
CLOCK_TOLERANCE: Final = 1.0
# The click came too late (or nobody can tell): nothing may act on it.
REASON_TOO_LATE: Final = "too_late"

# Also runs while this machine is suspended, unlike the clock of the event loop: a click that
# waited for the machine to wake up must not look fresh. Linux has it; elsewhere the clock of
# the event loop is the best there is. The time of day would not do: it can be set, and after
# a pause it may be right only later.
_CLOCK: Final[int] = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)


def now() -> float:
    """Return the seconds on a clock that no time change or suspend stops."""
    return time.clock_gettime(_CLOCK)


def click_problem(
    payload: bytes, sent: float, limit: float = MAX_CLICK_DELAY
) -> str | None:
    """Return why the click in a valid `toast/result` or `popup/result` may not count, or None.

    `sent`: `now()` when the request was sent. A click without `elapsed_ms` is from an app
    that does not know it, and counts. One that makes no sense does not: then nobody knows
    how old the click is.
    """
    data = json.loads(payload)
    if "elapsed_ms" not in data:
        return None
    waited = now() - sent
    elapsed = data["elapsed_ms"]
    if type(elapsed) is not int or elapsed < 0:
        return "its time is not a number of milliseconds"
    # Compared as whole numbers first: a huge one does not fit in a float.
    if elapsed > (waited + CLOCK_TOLERANCE) * 1000:
        return "its time is longer than since the request"
    delay = waited - elapsed / 1000
    if delay > limit:
        return f"it was {delay:.1f} s on its way, more than {limit:.1f} s"
    return None
