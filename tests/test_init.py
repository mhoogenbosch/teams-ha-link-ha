"""Tests for setting up a PC: device, update entity and repairs."""

from __future__ import annotations

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MqttMockHAClient

from custom_components.teams_ha_link.const import DOMAIN
from custom_components.teams_ha_link.seen import async_seen_infos
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from .conftest import DEVICE_ID, INFO_TOPIC, RELEASES_URL, TITLE, info_payload, release
from .helpers import add_mqtt_device

UPDATE_ENTITY = "update.teams_ha_link_my_pc_companion_app"
OUTDATED = f"app_outdated_{DEVICE_ID}"
PROTOCOL = f"unsupported_protocol_{DEVICE_ID}"


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    latest: str = "v0.1.0",
) -> None:
    aioclient_mock.get(RELEASES_URL, json=[release(latest)])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_companion_device_linked_to_mqtt_device(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    mqtt_device = add_mqtt_device(hass)
    await _setup(hass, pc_entry, aioclient_mock)
    assert pc_entry.state is ConfigEntryState.LOADED

    dev_reg = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(dev_reg, pc_entry.entry_id)
    assert len(devices) == 1
    companion = devices[0]
    assert companion.id != mqtt_device.id
    assert companion.identifiers == {(DOMAIN, DEVICE_ID)}
    assert companion.via_device_id == mqtt_device.id
    assert companion.name == f"{TITLE} companion"

    # The MQTT device is left exactly as MQTT Discovery made it.
    assert dev_reg.async_get(mqtt_device.id) == mqtt_device
    assert er.async_get(hass).async_get(UPDATE_ENTITY).device_id == companion.id


async def test_links_mqtt_device_that_appears_later(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    dev_reg = dr.async_get(hass)
    companion = dr.async_entries_for_config_entry(dev_reg, pc_entry.entry_id)[0]
    assert companion.via_device_id is None

    mqtt_device = add_mqtt_device(hass)
    await hass.async_block_till_done()
    assert dev_reg.async_get(companion.id).via_device_id == mqtt_device.id


async def test_relinks_mqtt_device_that_is_recreated(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """L5: the via link follows the MQTT device even if it existed at setup."""
    first = add_mqtt_device(hass)
    await _setup(hass, pc_entry, aioclient_mock)
    dev_reg = dr.async_get(hass)
    companion = dr.async_entries_for_config_entry(dev_reg, pc_entry.entry_id)[0]
    assert companion.via_device_id == first.id

    dev_reg.async_remove_device(first.id)
    await hass.async_block_till_done()
    assert dev_reg.async_get(companion.id).via_device_id is None
    second = add_mqtt_device(hass)
    await hass.async_block_till_done()
    assert dev_reg.async_get(companion.id).via_device_id == second.id


async def test_update_entity_versions(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock, latest="v0.1.2")
    # Unavailable until the app has published its info.
    assert hass.states.get(UPDATE_ENTITY).state == STATE_UNAVAILABLE

    # The broker passes later updates on without the retain flag.
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(version="0.1.0"), retain=True
    )
    await hass.async_block_till_done()
    state = hass.states.get(UPDATE_ENTITY)
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "0.1.0"
    assert state.attributes["latest_version"] == "0.1.2"
    assert state.attributes["release_url"].endswith("/v0.1.2")
    assert state.attributes["title"] == "Teams HA Link"

    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(version="0.1.2"))
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE_ENTITY).state == STATE_OFF

    # A development build newer than the latest release is not an update.
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(version="0.2.0"))
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE_ENTITY).state == STATE_OFF

    # Cleared info (app moved to another device id): unavailable again.
    async_fire_mqtt_message(hass, INFO_TOPIC, "")
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE_ENTITY).state == STATE_UNAVAILABLE


async def test_entry_subscription_fills_the_cache(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(version="0.1.3"))
    await hass.async_block_till_done()
    assert async_seen_infos(hass)[DEVICE_ID].version == "0.1.3"

    async_fire_mqtt_message(hass, INFO_TOPIC, "")
    await hass.async_block_till_done()
    assert DEVICE_ID not in async_seen_infos(hass)


async def test_unreadable_info_keeps_the_previous_one(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(version="0.1.0"))
    await hass.async_block_till_done()
    for garbage in ("not json", "[1, 2]", "x" * 5000):
        async_fire_mqtt_message(hass, INFO_TOPIC, garbage)
        await hass.async_block_till_done()
        assert pc_entry.runtime_data.info is not None
        assert hass.states.get(UPDATE_ENTITY).attributes["installed_version"] == "0.1.0"
        assert async_seen_infos(hass)[DEVICE_ID].version == "0.1.0"

    # Only an empty message clears it.
    async_fire_mqtt_message(hass, INFO_TOPIC, "")
    await hass.async_block_till_done()
    assert pc_entry.runtime_data.info is None


async def test_info_for_other_device_is_ignored(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(device_id="other"))
    await hass.async_block_till_done()
    assert pc_entry.runtime_data.info is None


async def test_github_down_keeps_entity_usable(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    aioclient_mock.get(RELEASES_URL, status=500)
    pc_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(pc_entry.entry_id)
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    await hass.async_block_till_done()
    state = hass.states.get(UPDATE_ENTITY)
    assert state.attributes["installed_version"] == "0.1.0"
    assert state.attributes["latest_version"] is None


async def test_repair_outdated_by_minor(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    issues = ir.async_get(hass)
    await _setup(hass, pc_entry, aioclient_mock, latest="v0.2.0")

    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(version="0.1.9"))
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, OUTDATED)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "app_outdated"
    assert issue.translation_placeholders == {
        "title": TITLE,
        "installed": "0.1.9",
        "latest": "0.2.0",
    }
    assert issue.learn_more_url.endswith("/v0.2.0")

    # An app that offers Install from Home Assistant: the repair points to it.
    async_fire_mqtt_message(
        hass,
        INFO_TOPIC,
        info_payload(version="0.1.9", features=["in_meeting", "update_install"]),
    )
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, OUTDATED)
    assert issue is not None
    assert issue.translation_key == "app_outdated_install"

    # Updating the app clears the issue.
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(version="0.2.0"))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, OUTDATED) is None


async def test_repair_placeholders_get_no_markdown(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock, latest="v0.3.0")
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(version="0.1.0](https://evil.example)")
    )
    await hass.async_block_till_done()
    # The hostile version is not a version: no outdated issue built from it.
    assert ir.async_get(hass).async_get_issue(DOMAIN, OUTDATED) is None


async def test_no_repair_for_patch_difference(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock, latest="v0.1.7")
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(version="0.1.0"))
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, OUTDATED) is None


async def test_repair_unsupported_protocol(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    issues = ir.async_get(hass)
    await _setup(hass, pc_entry, aioclient_mock)

    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(protocol=2))
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, PROTOCOL)
    assert issue is not None
    assert issue.translation_placeholders == {
        "title": TITLE,
        "protocol": "2",
        "supported": "1",
    }

    # Unknown protocol (missing field) is an issue too.
    async_fire_mqtt_message(hass, INFO_TOPIC, '{"version": "0.1.0"}')
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, PROTOCOL)
    assert issue is not None
    assert issue.translation_placeholders["protocol"] == "?"

    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, PROTOCOL) is None


async def test_unload_removes_issues(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    issues = ir.async_get(hass)
    await _setup(hass, pc_entry, aioclient_mock, latest="v1.0.0")
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(protocol=2))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, OUTDATED) is not None
    assert issues.async_get_issue(DOMAIN, PROTOCOL) is not None

    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    await hass.async_block_till_done()
    assert pc_entry.state is ConfigEntryState.NOT_LOADED
    assert issues.async_get_issue(DOMAIN, OUTDATED) is None
    assert issues.async_get_issue(DOMAIN, PROTOCOL) is None


async def test_reload_keeps_release_data_and_brake(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock, latest="v0.2.0")
    assert aioclient_mock.call_count == 1

    assert await hass.config_entries.async_reload(pc_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    assert await hass.config_entries.async_setup(pc_entry.entry_id)
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    await hass.async_block_till_done()

    assert aioclient_mock.call_count == 1  # no new GitHub call within six hours
    state = hass.states.get(UPDATE_ENTITY)
    assert state.attributes["latest_version"] == "0.2.0"  # result kept


async def test_not_ready_without_mqtt(
    hass: HomeAssistant, pc_entry: MockConfigEntry
) -> None:
    pc_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(pc_entry.entry_id)
    assert pc_entry.state is ConfigEntryState.SETUP_RETRY


async def test_companion_device_shows_app_version_and_arch(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    dev_reg = dr.async_get(hass)

    def companion() -> dr.DeviceEntry:
        return dr.async_entries_for_config_entry(dev_reg, pc_entry.entry_id)[0]

    # Nothing known yet.
    assert companion().sw_version is None
    assert companion().hw_version is None

    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    await hass.async_block_till_done()
    assert companion().sw_version == "0.1.0"
    assert companion().hw_version == "x64"

    # New info: both follow (#46).
    async_fire_mqtt_message(
        hass, INFO_TOPIC, info_payload(version="0.1.3", arch="arm64")
    )
    await hass.async_block_till_done()
    assert companion().sw_version == "0.1.3"
    assert companion().hw_version == "arm64"

    # A cleared message, or info without a version or arch, keeps what is shown.
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(version=None, arch=None))
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, INFO_TOPIC, "")
    await hass.async_block_till_done()
    assert companion().sw_version == "0.1.3"
    assert companion().hw_version == "arm64"

    # After a reload the versions stay on the device.
    assert await hass.config_entries.async_reload(pc_entry.entry_id)
    await hass.async_block_till_done()
    assert companion().sw_version == "0.1.3"
    assert companion().hw_version == "arm64"


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"version": "0.1.3", "arch": "arm64"}, {"sw_version", "hw_version"}),
        ({"version": "0.1.3"}, {"sw_version"}),
        ({"arch": "arm64"}, {"hw_version"}),
    ],
)
async def test_device_versions_do_not_churn(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    changes: dict[str, str],
    expected: set[str],
) -> None:
    """Identical info again does not update the device; one change updates it once.

    Guards the observable result (no registry churn), which our own compare and the
    device registry (no event without changed values) both ensure.
    """
    await _setup(hass, pc_entry, aioclient_mock)
    (companion,) = dr.async_entries_for_config_entry(
        dr.async_get(hass), pc_entry.entry_id
    )
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    await hass.async_block_till_done()

    updates: list[dict] = []

    @callback
    def device_updated(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        if event.data["device_id"] == companion.id and event.data["action"] == "update":
            updates.append(dict(event.data["changes"]))

    hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, device_updated)

    # The same info again (the app republishes it, a reconnect): nothing changes.
    for _ in range(3):
        async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
        await hass.async_block_till_done()
    assert updates == []

    # One change, repeated: exactly one update, with only the changed fields.
    for _ in range(3):
        async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(**changes))
        await hass.async_block_till_done()
    assert len(updates) == 1
    assert set(updates[0]) == expected
