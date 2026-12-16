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
from homeassistant.helpers import device_registry as dr, entity_registry as er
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


def _fired(service_calls: list[ServiceCall]) -> int:
    return sum(call.domain == "test" for call in service_calls)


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
    """L6: renaming the entity AFTER the automation is set up keeps it working."""
    hass.states.async_set(MEETING, STATE_OFF)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {automation.DOMAIN: [_trigger_automation(device.id, "meeting_started")]},
    )
    await hass.async_block_till_done()

    for new_id in ("binary_sensor.office_pc_meeting", "binary_sensor.desk_meeting"):
        er.async_get(hass).async_update_entity(
            er.async_get(hass).async_get_entity_id(
                "binary_sensor", "mqtt", f"teamshalink_{DEVICE_ID}_in_meeting"
            ),
            new_entity_id=new_id,
        )
        await hass.async_block_till_done()
        hass.states.async_set(new_id, STATE_OFF)
        await hass.async_block_till_done()
        hass.states.async_set(new_id, STATE_ON)
        await hass.async_block_till_done()

    assert _fired(service_calls) == 2
    # The old entity_id is no longer watched.
    hass.states.async_set(MEETING, STATE_ON)
    await hass.async_block_till_done()
    assert _fired(service_calls) == 2

    # Turning the automation off detaches the trigger and its registry listener.
    await hass.services.async_call(
        automation.DOMAIN,
        "turn_off",
        {"entity_id": "automation.meeting_started"},
        blocking=True,
    )
    hass.states.async_set("binary_sensor.desk_meeting", STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.desk_meeting", STATE_ON)
    await hass.async_block_till_done()
    assert _fired(service_calls) == 2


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


# --- N7: the registry listener only sees renames -----------------------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (
            {
                "action": "update",
                "entity_id": "binary_sensor.new",
                "old_entity_id": "binary_sensor.old",
                "changes": {"entity_id": "binary_sensor.old"},
            },
            True,
        ),
        (
            {
                "action": "update",
                "entity_id": "binary_sensor.x",
                "changes": {"name": None},
            },
            False,
        ),
        ({"action": "create", "entity_id": "binary_sensor.x"}, False),
        ({"action": "remove", "entity_id": "binary_sensor.x"}, False),
    ],
)
def test_rename_filter(data: dict, expected: bool) -> None:
    from custom_components.teams_ha_link.device_trigger import _is_rename  # noqa: PLC0415

    assert _is_rename(data) is expected


async def test_trigger_listens_with_the_rename_filter(
    hass: HomeAssistant, device: dr.DeviceEntry, service_calls: list[ServiceCall]
) -> None:
    from custom_components.teams_ha_link.device_trigger import _is_rename  # noqa: PLC0415

    def rename_listeners() -> int:
        return sum(
            event_filter is _is_rename
            for _, event_filter in hass.bus._listeners[er.EVENT_ENTITY_REGISTRY_UPDATED]
        )

    assert rename_listeners() == 0
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {automation.DOMAIN: [_trigger_automation(device.id, "meeting_started")]},
    )
    await hass.async_block_till_done()
    assert rename_listeners() == 1

    # A non-rename update (here: the name) leaves the trigger working.
    er.async_get(hass).async_update_entity(MEETING, name="Meeting")
    await hass.async_block_till_done()
    hass.states.async_set(MEETING, STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set(MEETING, STATE_ON)
    await hass.async_block_till_done()
    assert _fired(service_calls) == 1
