"""Tests for the "PC removed" repair (issue #7)."""

from __future__ import annotations

from datetime import timedelta

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import (
    ClientSessionGenerator,
    MqttMockHAClient,
)

from custom_components.teams_ha_link.const import (
    CONF_DEVICE_ID,
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_PC,
    PC_REMOVED_DELAY,
)
from custom_components.teams_ha_link.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.teams_ha_link.issues import async_create_pc_removed_issue
from custom_components.teams_ha_link.models import parse_info
from custom_components.teams_ha_link.repairs import async_create_fix_flow
from custom_components.teams_ha_link.seen import async_remember_info
from homeassistant.config_entries import (
    SOURCE_MQTT,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.service_info.mqtt import MqttServiceInfo
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow

from .conftest import DEVICE_ID, INFO_TOPIC, RELEASES_URL, TITLE, info_payload, release

REMOVED = f"pc_removed_{DEVICE_ID}"


async def _setup(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _clear(hass: HomeAssistant) -> None:
    """Clear the retained info, as Remove app data does, and let the delay pass."""
    async_fire_mqtt_message(hass, INFO_TOPIC, "", retain=True)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=PC_REMOVED_DELAY + 1))
    await hass.async_block_till_done()


async def test_cleared_info_raises_a_fixable_repair(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    await hass.async_block_till_done()
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, REMOVED) is None

    # Remove app data on the PC clears the retained info message.
    await _clear(hass)
    issue = issues.async_get_issue(DOMAIN, REMOVED)
    assert issue is not None
    assert issue.is_fixable
    assert issue.is_persistent
    assert issue.translation_key == "pc_removed"
    assert issue.translation_placeholders == {"title": TITLE}
    assert issue.data == {"entry_id": pc_entry.entry_id}
    # Nothing is removed by itself.
    assert pc_entry.state is ConfigEntryState.LOADED

    diag = await async_get_config_entry_diagnostics(hass, pc_entry)
    assert diag["pc_removed_repair"] is True

    # It stays across an unload (still true), unlike the live-info issues.
    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOVED) is not None


async def test_info_again_clears_the_repair(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    await _clear(hass)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, REMOVED) is not None

    # An unreadable message is not proof the app is back.
    async_fire_mqtt_message(hass, INFO_TOPIC, "not json")
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOVED) is not None
    # Nor is info for another device id.
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(device_id="other_pc"))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOVED) is not None

    # A bare object, or info without a device id or protocol, proves nothing either.
    for payload in ("{}", '{"protocol": 1}', f'{{"device_id": "{DEVICE_ID}"}}'):
        async_fire_mqtt_message(hass, INFO_TOPIC, payload)
        await hass.async_block_till_done()
        assert issues.async_get_issue(DOMAIN, REMOVED) is not None, payload

    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOVED) is None
    diag = await async_get_config_entry_diagnostics(hass, pc_entry)
    assert diag["pc_removed_repair"] is False


async def test_offline_or_silence_does_not_raise_it(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    # Startup without any retained info (the broker may have lost it): nothing.
    await _setup(hass, pc_entry, aioclient_mock)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, REMOVED) is None

    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    # A normal quit: the app marks itself offline and keeps its info.
    async_fire_mqtt_message(
        hass, f"teamshalink/{DEVICE_ID}/availability", "offline", retain=True
    )
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOVED) is None


async def test_fix_flow_removes_the_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    assert await async_setup_component(hass, "repairs", {})
    await _setup(hass, pc_entry, aioclient_mock)
    await _clear(hass)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, REMOVED) is not None

    # Through the repairs API, as the frontend does it.
    client = await hass_client()
    resp = await client.post(
        "/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": REMOVED}
    )
    assert resp.status == 200
    result = await resp.json()
    assert result["type"] == "form"
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"title": TITLE}

    resp = await client.post(f"/api/repairs/issues/fix/{result['flow_id']}", json={})
    assert resp.status == 200
    result = await resp.json()
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert hass.config_entries.async_get_entry(pc_entry.entry_id) is None
    assert issues.async_get_issue(DOMAIN, REMOVED) is None
    # The companion device goes with the entry.
    assert not dr.async_entries_for_config_entry(dr.async_get(hass), pc_entry.entry_id)


async def test_fix_flow_for_an_entry_that_is_already_gone(hass: HomeAssistant) -> None:
    async_create_pc_removed_issue(hass, DEVICE_ID, TITLE, "missing")
    flow = await async_create_fix_flow(hass, REMOVED, {"entry_id": "missing"})
    flow.hass = hass
    flow.handler = DOMAIN
    flow.flow_id = "test"
    flow.issue_id = REMOVED
    flow.data = {"entry_id": "missing"}
    result = await flow.async_step_init()
    assert result["type"] is FlowResultType.FORM
    # The name from the issue, as in the repairs list; never "?".
    assert result["description_placeholders"] == {"title": TITLE}
    result = await flow.async_step_confirm({})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def _start_fix_flow(client) -> dict:
    resp = await client.post(
        "/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": REMOVED}
    )
    assert resp.status == 200
    return await resp.json()


async def test_fix_flow_aborts_when_the_pc_comes_back_meanwhile(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    assert await async_setup_component(hass, "repairs", {})
    await _setup(hass, pc_entry, aioclient_mock)
    await _clear(hass)
    client = await hass_client()
    result = await _start_fix_flow(client)
    assert result["step_id"] == "confirm"

    # The PC republishes its info while the dialog is open: the issue goes away...
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, REMOVED) is None

    # ...and submitting the stale dialog must not remove the entry.
    resp = await client.post(f"/api/repairs/issues/fix/{result['flow_id']}", json={})
    assert resp.status == 200
    result = await resp.json()
    assert result["type"] == "abort"
    assert result["reason"] == "pc_is_back"
    assert hass.config_entries.async_get_entry(pc_entry.entry_id) is not None


async def test_fix_flow_aborts_when_real_info_was_seen(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    assert await async_setup_component(hass, "repairs", {})
    await _setup(hass, pc_entry, aioclient_mock)
    await _clear(hass)
    client = await hass_client()
    result = await _start_fix_flow(client)

    # Real info reached the cache by another route, the issue is still there.
    async_remember_info(hass, DEVICE_ID, parse_info(info_payload()))
    assert ir.async_get(hass).async_get_issue(DOMAIN, REMOVED) is not None
    resp = await client.post(f"/api/repairs/issues/fix/{result['flow_id']}", json={})
    result = await resp.json()
    assert result["type"] == "abort"
    assert result["reason"] == "pc_is_back"
    assert hass.config_entries.async_get_entry(pc_entry.entry_id) is not None


async def test_discovery_clears_the_repair_of_a_disabled_entry(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    await _clear(hass)
    assert await hass.config_entries.async_set_disabled_by(
        pc_entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, REMOVED) is not None

    # The PC is back; only MQTT discovery sees it, the entry does not listen.
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_MQTT},
        data=MqttServiceInfo(
            topic=INFO_TOPIC,
            payload=info_payload(),
            qos=1,
            retain=True,
            subscribed_topic="teamshalink/+/info",
            timestamp=0,
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert issues.async_get_issue(DOMAIN, REMOVED) is None


async def test_repair_waits_for_the_info_to_stay_cleared(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    issues = ir.async_get(hass)
    now = utcnow()

    # A change of only the discovery prefix: cleared, then published again.
    async_fire_mqtt_message(hass, INFO_TOPIC, "", retain=True)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, now + timedelta(seconds=PC_REMOVED_DELAY - 5))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOVED) is None
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload())
    await hass.async_block_till_done()
    async_fire_time_changed(hass, now + timedelta(seconds=PC_REMOVED_DELAY * 3))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOVED) is None

    # Cleared and then unloaded within the delay: nothing fires afterwards.
    async_fire_mqtt_message(hass, INFO_TOPIC, "", retain=True)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    async_fire_time_changed(hass, now + timedelta(seconds=PC_REMOVED_DELAY * 6))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOVED) is None

    # Cleared and silent for the whole delay: the repair appears.
    assert await hass.config_entries.async_setup(pc_entry.entry_id)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, INFO_TOPIC, "", retain=True)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, now + timedelta(seconds=PC_REMOVED_DELAY * 8))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOVED) is not None


async def test_setup_deletes_orphaned_repairs(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    # Left behind by an entry that no longer exists.
    async_create_pc_removed_issue(hass, "old_pc", "Old PC", "gone")
    # The current PC's repair, from before a restart: its entry still exists.
    async_create_pc_removed_issue(hass, DEVICE_ID, TITLE, pc_entry.entry_id)
    await _setup(hass, pc_entry, aioclient_mock)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, "pc_removed_old_pc") is None
    assert issues.async_get_issue(DOMAIN, REMOVED) is not None


async def test_removing_the_entry_deletes_the_repair(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    await _clear(hass)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, REMOVED) is not None
    await hass.config_entries.async_remove(pc_entry.entry_id)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOVED) is None


async def test_a_second_pc_stays_untouched(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    assert await async_setup_component(hass, "repairs", {})
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Teams HA Link (other)",
        unique_id="other_pc",
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PC, CONF_DEVICE_ID: "other_pc"},
    )
    other.add_to_hass(hass)
    await _setup(hass, pc_entry, aioclient_mock)
    assert other.state is ConfigEntryState.LOADED
    async_fire_mqtt_message(
        hass, "teamshalink/other_pc/info", info_payload(device_id="other_pc")
    )
    await _clear(hass)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, REMOVED) is not None
    assert issues.async_get_issue(DOMAIN, "pc_removed_other_pc") is None

    client = await hass_client()
    result = await _start_fix_flow(client)
    resp = await client.post(f"/api/repairs/issues/fix/{result['flow_id']}", json={})
    assert (await resp.json())["type"] == "create_entry"
    await hass.async_block_till_done()
    assert hass.config_entries.async_get_entry(pc_entry.entry_id) is None
    assert other.state is ConfigEntryState.LOADED
    assert issues.async_get_issue(DOMAIN, "pc_removed_other_pc") is None


async def test_reload_keeps_an_open_repair(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    await _clear(hass)
    assert await hass.config_entries.async_reload(pc_entry.entry_id)
    await hass.async_block_till_done()
    assert pc_entry.state is ConfigEntryState.LOADED
    assert ir.async_get(hass).async_get_issue(DOMAIN, REMOVED) is not None


async def test_remove_and_add_again_leaves_no_stale_repair(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    await _clear(hass)
    await hass.config_entries.async_remove(pc_entry.entry_id)
    await hass.async_block_till_done()

    again = MockConfigEntry(
        domain=DOMAIN,
        title=TITLE,
        unique_id=DEVICE_ID,
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PC, CONF_DEVICE_ID: DEVICE_ID},
    )
    again.add_to_hass(hass)
    assert await hass.config_entries.async_setup(again.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, REMOVED) is None
