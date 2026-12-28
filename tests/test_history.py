"""Meeting hours in long-term statistics (#11), with a real recorder."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MqttMockHAClient

from custom_components.teams_ha_link.history import (
    MAX_HOURLY_PAYLOAD,
    SERIES,
    parse_hourly,
    statistic_id,
)
from homeassistant.components.recorder import Recorder, get_instance
from homeassistant.components.recorder.statistics import (
    get_metadata,
    statistics_during_period,
    valid_statistic_id,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import DEVICE_ID, RELEASES_URL, TITLE, release

NOW = datetime(2030, 1, 15, 9, 20, tzinfo=dt_util.UTC)
TO = NOW.replace(minute=0)
TOPIC = f"teamshalink/{DEVICE_ID}/stats/hourly"
MINUTES = f"teams_ha_link:{DEVICE_ID}_meeting_minutes"
MEETINGS = f"teams_ha_link:{DEVICE_ID}_meetings"


@pytest.fixture(autouse=True)
def mock_recorder_before_hass(async_test_recorder: Any) -> None:
    """Set up the recorder before Home Assistant."""


@pytest.fixture(autouse=True)
def fixed_now(freezer: FrozenDateTimeFactory) -> None:
    freezer.move_to(NOW)


def ts(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def message(
    hours: dict[int, tuple[int, int]],
    *,
    to: datetime = TO,
    window: timedelta = timedelta(days=14),
    **extra: Any,
) -> str:
    """Return the app's message; the keys of `hours` are hours before `TO`."""
    return json.dumps(
        {
            "from": ts(to - window),
            "to": ts(to),
            "hours": [
                {"start": ts(TO - timedelta(hours=ago)), "minutes": m, "meetings": n}
                for ago, (m, n) in sorted(hours.items(), reverse=True)
            ],
            **extra,
        }
    )


async def _setup(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _send(hass: HomeAssistant, payload: str) -> None:
    # Not `retain=True`: a broker sends a live message without the retain flag, and Home
    # Assistant skips a second retained one.
    async_fire_mqtt_message(hass, TOPIC, payload)
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)


async def _rows(hass: HomeAssistant, stat_id: str) -> list[tuple[int, float, float]]:
    """Return (hours before `TO`, state, sum) of every stored hour."""

    def read() -> dict[str, Any]:
        return statistics_during_period(
            hass,
            NOW - timedelta(days=60),
            None,
            {stat_id},
            "hour",
            None,
            {"state", "sum"},
        )

    rows = await get_instance(hass).async_add_executor_job(read)
    return [
        (round((TO.timestamp() - r["start"]) / 3600), r["state"], r["sum"])
        for r in rows.get(stat_id, [])
    ]


async def test_hours_land_at_their_own_hour(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    # The hour 30 hours ago had minutes but no meeting that counted.
    await _send(hass, message({50: (35, 1), 30: (1, 0), 2: (60, 2)}))
    assert await _rows(hass, MINUTES) == [(50, 35, 35), (30, 1, 36), (2, 60, 96)]
    assert await _rows(hass, MEETINGS) == [(50, 1, 1), (2, 2, 3)]

    meta = await get_instance(hass).async_add_executor_job(
        lambda: get_metadata(hass, statistic_ids={MINUTES, MEETINGS})
    )
    assert meta[MINUTES][1]["unit_of_measurement"] == "min"
    assert meta[MINUTES][1]["name"] == f"{TITLE} meeting minutes"
    assert meta[MINUTES][1]["source"] == "teams_ha_link"
    assert meta[MEETINGS][1]["unit_of_measurement"] is None


async def test_the_start_does_not_wait_for_the_recorder(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """While Home Assistant starts, the recorder does not work through its queue yet.

    Its bootstrap waits for every task that is not a background task, like
    `async_block_till_done` does here.
    """
    await _setup(hass, pc_entry, aioclient_mock)
    started, waiting = asyncio.Event(), asyncio.Event()

    async def wait_for_start(_: Recorder) -> None:
        waiting.set()
        await started.wait()

    with patch.object(Recorder, "async_block_till_done", wait_for_start):
        async_fire_mqtt_message(hass, TOPIC, message({2: (60, 2)}))
        await waiting.wait()
        start = asyncio.create_task(hass.async_block_till_done())
        # No timeout: the clock stands still in these tests.
        for _ in range(100):
            await asyncio.sleep(0)
        start_is_done = start.done()
        started.set()
        await start
        await hass.async_block_till_done(wait_background_tasks=True)
    assert start_is_done
    await async_wait_recording_done(hass)
    assert await _rows(hass, MINUTES) == [(2, 60, 60)]


async def test_the_same_hours_again_change_nothing_and_new_ones_count_on(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    first = message({50: (35, 1)})
    await _send(hass, first)
    await _send(hass, first)
    # Two messages right after each other: the second counts on from the first.
    async_fire_mqtt_message(hass, TOPIC, message({50: (35, 1), 4: (10, 1)}))
    async_fire_mqtt_message(hass, TOPIC, message({50: (35, 1), 4: (10, 1), 3: (5, 0)}))
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)
    expected = [(50, 35, 35), (4, 10, 45), (3, 5, 50)]
    assert await _rows(hass, MINUTES) == expected

    # Also after a reload (or restart): the sum comes from the database.
    assert await hass.config_entries.async_reload(pc_entry.entry_id)
    await _send(hass, message({50: (35, 1), 4: (10, 1), 3: (5, 0), 1: (7, 1)}))
    assert await _rows(hass, MINUTES) == [*expected, (1, 7, 57)]


async def test_a_reset_or_reinstalled_app_keeps_the_history(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    await _send(hass, message({50: (35, 1)}))
    await _send(hass, message({}, reset_at=ts(NOW - timedelta(hours=10))))
    assert await _rows(hass, MINUTES) == [(50, 35, 35)]
    await _send(hass, message({2: (20, 1)}, reset_at=ts(NOW - timedelta(hours=10))))
    assert await _rows(hass, MINUTES) == [(50, 35, 35), (2, 20, 55)]


async def test_a_part_of_the_window_never_skips_hours(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    part = message({2: (20, 1)}, window=timedelta(hours=3))
    await _send(hass, part)
    assert await _rows(hass, MINUTES) == []
    await _send(hass, message({50: (35, 1)}))
    await _send(hass, part)
    assert await _rows(hass, MINUTES) == [(50, 35, 35)]
    # This part starts right after the last stored hour, so nothing can be missing.
    await _send(hass, message({2: (20, 1)}, window=timedelta(hours=49)))
    assert await _rows(hass, MINUTES) == [(50, 35, 35), (2, 20, 55)]


async def test_unreadable_or_future_hours_are_ignored(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    await _send(hass, "not json")
    await _send(hass, "")
    await _send(hass, message({2: (20, 1)}, to=TO + timedelta(hours=3)))
    assert await _rows(hass, MINUTES) == []


def _valid() -> dict[str, Any]:
    return json.loads(message({2: (20, 1)}))


@pytest.mark.parametrize(
    "change",
    [
        {"hours": None},
        {"hours": [1]},
        {"from": None},
        {"from": "2030-01-01T09:30:00Z"},
        {"from": "2030-01-01T09:00:00"},
        {"from": "2020-01-01T09:00:00Z"},
        {"from": "2030-01-16T09:00:00Z"},
        {"from": "0001-01-01T00:00:00+14:00"},
        {"from": "2030-13-01T09:00:00Z"},
        {"hours": [{"start": "2030-01-15T09:00:00Z", "minutes": 1, "meetings": 1}]},
        {"hours": [{"start": "2030-01-15T08:00:00Z", "minutes": 61, "meetings": 1}]},
        {"hours": [{"start": "2030-01-15T08:00:00Z", "minutes": -1, "meetings": 1}]},
        {"hours": [{"start": "2030-01-15T08:00:00Z", "minutes": True, "meetings": 1}]},
        {"hours": [{"start": "2030-01-15T08:00:00Z", "minutes": 1.5, "meetings": 1}]},
        {"hours": [{"start": "2030-01-15T08:00:00Z", "minutes": 1}]},
        {"hours": [{"start": "2030-01-15T08:00:00Z", "minutes": 1, "meetings": 1}] * 2},
    ],
)
def test_parse_refuses_anything_else(change: dict[str, Any]) -> None:
    assert parse_hourly(json.dumps(_valid()).encode()) is not None
    assert parse_hourly(json.dumps(_valid() | change).encode()) is None


def test_parse_limits() -> None:
    end = "9999-12-31T23:00:00Z"
    parsed = parse_hourly(json.dumps({"from": end, "to": end, "hours": []}).encode())
    assert parsed is not None
    assert parse_hourly(b"") is None
    assert parse_hourly(b"[]") is None
    assert parse_hourly(b"\xff") is None
    assert parse_hourly(b"[" * 20_000) is None
    padded = json.dumps(_valid()).encode() + b" " * MAX_HOURLY_PAYLOAD
    assert parse_hourly(padded) is None


def test_statistic_id_is_valid_for_every_device_id() -> None:
    minutes = SERIES[0]
    assert statistic_id("my_pc", minutes) == "teams_ha_link:my_pc_meeting_minutes"
    ids = {statistic_id(d, minutes) for d in ("my_pc", "my__pc", "_my_pc_", "_", "__")}
    # Valid, and two PCs never share a series.
    assert len(ids) == 5
    assert all(valid_statistic_id(i) for i in ids)
