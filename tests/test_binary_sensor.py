"""Tests for the person aggregate "in a meeting on any device"."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.teams_ha_link.binary_sensor import aggregate_in_meeting
from custom_components.teams_ha_link.const import (
    CONF_DEVICES,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    DOMAIN,
    ENTRY_TYPE_PERSON,
)
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .helpers import add_mqtt_device

AGGREGATE = "binary_sensor.martijn_in_meeting_on_any_device"
LAPTOP = "binary_sensor.teamshalink_laptop_in_meeting"
DESKTOP = "binary_sensor.teamshalink_desktop_in_meeting"


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ([STATE_ON, STATE_OFF], True),
        ([STATE_UNKNOWN, STATE_ON], True),
        ([STATE_UNAVAILABLE, STATE_ON], True),
        ([STATE_OFF, STATE_OFF], False),
        ([STATE_OFF, STATE_UNKNOWN], False),  # one answer is enough for "no"
        ([STATE_UNAVAILABLE, STATE_OFF], False),
        ([STATE_UNKNOWN, STATE_UNKNOWN], None),  # unknown is not "no"
        ([STATE_UNKNOWN, STATE_UNAVAILABLE, None], None),
        ([], None),
    ],
)
def test_aggregate_logic(states: list[str | None], expected: bool | None) -> None:
    assert aggregate_in_meeting(states) is expected


@pytest.fixture
async def person_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up a person over two PCs."""
    hass.states.async_set("person.martijn", "home", {"friendly_name": "Martijn"})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Martijn",
        unique_id="person_person.martijn",
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PERSON, CONF_PERSON: "person.martijn"},
        options={CONF_DEVICES: ["laptop", "desktop"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_aggregate_entity(
    hass: HomeAssistant, person_entry: MockConfigEntry
) -> None:
    state = hass.states.get(AGGREGATE)
    assert state is not None
    assert state.state == STATE_UNKNOWN  # no PC has said anything yet
    assert state.name == "Martijn in a meeting on any device"

    hass.states.async_set(LAPTOP, STATE_OFF)
    await hass.async_block_till_done()
    assert hass.states.get(AGGREGATE).state == STATE_OFF

    hass.states.async_set(DESKTOP, STATE_ON)
    await hass.async_block_till_done()
    assert hass.states.get(AGGREGATE).state == STATE_ON

    hass.states.async_set(DESKTOP, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get(AGGREGATE).state == STATE_OFF

    hass.states.async_set(LAPTOP, STATE_UNKNOWN)
    await hass.async_block_till_done()
    assert hass.states.get(AGGREGATE).state == STATE_UNKNOWN


async def test_aggregate_follows_renamed_entity(
    hass: HomeAssistant, person_entry: MockConfigEntry
) -> None:
    add_mqtt_device(hass, "laptop", keys=("in_meeting",))
    await hass.async_block_till_done()
    ent_reg = er.async_get(hass)
    ent_reg.async_update_entity(
        LAPTOP, new_entity_id="binary_sensor.work_laptop_meeting"
    )
    await hass.async_block_till_done()

    hass.states.async_set("binary_sensor.work_laptop_meeting", STATE_ON)
    await hass.async_block_till_done()
    assert hass.states.get(AGGREGATE).state == STATE_ON


async def test_aggregate_options_reload(
    hass: HomeAssistant, person_entry: MockConfigEntry
) -> None:
    hass.states.async_set(DESKTOP, STATE_ON)
    await hass.async_block_till_done()
    assert hass.states.get(AGGREGATE).state == STATE_ON

    result = await hass.config_entries.options.async_init(person_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_DEVICES: ["laptop"]}
    )
    await hass.async_block_till_done()
    assert hass.states.get(AGGREGATE).state == STATE_UNKNOWN


async def test_aggregate_name_follows_person_name(hass: HomeAssistant) -> None:
    """L7: slug until the person loads, then the friendly name, also after a rename."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Martijn",
        unique_id="person_person.martijn",
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PERSON, CONF_PERSON: "person.martijn"},
        options={CONF_DEVICES: ["laptop"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(AGGREGATE).name == "martijn in a meeting on any device"

    hass.states.async_set("person.martijn", "home", {"friendly_name": "Martijn H."})
    await hass.async_block_till_done()
    assert hass.states.get(AGGREGATE).name == "Martijn H. in a meeting on any device"

    hass.states.async_set("person.martijn", "away", {"friendly_name": "Tijn"})
    await hass.async_block_till_done()
    assert hass.states.get(AGGREGATE).name == "Tijn in a meeting on any device"
    # The entity_id stays stable.
    assert hass.states.get(AGGREGATE).entity_id == AGGREGATE


def test_manifest_loads_after_person() -> None:
    """L7: person sets up first, so its friendly name is known at setup."""
    import json  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    manifest = json.loads(
        (
            Path(__file__).parents[1]
            / "custom_components"
            / "teams_ha_link"
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest["after_dependencies"] == ["person"]
