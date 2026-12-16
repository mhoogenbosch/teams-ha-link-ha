"""Tests for the diagnostics download."""

from __future__ import annotations

import json

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import MqttMockHAClient

from custom_components.teams_ha_link.const import (
    CONF_DEVICES,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    DOMAIN,
    ENTRY_TYPE_PERSON,
)
from custom_components.teams_ha_link.diagnostics import (
    DEVICE_ID_PLACEHOLDER,
    async_get_config_entry_diagnostics,
)
from homeassistant.components.diagnostics import REDACTED
from homeassistant.core import HomeAssistant

from .conftest import (
    DEVICE_ID,
    INFO_TOPIC,
    PC_NAME,
    RELEASES_URL,
    info_payload,
    release,
)
from .helpers import add_mqtt_device


async def test_pc_diagnostics_are_redacted(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    add_mqtt_device(hass)
    pc_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(pc_entry.entry_id)
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    hass.states.async_set(
        f"binary_sensor.teamshalink_{DEVICE_ID}_in_meeting",
        "on",
        {"friendly_name": f"Teams HA Link ({PC_NAME}) In meeting"},
    )
    await hass.async_block_till_done()

    diag = await async_get_config_entry_diagnostics(hass, pc_entry)
    text = json.dumps(diag)
    assert PC_NAME.lower() not in text.lower()
    assert DEVICE_ID not in text

    assert diag["info"]["name"] == REDACTED
    assert diag["info"]["device_id"] == DEVICE_ID_PLACEHOLDER
    assert diag["info"]["version"] == "0.1.0"
    assert diag["info"]["protocol"] == 1
    assert diag["entry"]["title"] == REDACTED
    assert diag["devices"]["mqtt"]["name"] == REDACTED
    assert diag["devices"]["companion"]["name"] == REDACTED
    assert diag["latest_release"]["version"] == "0.1.0"

    states = {e["entity_id"]: e for e in diag["entities"]}
    meeting = states[f"binary_sensor.teamshalink_{DEVICE_ID_PLACEHOLDER}_in_meeting"]
    assert meeting["state"] == "on"
    assert meeting["attributes"]["friendly_name"] == REDACTED
    assert any(e["platform"] == DOMAIN for e in diag["entities"])  # update entity


async def test_person_diagnostics(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Martijn",
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PERSON, CONF_PERSON: "person.martijn"},
        options={CONF_DEVICES: [DEVICE_ID]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["entry"]["title"] == REDACTED
    assert diag["entry"]["devices"] == [DEVICE_ID]
    assert diag["entities"][0]["entity_id"] == (
        "binary_sensor.martijn_in_meeting_on_any_device"
    )
