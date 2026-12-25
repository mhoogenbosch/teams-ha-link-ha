"""Tests for the diagnostics download."""

from __future__ import annotations

import json

from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MqttMockHAClient

from custom_components.teams_ha_link.const import (
    CONF_DEVICES,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    DOMAIN,
    ENTRY_TYPE_PERSON,
)
from custom_components.teams_ha_link.diagnostics import (
    DEVICE_ID_PLACEHOLDER,
    _name_secrets,
    _scrub,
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
        # `device_name` stands in for the attribute of "Audio output" (app #4): a sound
        # device's name can hold a person's name.
        {
            "friendly_name": f"Teams HA Link ({PC_NAME}) In meeting",
            "device_name": "Headset of Anna",
        },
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
    assert meeting["attributes"]["device_name"] == REDACTED
    assert "Anna" not in text
    assert any(e["platform"] == DOMAIN for e in diag["entities"])  # update entity


async def test_person_diagnostics_are_scrubbed(
    hass: HomeAssistant, pc_entry: MockConfigEntry
) -> None:
    hass.states.async_set("person.martijn", "home", {"friendly_name": "Martijn H"})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Martijn H",
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PERSON, CONF_PERSON: "person.martijn"},
        options={CONF_DEVICES: [DEVICE_ID, "home_desktop"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    pc_entry.add_to_hass(hass)  # after setup, so only the person entry loads

    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diag).lower()
    for secret in ("martijn", DEVICE_ID, "home_desktop", PC_NAME.lower()):
        assert secret not in text
    assert diag["entry"]["devices"] == ["**device_id_1**", "**device_id_2**"]
    assert diag["entities"][0]["entity_id"] == (
        "binary_sensor.**person**_in_meeting_on_any_device"
    )


def test_scrub_handles_keys_and_any_name_format() -> None:
    secrets = [
        *_name_secrets("Office laptop of Ann"),  # not "Teams HA Link (...)"
        *_name_secrets("Teams HA Link (ANN-PC)"),
        ("ann_pc", "**device_id**"),
    ]
    scrubbed = _scrub(
        {
            "ann_pc_history": {"binary_sensor.teamshalink_ann_pc_x": "ANN-PC is on"},
            "note": "Office laptop of Ann",
        },
        secrets,
    )
    text = json.dumps(scrubbed)
    assert "ann" not in text.lower().replace("**", "")
    assert "**device_id**_history" in scrubbed


# --- N5: single pass, short secrets skipped, no lost keys -------------------------------


def test_scrub_never_rescrubs_a_placeholder() -> None:
    # "device" and "redacted" are secrets that also occur inside the placeholders.
    secrets = [("pc-01", "**device_id**"), ("device", "X"), ("redacted", "Y")]
    assert _scrub("pc-01 / PC-01", secrets) == "**device_id** / **device_id**"
    assert _scrub("the device", secrets) == "the X"


def test_scrub_prefers_the_longest_secret() -> None:
    secrets = [("ann", "A"), ("ann-laptop", "B")]
    assert _scrub("ann-laptop and ann", secrets) == "B and A"


def test_scrub_skips_very_short_secrets() -> None:
    secrets = [("a", "**x**"), ("pc", "**y**"), ("abc", "**z**")]
    assert _scrub("a pc abc", secrets) == "a pc **z**"


def test_scrub_keeps_keys_that_collide() -> None:
    secrets = [("laptop", "**device_id_1**"), ("desktop", "**device_id_1**")]
    scrubbed = _scrub(
        {"laptop": 1, "desktop": 2, "**device_id_1**_2": 3, "other": 4}, secrets
    )
    assert sorted(scrubbed.values()) == [1, 2, 3, 4]
    assert scrubbed["**device_id_1**"] == 1
    assert scrubbed["**device_id_1**_2"] == 2
    assert scrubbed["**device_id_1**_2_2"] == 3
