"""The repair for a Teams log the app cannot read (#14)."""

from __future__ import annotations

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MqttMockHAClient

from custom_components.teams_ha_link.const import CONF_OWNS_ENTITIES, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .conftest import DEVICE_ID, RELEASES_URL, TITLE, release

TOPIC = f"teamshalink/{DEVICE_ID}/teams_log_health/state"
ISSUE = f"teams_log_unknown_format_{DEVICE_ID}"


async def _setup(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _send(hass: HomeAssistant, payload: str | bytes) -> ir.IssueEntry | None:
    async_fire_mqtt_message(hass, TOPIC, payload)
    await hass.async_block_till_done()
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE)


@pytest.mark.parametrize("owns", [False, True])
async def test_unknown_format_raises_a_repair_until_the_log_is_readable(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    owns: bool,
) -> None:
    pc_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        pc_entry, data={**pc_entry.data, CONF_OWNS_ENTITIES: owns}
    )
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _send(hass, "ok") is None
    issue = await _send(hass, "unknown_format")
    assert issue is not None
    assert not issue.is_fixable
    assert issue.translation_key == "teams_log_unknown_format"
    assert issue.translation_placeholders == {"title": TITLE}

    # Unknown is not "ok".
    for payload in ("None", "", "something_new", b"\xff"):
        assert await _send(hass, payload) is not None, payload

    assert await _send(hass, "ok") is None


@pytest.mark.parametrize("health", ["stale", "not_found"])
async def test_other_states_end_the_repair(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    health: str,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _send(hass, health) is None
    assert await _send(hass, "unknown_format") is not None
    assert await _send(hass, health) is None


async def test_unload_removes_the_repair(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _send(hass, "unknown_format") is not None
    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE) is None
