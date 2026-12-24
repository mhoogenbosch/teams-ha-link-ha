"""The update entity asks the app to look for an update now (#94, `update_install`)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MqttMockHAClient

from custom_components.teams_ha_link import install as install_module
from custom_components.teams_ha_link.install import (
    FINAL_ANSWER,
    FIRST_ANSWER,
    InstallResult,
    install_payload,
    parse_result,
)
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.const import ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.util.dt import utcnow

from .conftest import DEVICE_ID, INFO_TOPIC, RELEASES_URL, info_payload, release

UPDATE_ENTITY = "update.teams_ha_link_my_pc_companion_app"
BASE = f"teamshalink/{DEVICE_ID}"
INSTALL_TOPIC = f"{BASE}/update/install"
RESULT_TOPIC = f"{BASE}/update/result"
FEATURES = ["in_meeting", "toast_rich", "update_install"]
ID = "0123456789abcdef0123456789abcdef"


# --- Pure helpers ----------------------------------------------------------------------


def test_payload_is_the_id_only() -> None:
    assert json.loads(install_payload(ID)) == {"id": ID}


def test_parse_result() -> None:
    def p(data: Any) -> InstallResult | None:
        return parse_result(json.dumps(data).encode())

    assert p({"id": ID, "result": "waiting", "reason": None, "version": "0.3.0"}) == (
        InstallResult(ID, "waiting", None, "0.3.0")
    )
    refused = p({"id": ID, "result": "refused", "reason": "busy", "version": None})
    assert refused is not None
    assert refused.status == "busy"
    # Missing optional fields are fine; a word a newer app adds still arrives.
    assert p({"id": ID, "result": "something_new"}) == InstallResult(
        ID, "something_new"
    )
    # A version that is not a plain version number is dropped, not the answer.
    assert p({"id": ID, "result": "asked", "version": "0.3.0 [x](y)"}) == (
        InstallResult(ID, "asked")
    )
    for bad in (
        {"id": "other-id", "result": "waiting"},
        {"id": ID, "result": "Waiting"},
        {"id": ID, "result": "waiting<script>"},
        {"id": ID, "result": 1},
        {"id": ID},
        {"id": ID, "result": "refused", "reason": "a b"},
        {"id": ID, "result": "refused", "reason": 5},
        [ID, "waiting"],
        "waiting",
        None,
    ):
        assert p(bad) is None, bad
    assert parse_result(b"") is None
    assert parse_result(b"\xff") is None
    assert parse_result(b"[" * 5000) is None
    assert parse_result(b'{"id":"' + b"a" * 2000 + b'"}') is None


# --- The update entity -----------------------------------------------------------------


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    features: list[str] | None = FEATURES,
) -> None:
    aioclient_mock.get(RELEASES_URL, json=[release("v0.3.0")])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if features is not None:
        async_fire_mqtt_message(
            hass, INFO_TOPIC, info_payload(version="0.2.3", features=features)
        )
        await hass.async_block_till_done()


def _install(hass: HomeAssistant) -> asyncio.Task:
    return hass.async_create_task(
        hass.services.async_call(
            "update", "install", {"entity_id": UPDATE_ENTITY}, blocking=True
        )
    )


def _requests(mqtt_mock: MqttMockHAClient) -> list[Any]:
    return [
        c for c in mqtt_mock.async_publish.call_args_list if c.args[0] == INSTALL_TOPIC
    ]


async def _wait_request(mqtt_mock: MqttMockHAClient, count: int = 1) -> str:
    for _ in range(200):
        if len(calls := _requests(mqtt_mock)) >= count:
            return json.loads(calls[count - 1].args[1])["id"]
        await asyncio.sleep(0)
    raise AssertionError(f"expected {count} requests, got {len(_requests(mqtt_mock))}")


def _answer(
    hass: HomeAssistant,
    request_id: str,
    result: str,
    reason: str | None = None,
    version: str | None = None,
) -> None:
    async_fire_mqtt_message(
        hass,
        RESULT_TOPIC,
        json.dumps(
            {"id": request_id, "result": result, "reason": reason, "version": version}
        ),
    )


async def _settle() -> None:
    """Let callbacks run while a request waits (async_block_till_done would wait for it)."""
    for _ in range(20):
        await asyncio.sleep(0)


def _features(hass: HomeAssistant) -> int:
    return hass.states.get(UPDATE_ENTITY).attributes[ATTR_SUPPORTED_FEATURES]


async def test_install_only_with_the_capability(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock, ["in_meeting", "toast_rich"])
    assert _features(hass) == 0
    # Home Assistant itself refuses install on an entity without the feature.
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "update", "install", {"entity_id": UPDATE_ENTITY}, blocking=True
        )
    assert _requests(mqtt_mock) == []

    # The installed copy announces it: the entity gets Install (no progress).
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(version="0.2.3", features=FEATURES)
    )
    await hass.async_block_till_done()
    assert _features(hass) == UpdateEntityFeature.INSTALL

    # Gone again (e.g. a downloaded copy runs now): no Install.
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(version="0.2.3", features=["in_meeting"])
    )
    await hass.async_block_till_done()
    assert _features(hass) == 0


@pytest.mark.parametrize(
    ("result", "version"), [("waiting", "0.3.0"), ("asked", "0.3.0")]
)
async def test_install_request_and_answer(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    result: str,
    version: str,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    assert "install_result" not in hass.states.get(UPDATE_ENTITY).attributes
    task = _install(hass)
    request_id = await _wait_request(mqtt_mock)
    (call,) = _requests(mqtt_mock)
    # The id and nothing else; QoS 0 and never retained.
    assert json.loads(call.args[1]) == {"id": request_id}
    assert call.args[2:] == (0, False)
    await _settle()
    assert hass.states.get(UPDATE_ENTITY).attributes["in_progress"] is True

    # Answers for other requests are ignored.
    _answer(hass, "f" * 32, "failed")
    _answer(hass, request_id, "checking")
    await _settle()
    assert not task.done()
    assert hass.states.get(UPDATE_ENTITY).attributes["install_result"] == "checking"
    _answer(hass, request_id, result, version=version)
    await task
    await hass.async_block_till_done()
    state = hass.states.get(UPDATE_ENTITY)
    assert state.attributes["install_result"] == result
    assert state.attributes["in_progress"] is False
    # The app installs later (or the user does on the PC): the version follows from info.
    assert state.attributes["installed_version"] == "0.2.3"


@pytest.mark.parametrize(
    ("result", "reason", "key"),
    [
        ("up_to_date", None, "update_install_up_to_date"),
        ("failed", None, "update_install_failed"),
        ("disabled", None, "update_install_disabled"),
        ("refused", "busy", "update_install_busy"),
        ("refused", "rate_limited", "update_install_rate_limited"),
        ("refused", "not_available", "update_install_not_available"),
        ("refused", "version_refused", "update_install_version_refused"),
        ("refused", "new_reason", "update_install_other"),
        ("new_result", None, "update_install_other"),
    ],
)
async def test_refusals_are_clear_errors(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    result: str,
    reason: str | None,
    key: str,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    task = _install(hass)
    request_id = await _wait_request(mqtt_mock)
    _answer(hass, request_id, result, reason)
    with pytest.raises(HomeAssistantError) as err:
        await task
    assert err.value.translation_key == key
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE_ENTITY).attributes["install_result"] == (
        reason or result
    )


async def test_no_answer_and_a_late_answer(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    task = _install(hass)
    request_id = await _wait_request(mqtt_mock)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=FIRST_ANSWER + 1))
    with pytest.raises(HomeAssistantError) as err:
        await task
    assert err.value.translation_key == "update_install_no_answer"
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE_ENTITY).attributes["install_result"] == "no_answer"
    # The final answer after the deadline still shows what the app did; a late
    # `checking` does not.
    _answer(hass, request_id, "checking")
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE_ENTITY).attributes["install_result"] == "no_answer"
    _answer(hass, request_id, "waiting", version="0.3.0")
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE_ENTITY).attributes["install_result"] == "waiting"


async def test_checking_extends_the_deadline(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    task = _install(hass)
    request_id = await _wait_request(mqtt_mock)
    _answer(hass, request_id, "checking")
    await _settle()
    # The download and verification may take minutes.
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=FIRST_ANSWER + 5))
    await asyncio.sleep(0)
    assert not task.done()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=FINAL_ANSWER + 60))
    with pytest.raises(HomeAssistantError) as err:
        await task
    assert err.value.translation_key == "update_install_no_answer"


async def test_only_the_first_checking_extends_the_deadline(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """A repeated `checking` cannot keep a request waiting forever (#37 review K2)."""
    await _setup(hass, pc_entry, aioclient_mock)
    with patch.object(
        install_module, "async_call_later", wraps=install_module.async_call_later
    ) as later:
        task = _install(hass)
        request_id = await _wait_request(mqtt_mock)
        for _ in range(3):
            _answer(hass, request_id, "checking")
            await _settle()
        assert [c.args[1] for c in later.call_args_list] == [FIRST_ANSWER, FINAL_ANSWER]
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=FINAL_ANSWER + 60))
    with pytest.raises(HomeAssistantError) as err:
        await task
    assert err.value.translation_key == "update_install_no_answer"


async def test_install_without_the_capability_is_refused(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """The entity's own guard, for a call that gets past Home Assistant's feature check
    (e.g. the capability went away while the call was on its way) (#37 review K4)."""
    await _setup(hass, pc_entry, aioclient_mock, ["in_meeting", "toast_rich"])
    entity = hass.data[DATA_INSTANCES]["update"].get_entity(UPDATE_ENTITY)
    with pytest.raises(ServiceValidationError) as err:
        await entity.async_install(None, False)
    assert err.value.translation_key == "update_install_unsupported"
    assert _requests(mqtt_mock) == []


async def test_one_request_at_a_time(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    first = _install(hass)
    request_id = await _wait_request(mqtt_mock)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "update", "install", {"entity_id": UPDATE_ENTITY}, blocking=True
        )
    assert err.value.translation_key == "update_install_pending"
    assert len(_requests(mqtt_mock)) == 1
    _answer(hass, request_id, "asked", version="0.3.0")
    await first
    # Done: the next one goes out.
    second = _install(hass)
    second_id = await _wait_request(mqtt_mock, 2)
    assert second_id != request_id
    _answer(hass, second_id, "waiting", version="0.3.0")
    await second


@pytest.mark.parametrize(
    ("availability", "connected", "key", "validation"),
    [
        ("offline", True, "pc_offline", False),
        ("online", False, "mqtt_not_connected", False),
    ],
)
async def test_offline_pc_or_broker(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    availability: str,
    connected: bool,
    key: str,
    validation: bool,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    async_fire_mqtt_message(hass, f"{BASE}/availability", availability)
    await hass.async_block_till_done()
    with (
        patch(
            "custom_components.teams_ha_link.update.mqtt.is_connected",
            return_value=connected,
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            "update", "install", {"entity_id": UPDATE_ENTITY}, blocking=True
        )
    assert err.value.translation_key == key
    assert isinstance(err.value, ServiceValidationError) is validation
    assert _requests(mqtt_mock) == []


async def test_unload_ends_a_waiting_request(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    task = _install(hass)
    await _wait_request(mqtt_mock)
    installs = pc_entry.runtime_data.installs
    assert installs.pending
    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    with pytest.raises(HomeAssistantError) as err:
        await task
    assert err.value.translation_key == "update_install_no_answer"
    assert not installs.pending
    # Nothing fires later.
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=FINAL_ANSWER + 60))
    await hass.async_block_till_done()
