"""The app entities this integration owns (#23, part A)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import MqttMockHAClient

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
    parse_enum,
    parse_history,
    parse_number,
    parse_on_off,
    parse_timestamp,
    toast_payload,
    unknown_features,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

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


def test_entity_table_matches_the_app() -> None:
    """Unit and state class are what statistics continuity depends on."""
    by_key = {e.key: e for e in APP_ENTITIES}
    assert len(by_key) == 23
    for key in (
        "meeting_minutes_today",
        "meeting_minutes_week",
        "meeting_minutes_total",
    ):
        assert (by_key[key].unit, by_key[key].state_class) == (
            "min",
            "total_increasing",
        )
    for key in ("meeting_minutes_yesterday", "meeting_minutes_last_week"):
        assert (by_key[key].unit, by_key[key].state_class) == ("min", None)
    for key in ("meetings_today", "meetings_week", "meetings_total"):
        assert (by_key[key].unit, by_key[key].state_class) == (None, "total_increasing")
    assert by_key["meetings_last_week"].state_class is None
    for key in ("current_meeting_minutes", "minutes_since_last_meeting"):
        assert (by_key[key].unit, by_key[key].state_class) == ("min", "measurement")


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
        b'{"history": [], "extra": 1}',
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
