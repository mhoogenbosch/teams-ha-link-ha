"""The app entities this integration owns (#23, part A)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MqttMockHAClient

from custom_components.teams_ha_link import PcData
from custom_components.teams_ha_link.binary_sensor import AppBinarySensor
from custom_components.teams_ha_link.const import (
    CONF_DEVICE_ID,
    CONF_ENTRY_TYPE,
    CONF_OWNS_ENTITIES,
    DOMAIN,
    ENTRY_TYPE_PC,
)
from custom_components.teams_ha_link.entities import (
    APP_ENTITIES,
    MAX_ATTRIBUTES_PAYLOAD,
    MAX_DISPLAYS,
    MAX_IDLE_MINUTES,
    parse_audio_attributes,
    parse_bounded_number,
    parse_enum,
    parse_history,
    parse_number,
    parse_on_off,
    parse_timestamp,
    toast_payload,
    unknown_features,
)
from custom_components.teams_ha_link.notify import AppNotify
from custom_components.teams_ha_link.sensor import AppSensor
from custom_components.teams_ha_link.switch import AppSwitch
from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .conftest import DEVICE_ID, INFO_TOPIC, RELEASES_URL, TITLE, info_payload, release

BASE = f"teamshalink/{DEVICE_ID}"
ALL_KEYS = [e.key for e in APP_ENTITIES]


def _entity_id(hass: HomeAssistant, platform: str, key: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"teams_ha_link_{DEVICE_ID}_{key}"
    )


@pytest.fixture
def owned_entry() -> MockConfigEntry:
    """Return a PC entry whose entities this integration owns."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=TITLE,
        unique_id=DEVICE_ID,
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_PC,
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_OWNS_ENTITIES: True,
        },
    )


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    features: list[str] | None = None,
) -> None:
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if features is not None:
        async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=features))
        await hass.async_block_till_done()


def _fire(hass: HomeAssistant, topic: str, payload: str | bytes) -> None:
    async_fire_mqtt_message(hass, f"{BASE}/{topic}", payload)


async def test_not_owned_creates_no_app_entities(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """Without the flag (every PC until it is migrated) nothing changes."""
    await _setup(hass, pc_entry, aioclient_mock, ALL_KEYS)
    entities = er.async_entries_for_config_entry(er.async_get(hass), pc_entry.entry_id)
    assert [e.domain for e in entities] == ["update"]


async def test_owned_creates_every_listed_entity(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    await _setup(
        hass,
        owned_entry,
        aioclient_mock,
        [*ALL_KEYS, "managed_settings", "some_future_sensor"],
    )
    ent_reg = er.async_get(hass)
    entities = er.async_entries_for_config_entry(ent_reg, owned_entry.entry_id)
    # 23 app entities plus the update entity; the unknown key is skipped.
    assert len(entities) == len(APP_ENTITIES) + 1
    (companion,) = dr.async_get(hass).async_get_devices(
        identifiers={(DOMAIN, DEVICE_ID)}
    )
    assert {e.device_id for e in entities} == {companion.id}

    minutes = ent_reg.async_get(_entity_id(hass, "sensor", "meeting_minutes_today"))
    state = hass.states.get(minutes.entity_id)
    # Unavailable until the app says it is online.
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes["unit_of_measurement"] == "min"
    assert state.attributes["device_class"] == "duration"
    assert state.attributes["state_class"] == "total_increasing"
    health = ent_reg.async_get(_entity_id(hass, "sensor", "teams_log_health"))
    assert health.entity_category == "diagnostic"
    assert hass.states.get(health.entity_id).attributes["options"] == [
        "ok",
        "stale",
        "unknown_format",
        "not_found",
    ]


async def test_entities_follow_the_info_message(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    """Created when listed, kept when the info is cleared or shorter."""
    await _setup(hass, owned_entry, aioclient_mock)
    assert _entity_id(hass, "binary_sensor", "in_meeting") is None
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=["in_meeting"]))
    await hass.async_block_till_done()
    assert _entity_id(hass, "binary_sensor", "in_meeting") is not None
    async_fire_mqtt_message(hass, INFO_TOPIC, "")
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=["video_on"]))
    await hass.async_block_till_done()
    assert _entity_id(hass, "binary_sensor", "in_meeting") is not None
    assert _entity_id(hass, "binary_sensor", "video_on") is not None


async def test_states_and_availability(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    await _setup(hass, owned_entry, aioclient_mock, ALL_KEYS)
    in_meeting = _entity_id(hass, "binary_sensor", "in_meeting")
    minutes = _entity_id(hass, "sensor", "meeting_minutes_today")
    presence = _entity_id(hass, "sensor", "presence")
    last_valid = _entity_id(hass, "sensor", "teams_log_last_valid")
    since = _entity_id(hass, "sensor", "minutes_since_last_meeting")

    _fire(hass, "availability", "online")
    _fire(hass, "in_meeting/state", "ON")
    _fire(hass, "meeting_minutes_today/state", "42")
    _fire(hass, "presence/state", "in_a_meeting")
    _fire(hass, "teams_log_last_valid/state", "2030-01-07T09:02:13Z")
    _fire(hass, "minutes_since_last_meeting/state", "None")
    _fire(
        hass,
        "meeting_minutes_today/attributes",
        json.dumps({"history": [{"date": "2030-01-07", "minutes": 42, "meetings": 2}]}),
    )
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_ON
    assert hass.states.get(minutes).state == "42"
    assert hass.states.get(minutes).attributes["history"] == [
        {"date": "2030-01-07", "minutes": 42, "meetings": 2}
    ]
    # The recorder skips the history; the state and its unit and state class stay.
    state_info = hass.states.get(minutes).state_info
    assert state_info is not None
    assert "history" in state_info["unrecorded_attributes"]
    assert "unit_of_measurement" not in state_info["unrecorded_attributes"]
    assert "state_class" not in state_info["unrecorded_attributes"]
    assert hass.states.get(presence).state == "in_a_meeting"
    assert hass.states.get(last_valid).state == "2030-01-07T09:02:13+00:00"
    assert hass.states.get(since).state == STATE_UNKNOWN

    # Anything unexpected is unknown, never an error.
    _fire(hass, "in_meeting/state", "maybe")
    _fire(hass, "meeting_minutes_today/state", "-1")
    _fire(hass, "presence/state", "on_the_moon")
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_UNKNOWN
    assert hass.states.get(minutes).state == STATE_UNKNOWN
    assert hass.states.get(presence).state == STATE_UNKNOWN

    # An odd availability payload changes nothing; offline makes it unavailable.
    _fire(hass, "availability", "sleeping")
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_UNKNOWN
    _fire(hass, "availability", "offline")
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_UNAVAILABLE


async def test_audio_output_and_its_device_name(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    """App #4: the kind as an enum state, the device name as an attribute."""
    await _setup(hass, owned_entry, aioclient_mock, ["in_meeting"])
    # An app without the sensor gets none.
    assert _entity_id(hass, "sensor", "audio_output") is None
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(features=["in_meeting", "audio_output"])
    )
    await hass.async_block_till_done()
    audio = _entity_id(hass, "sensor", "audio_output")
    assert audio is not None
    state = hass.states.get(audio)
    assert state.attributes["options"] == ["headset", "speakers", "other", "unknown"]
    assert state.attributes["device_class"] == "enum"

    _fire(hass, "availability", "online")
    _fire(hass, "audio_output/state", "speakers")
    _fire(hass, "audio_output/attributes", '{"device_name": "Speakers (Realtek)"}')
    await hass.async_block_till_done()
    state = hass.states.get(audio)
    assert state.state == "speakers"
    assert state.attributes["device_name"] == "Speakers (Realtek)"

    # The name is off in the app (the default): null.
    _fire(hass, "audio_output/state", "headset")
    _fire(hass, "audio_output/attributes", '{"device_name": null}')
    await hass.async_block_till_done()
    state = hass.states.get(audio)
    assert state.state == "headset"
    assert state.attributes["device_name"] is None

    # A state a newer app might add, or an unreadable attributes payload: unknown/none.
    _fire(hass, "audio_output/state", "bone_conduction")
    _fire(hass, "audio_output/attributes", "not json")
    await hass.async_block_till_done()
    state = hass.states.get(audio)
    assert state.state == STATE_UNKNOWN
    assert "device_name" not in state.attributes


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            b'{"device_name": "Headset (Jabra Evolve2 65)"}',
            "Headset (Jabra Evolve2 65)",
        ),
        (b'{"device_name": null, "future": 1}', None),
        (b'{"device_name": 42}', None),
        (b'{"device_name": ""}', None),
        (b'{"device_name": " padded"}', None),
        (b'{"device_name": "Ear\\u202ebuds"}', None),
        (b'{"device_name": "line\\nbreak"}', None),
        # Lone surrogates, which only a JSON escape can bring in (the app never sends one).
        (b'{"device_name": "Head\\ud800set"}', None),
        (b'{"device_name": "Head\\udfffset"}', None),
        # White space the app makes one plain space: no-break, line and paragraph
        # separators, two spaces.
        (b'{"device_name": "Head\\u00a0set"}', None),
        (b'{"device_name": "Head\\u2028set"}', None),
        (b'{"device_name": "Head\\u2029set"}', None),
        (b'{"device_name": "Head  set"}', None),
        # A real surrogate pair (one character outside the BMP) is fine.
        (b'{"device_name": "Headset \\ud83c\\udfa7"}', "Headset \U0001f3a7"),
        (b'{"device_name": "' + b"x" * 65 + b'"}', None),
        (b'{"device_name": "' + "é".encode() * 64 + b'"}', "é" * 64),
    ],
)
def test_parse_audio_attributes(payload: bytes, expected: str | None) -> None:
    assert parse_audio_attributes(payload) == {"device_name": expected}


@pytest.mark.parametrize(
    "payload", [b"", b"[]", b"null", b"{", b"x" * (MAX_ATTRIBUTES_PAYLOAD + 1)]
)
def test_parse_audio_attributes_refuses(payload: bytes) -> None:
    assert parse_audio_attributes(payload) is None


async def test_idle_minutes(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    """App #5: minutes since the last input; only for an app that lists it, and
    unavailable while the user turned it off in the app (the key left `info`)."""
    await _setup(hass, owned_entry, aioclient_mock, ["in_meeting"])
    # An app without the sensor (older, or with it turned off) gets none.
    assert _entity_id(hass, "sensor", "idle_minutes") is None
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(features=["in_meeting", "idle_minutes"])
    )
    await hass.async_block_till_done()
    idle = _entity_id(hass, "sensor", "idle_minutes")
    assert idle is not None
    state = hass.states.get(idle)
    assert state.attributes["device_class"] == "duration"
    assert state.attributes["state_class"] == "measurement"
    assert state.attributes["unit_of_measurement"] == "min"
    assert state.attributes["friendly_name"].endswith("Idle minutes")

    _fire(hass, "availability", "online")
    _fire(hass, "idle_minutes/state", "12")
    await hass.async_block_till_done()
    assert hass.states.get(idle).state == "12"
    # Unreadable on the PC, or nonsense: unknown, never the old value.
    for payload in ("None", "-1", "1.5", f"{MAX_IDLE_MINUTES + 1}"):
        _fire(hass, "idle_minutes/state", "3")
        _fire(hass, "idle_minutes/state", payload)
        await hass.async_block_till_done()
        assert hass.states.get(idle).state == STATE_UNKNOWN, payload

    # The user turns the sensor off in the app: the key leaves `info`.
    _fire(hass, "idle_minutes/state", "4")
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=["in_meeting"]))
    await hass.async_block_till_done()
    assert hass.states.get(idle).state == STATE_UNAVAILABLE
    # A cleared `info` (unknown) does not count as turned off: the entity is available
    # again and shows what its state topic says. In practice the app clears `info` only
    # together with its state (Remove app data, a new device id), so that is unknown.
    async_fire_mqtt_message(hass, INFO_TOPIC, b"")
    await hass.async_block_till_done()
    assert hass.states.get(idle).state == "4"
    _fire(hass, "idle_minutes/state", b"")
    await hass.async_block_till_done()
    assert hass.states.get(idle).state == STATE_UNKNOWN
    _fire(hass, "idle_minutes/state", "4")
    # On again.
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(features=["in_meeting", "idle_minutes"])
    )
    await hass.async_block_till_done()
    assert hass.states.get(idle).state == "4"
    # Other entities do not care whether `info` lists them.
    in_meeting = _entity_id(hass, "binary_sensor", "in_meeting")
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=["idle_minutes"]))
    _fire(hass, "in_meeting/state", "ON")
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_ON


async def test_displays_and_power(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    """App #6: only for an app that lists them; what the PC cannot read is unknown."""
    await _setup(hass, owned_entry, aioclient_mock, ["in_meeting"])
    keys = {
        "display_count": "sensor",
        "docked": "binary_sensor",
        "on_ac_power": "binary_sensor",
    }
    for key, platform in keys.items():
        assert _entity_id(hass, platform, key) is None
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(features=["in_meeting", *keys])
    )
    await hass.async_block_till_done()
    ids = {key: _entity_id(hass, platform, key) for key, platform in keys.items()}

    def states() -> list[str]:
        return [hass.states.get(ids[key]).state for key in keys]

    async def fire(*payloads: str) -> None:
        for key, payload in zip(keys, payloads, strict=True):
            _fire(hass, f"{key}/state", payload)
        await hass.async_block_till_done()

    power = hass.states.get(ids["on_ac_power"]).attributes
    assert power["device_class"] == "plug"
    count = hass.states.get(ids["display_count"]).attributes
    assert count["state_class"] == "measurement"
    assert "unit_of_measurement" not in count

    _fire(hass, "availability", "online")
    await fire("2", "ON", "ON")
    assert states() == ["2", "on", "on"]
    # A PC without a display is a real 0.
    await fire("0", "OFF", "OFF")
    assert states() == ["0", "off", "off"]
    await fire("None", "None", "None")
    assert states() == [STATE_UNKNOWN] * 3
    await fire("2", "ON", "ON")
    await fire(str(MAX_DISPLAYS + 1), "yes", "1")
    assert states() == [STATE_UNKNOWN] * 3


async def test_screen_sharing(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    """App #3: you share your screen in Teams; only for an app that lists it, and
    unavailable while the user turned the detection off in the app."""
    await _setup(hass, owned_entry, aioclient_mock, ["in_meeting"])
    assert _entity_id(hass, "binary_sensor", "screen_sharing") is None
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(features=["in_meeting", "screen_sharing"])
    )
    await hass.async_block_till_done()
    sharing = _entity_id(hass, "binary_sensor", "screen_sharing")
    assert sharing is not None
    state = hass.states.get(sharing)
    assert "device_class" not in state.attributes
    assert state.attributes["friendly_name"].endswith("Screen sharing")

    _fire(hass, "availability", "online")
    _fire(hass, "screen_sharing/state", "ON")
    await hass.async_block_till_done()
    assert hass.states.get(sharing).state == STATE_ON
    _fire(hass, "screen_sharing/state", "OFF")
    await hass.async_block_till_done()
    assert hass.states.get(sharing).state == STATE_OFF
    # The app cannot read the Teams window: unknown, never off.
    _fire(hass, "screen_sharing/state", "None")
    await hass.async_block_till_done()
    assert hass.states.get(sharing).state == STATE_UNKNOWN

    # Turned off in the app: the key leaves `info` and the state is cleared.
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=["in_meeting"]))
    _fire(hass, "screen_sharing/state", b"")
    await hass.async_block_till_done()
    assert hass.states.get(sharing).state == STATE_UNAVAILABLE
    # On again.
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(features=["in_meeting", "screen_sharing"])
    )
    _fire(hass, "screen_sharing/state", "ON")
    await hass.async_block_till_done()
    assert hass.states.get(sharing).state == STATE_ON


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b"0", 0),
        (b"17", 17),
        (str(MAX_IDLE_MINUTES).encode(), MAX_IDLE_MINUTES),
        (str(MAX_IDLE_MINUTES + 1).encode(), None),
        (b"None", None),
        (b"", None),
        (b"-1", None),
        (b"+1", None),
        (b"1.0", None),
        (b" 1", None),
        (b"1\n", None),
        (b"1e3", None),
        (b"\xd9\xa1", None),  # Arabic-Indic digit one
        (b"9" * 17, None),
    ],
)
def test_parse_idle_minutes(payload: bytes, expected: int | None) -> None:
    assert parse_bounded_number(payload, MAX_IDLE_MINUTES) == expected


def test_idle_minutes_bound() -> None:
    """The largest whole number of minutes in a 32-bit millisecond tick count."""
    assert MAX_IDLE_MINUTES == 71581
    assert parse_bounded_number(b"123456", None) == 123456


async def test_switch_and_notify_publish_commands(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    await _setup(hass, owned_entry, aioclient_mock, ["system_mic_muted", "toast"])
    _fire(hass, "availability", "online")
    _fire(hass, "system_mic_muted/state", "OFF")
    await hass.async_block_till_done()
    switch = _entity_id(hass, "switch", "system_mic_muted")
    assert hass.states.get(switch).state == STATE_OFF

    await hass.services.async_call(
        "switch", "turn_on", {ATTR_ENTITY_ID: switch}, blocking=True
    )
    mqtt_mock.async_publish.assert_called_with(
        f"{BASE}/system_mic_muted/set", "ON", 0, False, message_expiry_interval=None
    )
    # Not optimistic: the state comes from the app.
    assert hass.states.get(switch).state == STATE_OFF
    await hass.services.async_call(
        "switch", "turn_off", {ATTR_ENTITY_ID: switch}, blocking=True
    )
    mqtt_mock.async_publish.assert_called_with(
        f"{BASE}/system_mic_muted/set", "OFF", 0, False, message_expiry_interval=None
    )

    notify = _entity_id(hass, "notify", "toast")
    await hass.services.async_call(
        "notify",
        "send_message",
        {ATTR_ENTITY_ID: notify, "message": "Doorbell", "title": "Home"},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_called_with(
        f"{BASE}/toast/send",
        json.dumps({"message": "Doorbell", "title": "Home"}),
        0,
        False,
        message_expiry_interval=None,
    )


async def test_unload_removes_the_app_entities(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    await _setup(hass, owned_entry, aioclient_mock, ["in_meeting", "toast"])
    in_meeting = _entity_id(hass, "binary_sensor", "in_meeting")
    assert await hass.config_entries.async_unload(owned_entry.entry_id)
    await hass.async_block_till_done()
    assert owned_entry.state is ConfigEntryState.NOT_LOADED
    assert hass.states.get(in_meeting).state == STATE_UNAVAILABLE


async def test_unloaded_entities_ignore_messages(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    """After unload the subscriptions are gone: a message changes nothing."""
    await _setup(hass, owned_entry, aioclient_mock, ["in_meeting"])
    in_meeting = _entity_id(hass, "binary_sensor", "in_meeting")
    assert await hass.config_entries.async_unload(owned_entry.entry_id)
    await hass.async_block_till_done()
    _fire(hass, "availability", "online")
    _fire(hass, "in_meeting/state", "ON")
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_UNAVAILABLE


async def test_availability_follows_the_broker_connection(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    """Broker gone: unavailable. Broker back: the app's availability counts again."""
    await _setup(hass, owned_entry, aioclient_mock, ["in_meeting"])
    in_meeting = _entity_id(hass, "binary_sensor", "in_meeting")
    _fire(hass, "availability", "online")
    _fire(hass, "in_meeting/state", "ON")
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_ON

    mqtt_mock.connected = False
    async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, False)
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_UNAVAILABLE

    mqtt_mock.connected = True
    async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, True)
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_ON

    # Back, but the app went offline meanwhile: that still wins.
    _fire(hass, "availability", "offline")
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_UNAVAILABLE


async def test_empty_availability_payload_is_unavailable(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    """A cleared retained availability means the app is gone, not still online."""
    await _setup(hass, owned_entry, aioclient_mock, ["in_meeting"])
    in_meeting = _entity_id(hass, "binary_sensor", "in_meeting")
    _fire(hass, "availability", "")
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_UNAVAILABLE
    _fire(hass, "availability", "online")
    _fire(hass, "in_meeting/state", "OFF")
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_OFF
    _fire(hass, "availability", "")
    await hass.async_block_till_done()
    assert hass.states.get(in_meeting).state == STATE_UNAVAILABLE


async def test_registered_entities_exist_without_info(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
) -> None:
    """After a restart the entities exist before the retained info arrives."""
    owned_entry.add_to_hass(hass)
    ent_reg = er.async_get(hass)
    for platform, key in (("sensor", "presence"), ("switch", "system_mic_muted")):
        ent_reg.async_get_or_create(
            platform,
            DOMAIN,
            f"teams_ha_link_{DEVICE_ID}_{key}",
            config_entry=owned_entry,
        )
    # Not ours: another PC, and a key this version does not know.
    ent_reg.async_get_or_create(
        "sensor", DOMAIN, "teams_ha_link_other-pc_presence", config_entry=owned_entry
    )
    ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        f"teams_ha_link_{DEVICE_ID}_some_future_sensor",
        config_entry=owned_entry,
    )
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    assert await hass.config_entries.async_setup(owned_entry.entry_id)
    await hass.async_block_till_done()

    presence = _entity_id(hass, "sensor", "presence")
    switch = _entity_id(hass, "switch", "system_mic_muted")
    assert hass.states.get(presence).state == STATE_UNAVAILABLE
    assert hass.states.get(switch).state == STATE_UNAVAILABLE
    _fire(hass, "availability", "online")
    _fire(hass, "presence/state", "busy")
    await hass.async_block_till_done()
    assert hass.states.get(presence).state == "busy"

    # The info lists them again: no duplicates.
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(features=["presence", "system_mic_muted"])
    )
    await hass.async_block_till_done()
    assert sorted(
        e.unique_id
        for e in er.async_entries_for_config_entry(ent_reg, owned_entry.entry_id)
        if e.domain in ("sensor", "switch") and hass.states.get(e.entity_id)
    ) == [
        f"teams_ha_link_{DEVICE_ID}_presence",
        f"teams_ha_link_{DEVICE_ID}_system_mic_muted",
    ]


async def test_unknown_feature_is_logged_once(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="custom_components.teams_ha_link")
    await _setup(hass, owned_entry, aioclient_mock, ["in_meeting", "future_thing"])
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(features=["in_meeting", "future_thing"])
    )
    await hass.async_block_till_done()
    assert caplog.text.count("future_thing") == 1


@pytest.mark.parametrize("message", ["", "   ", "\n\t"])
async def test_empty_toast_is_refused(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    owned_entry: MockConfigEntry,
    message: str,
) -> None:
    await _setup(hass, owned_entry, aioclient_mock, ["toast"])
    _fire(hass, "availability", "online")
    await hass.async_block_till_done()
    mqtt_mock.async_publish.reset_mock()
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "notify",
            "send_message",
            {ATTR_ENTITY_ID: _entity_id(hass, "notify", "toast"), "message": message},
            blocking=True,
        )
    mqtt_mock.async_publish.assert_not_called()


# The app's discovery table, copied literally from `app/src/core/discovery.rs` of
# mhoogenbosch/teams-ha-link at commit faa07f6 (main, 21-12-2026), plus `audio_output`
# from app PR #106 (#4), `idle_minutes` from app PR #108 (#5) and `screen_sharing` from
# app PR #109 (#3), and `display_count`, `docked` and `on_ac_power` (#6): ENTITIES, the helpers bs/minutes/count, enum_options and
# config_payload. Columns: platform, icon,
# device_class, state_class, unit, entity_category, options (in order), json_attributes,
# command topic suffix. Update it together with the app.
_PRESENCE = [
    "available",
    "busy",
    "do_not_disturb",
    "away",
    "be_right_back",
    "in_a_meeting",
    "in_a_call",
    "presenting",
    "offline",
    "unknown",
]
_LOG_HEALTH = ["ok", "stale", "unknown_format", "not_found"]
_AUDIO_OUTPUT = ["headset", "speakers", "other", "unknown"]
_TI, _M = "total_increasing", "measurement"
_DIAG = "diagnostic"
_T, _C = "mdi:timer-outline", "mdi:counter"
APP_DISCOVERY = {
    "teams_running": (
        "binary_sensor",
        "mdi:microsoft-teams",
        "running",
        None,
        None,
        None,
        None,
        False,
        None,
    ),
    "in_meeting": (
        "binary_sensor",
        "mdi:account-group",
        None,
        None,
        None,
        None,
        None,
        False,
        None,
    ),
    "teams_mic_muted": (
        "binary_sensor",
        "mdi:microphone-off",
        None,
        None,
        None,
        None,
        None,
        False,
        None,
    ),
    "video_on": (
        "binary_sensor",
        "mdi:video",
        None,
        None,
        None,
        None,
        None,
        False,
        None,
    ),
    "mic_in_use": (
        "binary_sensor",
        "mdi:microphone",
        None,
        None,
        None,
        None,
        None,
        False,
        None,
    ),
    "camera_in_use": (
        "binary_sensor",
        "mdi:webcam",
        None,
        None,
        None,
        None,
        None,
        False,
        None,
    ),
    "session_locked": (
        "binary_sensor",
        "mdi:monitor-lock",
        None,
        None,
        None,
        None,
        None,
        False,
        None,
    ),
    "screen_sharing": (
        "binary_sensor",
        "mdi:monitor-share",
        None,
        None,
        None,
        None,
        None,
        False,
        None,
    ),
    "on_ac_power": (
        "binary_sensor",
        "mdi:power-plug",
        "plug",
        None,
        None,
        None,
        None,
        False,
        None,
    ),
    "docked": (
        "binary_sensor",
        "mdi:monitor",
        None,
        None,
        None,
        None,
        None,
        False,
        None,
    ),
    "presence": (
        "sensor",
        "mdi:account-circle",
        "enum",
        None,
        None,
        None,
        _PRESENCE,
        False,
        None,
    ),
    "meeting_minutes_today": (
        "sensor",
        _T,
        "duration",
        _TI,
        "min",
        None,
        None,
        True,
        None,
    ),
    "meeting_minutes_week": (
        "sensor",
        _T,
        "duration",
        _TI,
        "min",
        None,
        None,
        False,
        None,
    ),
    "meeting_minutes_yesterday": (
        "sensor",
        _T,
        "duration",
        None,
        "min",
        None,
        None,
        False,
        None,
    ),
    "meeting_minutes_last_week": (
        "sensor",
        _T,
        "duration",
        None,
        "min",
        None,
        None,
        False,
        None,
    ),
    "meeting_minutes_total": (
        "sensor",
        _T,
        "duration",
        _TI,
        "min",
        None,
        None,
        False,
        None,
    ),
    "meetings_today": ("sensor", _C, None, _TI, None, None, None, False, None),
    "meetings_week": ("sensor", _C, None, _TI, None, None, None, False, None),
    "meetings_last_week": ("sensor", _C, None, None, None, None, None, False, None),
    "meetings_total": ("sensor", _C, None, _TI, None, None, None, False, None),
    "current_meeting_minutes": (
        "sensor",
        _T,
        "duration",
        _M,
        "min",
        None,
        None,
        False,
        None,
    ),
    "minutes_since_last_meeting": (
        "sensor",
        "mdi:timer-sand",
        "duration",
        _M,
        "min",
        None,
        None,
        False,
        None,
    ),
    "audio_output": (
        "sensor",
        "mdi:headset",
        "enum",
        None,
        None,
        None,
        _AUDIO_OUTPUT,
        True,
        None,
    ),
    "idle_minutes": (
        "sensor",
        "mdi:account-clock-outline",
        "duration",
        _M,
        "min",
        None,
        None,
        False,
        None,
    ),
    "display_count": (
        "sensor",
        "mdi:monitor-multiple",
        None,
        _M,
        None,
        None,
        None,
        False,
        None,
    ),
    "teams_log_health": (
        "sensor",
        "mdi:file-document-check-outline",
        "enum",
        None,
        None,
        _DIAG,
        _LOG_HEALTH,
        False,
        None,
    ),
    "teams_log_last_valid": (
        "sensor",
        "mdi:file-clock-outline",
        "timestamp",
        None,
        None,
        _DIAG,
        None,
        False,
        None,
    ),
    "system_mic_muted": (
        "switch",
        "mdi:microphone-off",
        "switch",
        None,
        None,
        None,
        None,
        False,
        "system_mic_muted/set",
    ),
    "toast": (
        "notify",
        "mdi:message-badge",
        None,
        None,
        None,
        None,
        None,
        False,
        "toast/send",
    ),
}


def test_entity_table_matches_the_app() -> None:
    """Every field of every row equals the app's discovery config.

    Device class, state class and unit are what statistics continuity depends on; the
    rest keeps a migrated entity looking and working the same.
    """
    root = Path(__file__).parents[1] / "custom_components" / DOMAIN
    icons = json.loads((root / "icons.json").read_text(encoding="utf-8"))["entity"]
    assert [e.key for e in APP_ENTITIES] == list(APP_DISCOVERY)
    data = PcData(device_id=DEVICE_ID, releases=None)  # type: ignore[arg-type]
    classes = {
        "binary_sensor": AppBinarySensor,
        "sensor": AppSensor,
        "switch": AppSwitch,
        "notify": AppNotify,
    }
    for e in APP_ENTITIES:
        platform, icon, dc, sc, unit, category, options, attrs, command = APP_DISCOVERY[
            e.key
        ]
        assert str(e.platform) == platform, e.key
        assert icons[platform][e.key] == {"default": icon}, e.key
        # Check the entity as HA sees it, not only the table row.
        entity = classes[platform](data, e)
        assert entity.device_class == dc, e.key
        assert getattr(entity, "state_class", None) == sc, e.key
        assert getattr(entity, "native_unit_of_measurement", None) == unit, e.key
        assert entity.entity_category == category, e.key
        assert getattr(entity, "options", None) == options, e.key
        assert e.attributes is attrs, e.key
        assert entity._availability_topic == f"{BASE}/availability"
        assert entity._state_topic == f"{BASE}/{e.key}/state", e.key
        assert entity._attributes_topic == f"{BASE}/{e.key}/attributes", e.key
        assert getattr(entity, "_command_topic", None) == (
            f"{BASE}/{command}" if command else None
        ), e.key


def test_every_entity_has_a_name_and_an_icon() -> None:
    root = Path(__file__).parents[1] / "custom_components" / DOMAIN
    icons = json.loads((root / "icons.json").read_text(encoding="utf-8"))["entity"]
    for lang in ("en", "nl"):
        names = json.loads(
            (root / "translations" / f"{lang}.json").read_text(encoding="utf-8")
        )["entity"]
        for e in APP_ENTITIES:
            assert names[e.platform][e.key]["name"], (lang, e.key)
            if e.options:
                assert set(names[e.platform][e.key]["state"]) == set(e.options)
    for e in APP_ENTITIES:
        assert icons[e.platform][e.key]["default"].startswith("mdi:")


@pytest.mark.parametrize(
    ("payload", "expected"),
    [(b"ON", True), (b"OFF", False), (b"None", None), (b"on", None), (b"", None)],
)
def test_parse_on_off(payload: bytes, expected: bool | None) -> None:
    assert parse_on_off(payload) is expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b"0", 0),
        (b"1440", 1440),
        (b"None", None),
        (b"-3", None),
        (b"1.5", None),
        (b" 7", None),
        (b"\xff", None),
        (b"9" * 17, None),
        (str(2**53 + 1).encode(), None),
    ],
)
def test_parse_number(payload: bytes, expected: int | None) -> None:
    assert parse_number(payload) == expected


def test_parse_enum_and_timestamp() -> None:
    assert parse_enum(b"ok", ("ok", "stale")) == "ok"
    assert parse_enum(b"OK", ("ok", "stale")) is None
    assert parse_timestamp(b"2030-01-07T09:02:13.123Z") is not None
    assert parse_timestamp(b"2030-01-07T09:02:13") is None  # no time zone
    assert parse_timestamp(b"None") is None
    assert parse_timestamp(b"yesterday") is None


@pytest.mark.parametrize(
    "payload",
    [
        b"[]",
        b"{}",
        b'{"history": [{"date": "2030-01-07", "minutes": true, "meetings": 1}]}',
        b'{"history": [{"date": "7 jan", "minutes": 1, "meetings": 1}]}',
        b'{"history": [{"date": "2030-01-07", "minutes": 1}]}',
        b'{"history": [{"date": "2030-01-07", "minutes": -1, "meetings": 1}]}',
        b"x" * (MAX_ATTRIBUTES_PAYLOAD + 1),
    ],
)
def test_parse_history_refuses(payload: bytes) -> None:
    assert parse_history(payload) is None


def test_toast_payload_stays_within_the_limit() -> None:
    payload = toast_payload("é" * 5000, "t" * 500, 2048)
    data = json.loads(payload)
    assert len(payload.encode("utf-8")) <= 2048
    assert len(data["title"]) == 120
    assert json.loads(toast_payload("hi", None, 2048)) == {"message": "hi"}


def test_unknown_features() -> None:
    assert unknown_features(("in_meeting", "managed_settings", "new_thing")) == [
        "new_thing"
    ]
    # Capabilities are no entities, and not unknown either (#37 review K1).
    assert unknown_features(("update_install", "toast_rich", "meeting")) == []


def test_every_capability_of_the_app_is_known() -> None:
    """An unlisted capability counts as an unknown entity and blocks the migration.

    The app's own list, `CAPABILITIES` and `CAP_UPDATE_INSTALL` in `core/discovery.rs`.
    """
    app_capabilities = (
        "stats_hourly",
        "toast_rich",
        "managed_settings",
        "ha_discovery_setting",
        "meeting",
        "popup_image",
        "popup_actions",
        "popup_refresh",
        "update_install",
    )
    assert unknown_features(app_capabilities) == []


def test_parse_history_ignores_unknown_keys() -> None:
    """A newer app may add fields; the known ones still count."""
    payload = json.dumps(
        {
            "history": [
                {"date": "2030-01-07", "minutes": 5, "meetings": 1, "calls": 3}
            ],
            "version": 2,
        }
    ).encode()
    assert parse_history(payload) == {
        "history": [{"date": "2030-01-07", "minutes": 5, "meetings": 1}]
    }


def test_toast_payload_replaces_lone_surrogates() -> None:
    payload = toast_payload("a\ud800b", "t\udfff", 2048)
    assert json.loads(payload) == {"message": "a?b", "title": "t?"}
