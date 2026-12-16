"""Tests for device triggers and device conditions."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_get_device_automations,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import MqttMockHAClient

from custom_components.teams_ha_link.const import DOMAIN
from homeassistant.components import automation
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from .conftest import DEVICE_ID, RELEASES_URL, release
from .helpers import add_mqtt_device

MEETING = f"binary_sensor.teamshalink_{DEVICE_ID}_in_meeting"
VIDEO = f"binary_sensor.teamshalink_{DEVICE_ID}_video_on"
MUTED = f"binary_sensor.teamshalink_{DEVICE_ID}_teams_mic_muted"


@pytest.fixture
async def device(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> dr.DeviceEntry:
    """Set up a PC entry on top of an MQTT-discovered device."""
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    add_mqtt_device(hass)
    pc_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(pc_entry.entry_id)
    await hass.async_block_till_done()
    return _companion(hass, pc_entry)


def _companion(hass: HomeAssistant, entry: MockConfigEntry) -> dr.DeviceEntry:
    """Return the companion device, where the triggers and conditions live."""
    return dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, DEVICE_ID), entry.entry_id
    )


async def test_get_triggers(hass: HomeAssistant, device: dr.DeviceEntry) -> None:
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    ours = {t["type"] for t in triggers if t["domain"] == DOMAIN}
    assert ours == {
        "meeting_started",
        "meeting_ended",
        "camera_on",
        "camera_off",
        "muted",
        "unmuted",
    }


async def test_get_triggers_only_for_existing_entities(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    aioclient_mock.get(RELEASES_URL, json=[])
    add_mqtt_device(hass, keys=("in_meeting",))
    pc_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(pc_entry.entry_id)
    device = _companion(hass, pc_entry)
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert {t["type"] for t in triggers if t["domain"] == DOMAIN} == {
        "meeting_started",
        "meeting_ended",
    }


async def test_get_conditions(hass: HomeAssistant, device: dr.DeviceEntry) -> None:
    conditions = await async_get_device_automations(
        hass, DeviceAutomationType.CONDITION, device.id
    )
    assert {c["type"] for c in conditions if c["domain"] == DOMAIN} == {
        "is_in_meeting",
        "is_not_in_meeting",
        "is_camera_on",
        "is_camera_off",
        "is_muted",
        "is_unmuted",
    }


def _trigger_automation(device_id: str, trigger_type: str) -> dict:
    return {
        "alias": trigger_type,
        "triggers": [
            {
                "trigger": "device",
                "domain": DOMAIN,
                "device_id": device_id,
                "type": trigger_type,
            }
        ],
        "actions": [
            {"action": "test.automation", "data": {"type": trigger_type}},
        ],
    }


async def test_triggers_fire(
    hass: HomeAssistant, device: dr.DeviceEntry, service_calls: list[ServiceCall]
) -> None:
    for entity_id in (MEETING, VIDEO, MUTED):
        hass.states.async_set(entity_id, STATE_OFF)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                _trigger_automation(device.id, t)
                for t in (
                    "meeting_started",
                    "meeting_ended",
                    "camera_on",
                    "camera_off",
                    "muted",
                    "unmuted",
                )
            ]
        },
    )
    await hass.async_block_till_done()

    def fired() -> list[str]:
        return [c.data["type"] for c in service_calls]

    hass.states.async_set(MEETING, STATE_ON)
    await hass.async_block_till_done()
    assert fired() == ["meeting_started"]

    hass.states.async_set(VIDEO, STATE_ON)
    hass.states.async_set(MUTED, STATE_ON)
    await hass.async_block_till_done()
    assert fired()[1:] == ["camera_on", "muted"]

    hass.states.async_set(MUTED, STATE_OFF)
    hass.states.async_set(VIDEO, STATE_OFF)
    hass.states.async_set(MEETING, STATE_OFF)
    await hass.async_block_till_done()
    assert fired()[3:] == ["unmuted", "camera_off", "meeting_ended"]


async def test_unknown_does_not_trigger(
    hass: HomeAssistant, device: dr.DeviceEntry, service_calls: list[ServiceCall]
) -> None:
    hass.states.async_set(MEETING, STATE_UNKNOWN)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                _trigger_automation(device.id, "meeting_started"),
                _trigger_automation(device.id, "meeting_ended"),
            ]
        },
    )
    await hass.async_block_till_done()
    # Back from unknown after a restart: not a meeting start.
    hass.states.async_set(MEETING, STATE_ON)
    await hass.async_block_till_done()
    hass.states.async_set(MEETING, STATE_UNKNOWN)
    await hass.async_block_till_done()
    assert service_calls == []


async def test_triggers_survive_entity_rename(
    hass: HomeAssistant, device: dr.DeviceEntry, service_calls: list[ServiceCall]
) -> None:
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    er.async_get(hass).async_update_entity(
        MEETING, new_entity_id="binary_sensor.office_pc_meeting"
    )
    hass.states.async_set("binary_sensor.office_pc_meeting", STATE_OFF)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {automation.DOMAIN: [_trigger_automation(device.id, "meeting_started")]},
    )
    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.office_pc_meeting", STATE_ON)
    await hass.async_block_till_done()
    assert len(service_calls) == 1


@pytest.mark.parametrize(
    ("condition_type", "entity_id", "state", "expected"),
    [
        ("is_in_meeting", MEETING, STATE_ON, True),
        ("is_in_meeting", MEETING, STATE_OFF, False),
        ("is_not_in_meeting", MEETING, STATE_OFF, True),
        ("is_not_in_meeting", MEETING, STATE_UNKNOWN, False),
        ("is_in_meeting", MEETING, STATE_UNKNOWN, False),
        ("is_camera_on", VIDEO, STATE_ON, True),
        ("is_camera_off", VIDEO, STATE_ON, False),
        ("is_muted", MUTED, STATE_ON, True),
        ("is_unmuted", MUTED, STATE_OFF, True),
    ],
)
async def test_conditions(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    service_calls: list[ServiceCall],
    condition_type: str,
    entity_id: str,
    state: str,
    expected: bool,
) -> None:
    hass.states.async_set(entity_id, state)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "triggers": [{"trigger": "event", "event_type": "test_event"}],
                    "conditions": [
                        {
                            "condition": "device",
                            "domain": DOMAIN,
                            "device_id": device.id,
                            "type": condition_type,
                        }
                    ],
                    "actions": [{"action": "test.automation"}],
                }
            ]
        },
    )
    await hass.async_block_till_done()
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert (len(service_calls) == 1) is expected
