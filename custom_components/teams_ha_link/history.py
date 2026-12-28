"""Meeting minutes and meetings per hour in Home Assistant's long-term statistics (#11).

The app publishes its finished hours of the last 14 days on the retained topic
`teamshalink/<device_id>/stats/hourly` (capability `stats_hourly`, see
docs/PROTOCOL-2-PROPOSAL.md, section 1):

    {"from": "2030-01-01T09:00:00Z", "to": "2030-01-15T09:00:00Z",
     "hours": [{"start": "2030-01-07T09:00:00Z", "minutes": 35, "meetings": 1}],
     "reset_at": "2030-01-02T12:00:00Z"}

They become two external statistics per PC, next to the app's own sensors, which are left
alone. So an hour in which the PC was away from home still lands at the right hour.

The import only ever appends: hours after the last imported one, with the sum counting on.
A finished hour never changes in the app, so nothing is missed. And an app that forgot its
hours (**Reset statistics**, or a new installation) cannot wipe what is already here;
`reset_at` is therefore not needed. Only hours with a value are stored.

Everything read from MQTT is untrusted: a message that is not exactly as above is ignored
as a whole.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import logging
from typing import Any, Final

from homeassistant.components import mqtt
from homeassistant.components.recorder import DOMAIN as RECORDER_DOMAIN, get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util, slugify

from .const import DOMAIN, TOPIC_BASE

_LOGGER = logging.getLogger(__name__)

# The app's own limit for this message.
MAX_HOURLY_PAYLOAD: Final = 32 * 1024
HOUR: Final = timedelta(hours=1)
# The window the app publishes by itself.
WINDOW: Final = timedelta(days=14)
# A meeting counts once it lasts 60 seconds, so an hour cannot hold more than this.
MAX_PER_HOUR: Final = 60


@dataclass(frozen=True, slots=True)
class HourlyStats:
    """The finished hours of one message; `hours` is sorted by start."""

    start: datetime
    end: datetime
    hours: tuple[tuple[datetime, int, int], ...]


@dataclass(frozen=True, slots=True)
class Series:
    """One of the two statistics of a PC."""

    key: str
    label: str
    # Position of the value in a row of `HourlyStats.hours`.
    column: int
    unit: str | None
    unit_class: str | None


SERIES: Final = (
    Series("meeting_minutes", "meeting minutes", 1, UnitOfTime.MINUTES, "duration"),
    Series("meetings", "meetings", 2, None, None),
)


def statistic_id(device_id: str, series: Series) -> str:
    """Return the id of one statistic, such as `teams_ha_link:my_pc_meeting_minutes`."""
    name = slugify(device_id)
    if name != device_id:
        # A device id set by hand can hold underscores that a statistic id may not. The
        # hash keeps `my__pc` and `my_pc` apart: two PCs must never share a series.
        name = f"{name}_{hashlib.sha256(device_id.encode()).hexdigest()[:8]}"
    return f"{DOMAIN}:{name}_{series.key}"


def _hour(value: Any) -> datetime | None:
    """Return a whole hour in UTC, or None."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = dt_util.parse_datetime(value)
        if parsed is None or parsed.tzinfo is None:
            return None
        parsed = dt_util.as_utc(parsed)
    except ValueError, OverflowError:
        return None
    if parsed.minute or parsed.second or parsed.microsecond:
        return None
    return parsed


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= MAX_PER_HOUR else None


def _load(payload: bytes) -> dict[str, Any] | None:
    if not payload or len(payload) > MAX_HOURLY_PAYLOAD:
        return None
    try:
        data = json.loads(payload)
    except ValueError, RecursionError:
        return None
    return data if isinstance(data, dict) else None


def parse_hourly(payload: bytes) -> HourlyStats | None:
    """Return the hours of a `stats/hourly` message, or None if anything is off."""
    data = _load(payload)
    if data is None or not isinstance(data.get("hours"), list):
        return None
    start, end = _hour(data.get("from")), _hour(data.get("to"))
    if start is None or end is None or not timedelta() <= end - start <= WINDOW:
        return None
    hours: dict[datetime, tuple[datetime, int, int]] = {}
    for item in data["hours"]:
        if not isinstance(item, dict):
            return None
        hour = _hour(item.get("start"))
        minutes, meetings = _count(item.get("minutes")), _count(item.get("meetings"))
        if (
            hour is None
            or minutes is None
            or meetings is None
            or not start <= hour < end
            or hour in hours
        ):
            return None
        hours[hour] = (hour, minutes, meetings)
    return HourlyStats(start, end, tuple(hours[h] for h in sorted(hours)))


class StatisticsImport:
    """Imports the finished hours of one PC."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device_id: str) -> None:
        """Initialise for one PC."""
        self._hass = hass
        self._entry = entry
        self._device_id = device_id
        # One import at a time: each one counts on from the last stored sum.
        self._lock = asyncio.Lock()

    async def async_subscribe(self) -> Callable[[], None]:
        """Listen to the app's hours. Returns the unsubscribe callback."""
        return await mqtt.async_subscribe(
            self._hass,
            f"{TOPIC_BASE}/{self._device_id}/stats/hourly",
            self._received,
            qos=1,
            encoding=None,
        )

    @callback
    def _received(self, msg: mqtt.ReceiveMessage) -> None:
        if not msg.payload or RECORDER_DOMAIN not in self._hass.config.components:
            return
        stats = parse_hourly(bytes(msg.payload))
        if stats is None:
            _LOGGER.debug("Ignoring an unreadable message on %s", msg.topic)
            return
        if stats.end > dt_util.utcnow() + HOUR:
            # The PC's clock is ahead. Hours in the future would block the real ones. A
            # clock that is less than an hour ahead still works: a smaller margin would
            # refuse every message of such a PC.
            _LOGGER.debug("Ignoring hours in the future on %s", msg.topic)
            return
        # In the background: the app's retained message comes in while Home Assistant starts,
        # and the import then waits for the recorder, which only works through its queue once
        # Home Assistant has started. A normal task made the start wait for the import, and so
        # last until the 5 minute limit (v0.5.0).
        self._entry.async_create_background_task(
            self._hass, self._async_import(stats), f"{DOMAIN} statistics import"
        )

    async def _async_import(self, stats: HourlyStats) -> None:
        async with self._lock:
            imported = [await self._async_import_series(stats, s) for s in SERIES]
            if any(imported):
                # The next import reads the sums back, so they must be stored by then.
                await get_instance(self._hass).async_block_till_done()

    async def _async_import_series(self, stats: HourlyStats, series: Series) -> bool:
        """Queue the new hours of one statistic. Returns False if there are none."""
        stat_id = statistic_id(self._device_id, series)
        rows = await get_instance(self._hass).async_add_executor_job(
            get_last_statistics, self._hass, 1, stat_id, False, {"sum"}
        )
        last: datetime | None = None
        total = 0.0
        if stat_id in rows:
            row = rows[stat_id][0]
            last = dt_util.utc_from_timestamp(row["start"])
            total = row.get("sum") or 0.0
        if stats.end - stats.start < WINDOW and (
            last is None or stats.start > last + HOUR
        ):
            # An answer to someone's request for fewer hours. Appending it could skip
            # hours for good; the app sends the full window again within the hour.
            return False
        new: list[StatisticData] = []
        for hour in stats.hours:
            value = hour[series.column]
            if not value or (last is not None and hour[0] <= last):
                continue
            total += value
            new.append(StatisticData(start=hour[0], state=value, sum=total))
        if not new:
            return False
        async_add_external_statistics(
            self._hass,
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{self._entry.title} {series.label}",
                source=DOMAIN,
                statistic_id=stat_id,
                unit_class=series.unit_class,
                unit_of_measurement=series.unit,
            ),
            new,
        )
        return True
