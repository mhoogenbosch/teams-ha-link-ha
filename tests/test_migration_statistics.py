"""Long-term statistics survive the migration (#23, part C), with a real recorder."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
)
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import MqttMockHAClient

from custom_components.teams_ha_link.managed import Outcome
from homeassistant.components.recorder import Recorder, get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_import_statistics,
    get_metadata,
    statistics_during_period,
    validate_statistics,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .test_migration import (
    BASE,
    FakeApp,
    _migrate,
    _setup,
    discover_app_entities,
    old_entity_id,
    short_timeouts,  # noqa: F401
)

TOTAL = old_entity_id("sensor", "meeting_minutes_total")


@pytest.fixture(autouse=True)
def mock_recorder_before_hass(async_test_recorder: Any) -> None:
    """Set up the recorder before Home Assistant."""


async def test_statistics_metadata_and_rows_unchanged(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await discover_app_entities(hass)
    start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(
        hours=3
    )
    metadata = StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=None,
        source="recorder",
        statistic_id=TOTAL,
        unit_class="duration",
        unit_of_measurement="min",
    )
    async_import_statistics(
        hass,
        metadata,
        [
            StatisticData(start=start + timedelta(hours=i), state=10 * i, sum=10 * i)
            for i in range(3)
        ],
    )
    await async_wait_recording_done(hass)

    def read() -> tuple[Any, Any]:
        meta = get_metadata(hass, statistic_ids={TOTAL})
        rows = statistics_during_period(
            hass, start, None, {TOTAL}, "hour", None, {"sum", "state"}
        )
        return meta, rows

    before = await get_instance(hass).async_add_executor_job(read)
    assert before[0]

    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    await async_wait_recording_done(hass)

    after = await get_instance(hass).async_add_executor_job(read)
    # Same statistic id (= entity_id), same metadata row, same rows.
    assert after == before
    assert hass.states.get(TOTAL) is not None


async def test_statistics_compiled_after_the_migration_continue(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Compiled from the MQTT entity's states, then from ours: one series, no issues."""
    start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) + timedelta(
        hours=1
    )
    freezer.move_to(start + timedelta(minutes=1))
    await discover_app_entities(hass)
    async_fire_mqtt_message(hass, f"{BASE}/meeting_minutes_total/state", "30")
    await async_wait_recording_done(hass)
    assert hass.states.get(TOTAL).state == "30"
    freezer.move_to(start + timedelta(minutes=6))
    do_adhoc_statistics(hass, start=start)
    await async_wait_recording_done(hass)

    def read() -> tuple[Any, Any, Any]:
        meta = get_metadata(hass, statistic_ids={TOTAL})
        rows = statistics_during_period(
            hass, start, None, {TOTAL}, "5minute", None, {"sum", "state"}
        )
        return meta, rows, validate_statistics(hass)

    meta_before, rows_before, issues_before = await get_instance(
        hass
    ).async_add_executor_job(read)
    assert meta_before[TOTAL][1]["unit_of_measurement"] == "min"
    assert [row["state"] for row in rows_before[TOTAL]] == [30]
    assert TOTAL not in issues_before

    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    async_fire_mqtt_message(hass, f"{BASE}/availability", "online")
    async_fire_mqtt_message(hass, f"{BASE}/meeting_minutes_total/state", "45")
    await async_wait_recording_done(hass)
    assert hass.states.get(TOTAL).state == "45"
    freezer.move_to(start + timedelta(minutes=11))
    do_adhoc_statistics(hass, start=start + timedelta(minutes=5))
    await async_wait_recording_done(hass)

    meta_after, rows_after, issues_after = await get_instance(
        hass
    ).async_add_executor_job(read)
    # The same metadata row (id, unit, state class): one continuous series.
    assert meta_after == meta_before
    assert [(row["state"], row["sum"]) for row in rows_after[TOTAL]] == [
        (30, rows_before[TOTAL][0]["sum"]),
        (45, rows_before[TOTAL][0]["sum"] + 15),
    ]
    assert TOTAL not in issues_after
