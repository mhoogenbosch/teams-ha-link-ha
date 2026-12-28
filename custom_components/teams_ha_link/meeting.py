"""Since when a PC is in its current meeting (#15).

The app (capability `meeting`) keeps a retained summary on `teamshalink/<device_id>/meeting`,
`{"since": "<RFC 3339>", "camera": …, "muted": …}`, empty outside a meeting. After a crash
the last one stays on the broker, so it only counts while the app is online.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import json
from typing import Final

from homeassistant.components import mqtt
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .const import TOPIC_BASE
from .entities import parse_availability

# The app's message is about 80 bytes.
MAX_MEETING_PAYLOAD: Final = 1024


def parse_since(payload: bytes) -> datetime | None:
    """Return the start of the meeting in UTC, or None (also outside a meeting)."""
    if not payload or len(payload) > MAX_MEETING_PAYLOAD:
        return None
    try:
        data = json.loads(payload)
        since = data.get("since") if isinstance(data, dict) else None
        parsed = dt_util.parse_datetime(since) if isinstance(since, str) else None
        if parsed is None or parsed.tzinfo is None:
            return None
        return dt_util.as_utc(parsed)
    except ValueError, OverflowError, RecursionError:
        return None


class CurrentMeeting:
    """Follows the `meeting` topic of one PC."""

    def __init__(self, hass: HomeAssistant, device_id: str) -> None:
        """Initialise for one PC."""
        self._hass = hass
        self._base = f"{TOPIC_BASE}/{device_id}"
        self._since: datetime | None = None
        self._online = False

    @property
    def since(self) -> datetime | None:
        """Start of the current meeting, or None if there is none or it is unknown."""
        if not self._online or self._since is None or self._since > dt_util.utcnow():
            return None
        return self._since

    async def async_subscribe(self) -> Callable[[], None]:
        """Listen to the app. Returns the unsubscribe callback."""

        @callback
        def meeting_received(msg: mqtt.ReceiveMessage) -> None:
            self._since = parse_since(bytes(msg.payload))

        @callback
        def availability_received(msg: mqtt.ReceiveMessage) -> None:
            self._online = parse_availability(bytes(msg.payload)) is True

        unsubs = [
            await mqtt.async_subscribe(
                self._hass, f"{self._base}/{topic}", received, qos=1, encoding=None
            )
            for topic, received in (
                ("meeting", meeting_received),
                ("availability", availability_received),
            )
        ]

        @callback
        def unsubscribe() -> None:
            for unsub in unsubs:
                unsub()

        return unsubscribe
