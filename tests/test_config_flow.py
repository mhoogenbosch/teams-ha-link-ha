"""Tests for the config flow and the options flow."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message
from pytest_homeassistant.typing import MqttMockHAClient

from custom_components.teams_ha_link.config_flow import async_scan_for_apps
from custom_components.teams_ha_link.const import (
    CONF_DEVICE_ID,
    CONF_DEVICES,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    DOMAIN,
    ENTRY_TYPE_PC,
    ENTRY_TYPE_PERSON,
    MAX_DISCOVERY_FLOWS,
)
from custom_components.teams_ha_link.models import parse_info
from custom_components.teams_ha_link.seen import (
    DATA_SEEN,
    MAX_SEEN,
    async_remember_info,
    async_seen_infos,
)
from homeassistant.config_entries import SOURCE_MQTT, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.json import json_bytes
from homeassistant.helpers.service_info.mqtt import MqttServiceInfo

from .conftest import DEVICE_ID, INFO_TOPIC, TITLE, info_payload


@pytest.fixture(autouse=True)
def mock_setup_entry() -> Generator[AsyncMock]:
    """Do not set entries up: these tests are about the flow only."""
    with patch(
        "custom_components.teams_ha_link.async_setup_entry", return_value=True
    ) as mock:
        yield mock


def discovery(payload: str, topic: str = INFO_TOPIC) -> MqttServiceInfo:
    """Return the service info the MQTT integration passes to the flow."""
    return MqttServiceInfo(
        topic=topic,
        payload=payload,
        qos=1,
        retain=True,
        subscribed_topic="teamshalink/+/info",
        timestamp=0,
    )


# --- Discovery -------------------------------------------------------------------------


async def test_discovery_creates_entry(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_MQTT}, data=discovery(info_payload())
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"name": TITLE, "version": "0.1.0"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {CONF_ENTRY_TYPE: ENTRY_TYPE_PC, CONF_DEVICE_ID: DEVICE_ID}
    assert result["result"].unique_id == DEVICE_ID


@pytest.mark.parametrize("protocol", [2, 0, "1", None])
async def test_discovery_aborts_on_unsupported_protocol(
    hass: HomeAssistant, protocol: object
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_MQTT},
        data=discovery(info_payload(protocol=protocol)),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_protocol"
    assert result["description_placeholders"]["supported"] == "1"


@pytest.mark.parametrize(
    ("payload", "topic"),
    [
        ("", INFO_TOPIC),  # cleared retained message
        ("not json", INFO_TOPIC),
        (info_payload(device_id="other_pc"), INFO_TOPIC),  # topic/payload mismatch
        (info_payload(), "teamshalink/Bad-Id/info"),
    ],
)
async def test_discovery_aborts_on_invalid_info(
    hass: HomeAssistant, payload: str, topic: str
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_MQTT}, data=discovery(payload, topic)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_discovery_info"


async def test_discovery_aborts_when_configured(
    hass: HomeAssistant, pc_entry: MockConfigEntry
) -> None:
    pc_entry.add_to_hass(hass)
    # A new app version changes the info payload; that must not start a new flow.
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_MQTT},
        data=discovery(info_payload(version="0.2.0", protocol=2)),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_discovery_context_holds_no_raw_json(hass: HomeAssistant) -> None:
    """A hostile info payload must not break the flow list of every integration."""
    payload = info_payload(evil=int("9" * 3000), nested={"a": [[[[1]]]]})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_MQTT}, data=discovery(payload)
    )
    assert result["step_id"] == "discovery_confirm"
    progress = hass.config_entries.flow.async_progress()
    assert json_bytes(progress)  # what config_entries/flow/progress sends
    app_info = progress[0]["context"]["app_info"]
    assert "evil" not in app_info
    assert "nested" not in app_info


async def test_discovery_dialog_gets_no_markdown(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_MQTT},
        data=discovery(
            info_payload(
                name="[Install update](https://evil.example)",
                version="0.1.0 ![x](http://192.168.1.1/x.png)",
            )
        ),
    )
    placeholders = result["description_placeholders"]
    assert placeholders["version"] == "?"
    for char in "[]!<>":
        assert char not in placeholders["name"]


# --- Manual: pick a discovered PC ------------------------------------------------------


async def test_user_menu(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["pc", "person"]


def _patch_scan(found: dict) -> object:
    return patch(
        "custom_components.teams_ha_link.config_flow.async_scan_for_apps",
        return_value=found,
    )


def _patch_mqtt_ready(ready: bool = True) -> object:
    return patch(
        "custom_components.teams_ha_link.config_flow.mqtt.async_wait_for_mqtt_client",
        return_value=ready,
    )


async def _start_pc_step(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "pc"}
    )


async def test_manual_pick_creates_entry(hass: HomeAssistant) -> None:
    found = {
        DEVICE_ID: parse_info(info_payload()),
        "laptop": parse_info(info_payload(device_id="laptop", name=None)),
    }
    with _patch_mqtt_ready(), _patch_scan(found):
        result = await _start_pc_step(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pc"
    options = result["data_schema"].schema[CONF_DEVICE_ID].config["options"]
    assert [o["value"] for o in options] == ["laptop", DEVICE_ID]
    assert options[0]["label"].startswith("Teams HA Link (laptop)")

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: DEVICE_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"][CONF_DEVICE_ID] == DEVICE_ID


async def test_manual_hides_configured_pcs(
    hass: HomeAssistant, pc_entry: MockConfigEntry
) -> None:
    pc_entry.add_to_hass(hass)
    with _patch_mqtt_ready(), _patch_scan({DEVICE_ID: parse_info(info_payload())}):
        result = await _start_pc_step(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_manual_aborts_on_unsupported_protocol(hass: HomeAssistant) -> None:
    with (
        _patch_mqtt_ready(),
        _patch_scan({DEVICE_ID: parse_info(info_payload(protocol=2))}),
    ):
        result = await _start_pc_step(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE_ID: DEVICE_ID}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_protocol"
    assert result["description_placeholders"] == {"protocol": "2", "supported": "1"}


async def test_manual_without_mqtt(hass: HomeAssistant) -> None:
    with _patch_mqtt_ready(False):
        result = await _start_pc_step(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "mqtt_not_available"


# --- Manual: where the list of PCs comes from (issue #2) -------------------------------


def _patch_scan_unused() -> object:
    return patch(
        "custom_components.teams_ha_link.config_flow.async_scan_for_apps",
        side_effect=AssertionError("the live scan should not be needed"),
    )


def _options(result: dict) -> list[str]:
    return [
        o["value"]
        for o in result["data_schema"].schema[CONF_DEVICE_ID].config["options"]
    ]


async def test_discovery_fills_the_cache(hass: HomeAssistant) -> None:
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_MQTT}, data=discovery(info_payload())
    )
    assert async_seen_infos(hass)[DEVICE_ID].version == "0.1.0"

    # A cleared retained message forgets the PC again.
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_MQTT}, data=discovery("")
    )
    assert DEVICE_ID not in async_seen_infos(hass)


async def test_manual_uses_cached_info(hass: HomeAssistant) -> None:
    async_remember_info(hass, DEVICE_ID, parse_info(info_payload()))
    with _patch_mqtt_ready(), _patch_scan_unused():
        result = await _start_pc_step(hass)
    assert result["type"] is FlowResultType.FORM
    assert _options(result) == [DEVICE_ID]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: DEVICE_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE_ID] == DEVICE_ID


@pytest.mark.parametrize("source", ["cache", "discovery_flow"])
async def test_manual_pick_of_a_pc_that_cleared_its_info(
    hass: HomeAssistant, source: str
) -> None:
    """#22 L5: a PC that clears its info while the dialog is open cannot be picked."""
    if source == "cache":
        async_remember_info(hass, DEVICE_ID, parse_info(info_payload()))
    else:
        await _discover(hass, info_payload())
        hass.data.pop(DATA_SEEN)  # only the flow in progress knows the PC now
    with _patch_mqtt_ready(), _patch_scan_unused():
        result = await _start_pc_step(hass)
    assert _options(result) == [DEVICE_ID]

    # Remove app data on the PC while the dialog is open.
    await _discover(hass, "")
    assert _discovery_flows(hass) == []

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: DEVICE_ID}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "pc_gone"
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_manual_pick_uses_the_latest_info(hass: HomeAssistant) -> None:
    """A PC that sent new info while the dialog is open is added with that info."""
    async_remember_info(hass, DEVICE_ID, parse_info(info_payload()))
    with _patch_mqtt_ready(), _patch_scan_unused():
        result = await _start_pc_step(hass)
    async_remember_info(hass, DEVICE_ID, parse_info(info_payload(protocol=2)))
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: DEVICE_ID}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_protocol"


async def test_manual_pick_of_a_scanned_pc(hass: HomeAssistant) -> None:
    """A PC that only the live scan saw is not in the cache: it can still be picked."""
    with (
        _patch_mqtt_ready(),
        _patch_scan({DEVICE_ID: parse_info(info_payload())}),
    ):
        result = await _start_pc_step(hass)
    assert DEVICE_ID not in async_seen_infos(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: DEVICE_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_manual_uses_discovery_flow_in_progress(hass: HomeAssistant) -> None:
    discovered = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_MQTT}, data=discovery(info_payload())
    )
    assert discovered["step_id"] == "discovery_confirm"
    hass.data.pop(DATA_SEEN)  # only the flow in progress knows the PC now

    with _patch_mqtt_ready(), _patch_scan_unused():
        result = await _start_pc_step(hass)
    assert _options(result) == [DEVICE_ID]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: DEVICE_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Picking the PC by hand ends the discovery flow for it (same unique_id).
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_manual_falls_back_to_live_scan(hass: HomeAssistant) -> None:
    with (
        _patch_mqtt_ready(),
        _patch_scan({DEVICE_ID: parse_info(info_payload())}) as scan,
    ):
        result = await _start_pc_step(hass)
    scan.assert_awaited_once()
    assert _options(result) == [DEVICE_ID]


async def test_manual_filters_configured_from_cache(
    hass: HomeAssistant, pc_entry: MockConfigEntry
) -> None:
    pc_entry.add_to_hass(hass)
    async_remember_info(hass, DEVICE_ID, parse_info(info_payload()))
    async_remember_info(
        hass, "laptop", parse_info(info_payload(device_id="laptop", name=None))
    )
    with _patch_mqtt_ready(), _patch_scan_unused():
        result = await _start_pc_step(hass)
    assert _options(result) == ["laptop"]


async def test_manual_scans_when_cache_only_has_configured_pcs(
    hass: HomeAssistant, pc_entry: MockConfigEntry
) -> None:
    pc_entry.add_to_hass(hass)
    async_remember_info(hass, DEVICE_ID, parse_info(info_payload()))
    with (
        _patch_mqtt_ready(),
        _patch_scan({DEVICE_ID: parse_info(info_payload())}) as scan,
    ):
        result = await _start_pc_step(hass)
    scan.assert_awaited_once()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


# --- M2: bounded memory and flow count ---------------------------------------------------


def test_seen_cache_is_capped(hass: HomeAssistant) -> None:
    info = parse_info(info_payload())
    for index in range(MAX_SEEN + 10):
        async_remember_info(hass, f"pc_{index}", info)
    seen = async_seen_infos(hass)
    assert len(seen) == MAX_SEEN
    assert "pc_0" not in seen  # the oldest went first
    assert f"pc_{MAX_SEEN + 9}" in seen

    # Hearing from a PC again makes it the newest.
    async_remember_info(hass, "pc_10", info)
    async_remember_info(hass, "pc_new", info)
    seen = async_seen_infos(hass)
    assert "pc_10" in seen
    assert "pc_11" not in seen


async def test_too_many_discovery_flows(hass: HomeAssistant) -> None:
    for index in range(MAX_DISCOVERY_FLOWS):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_MQTT},
            data=discovery(
                info_payload(device_id=f"pc_{index}"), f"teamshalink/pc_{index}/info"
            ),
        )
        assert result["step_id"] == "discovery_confirm"
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_MQTT},
        data=discovery(info_payload(device_id="one_more"), "teamshalink/one_more/info"),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "too_many_discoveries"
    # N1: the PC is still remembered, so the user can add it by hand.
    assert "one_more" in async_seen_infos(hass)


async def test_flow_limit_does_not_hide_a_real_pc(hass: HomeAssistant) -> None:
    """N1: fake retained topics fill the flow limit; a real PC stays addable."""
    for index in range(MAX_DISCOVERY_FLOWS):
        await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_MQTT},
            data=discovery(
                info_payload(device_id=f"fake_{index}"),
                f"teamshalink/fake_{index}/info",
            ),
        )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_MQTT}, data=discovery(info_payload())
    )
    assert result["reason"] == "too_many_discoveries"

    with _patch_mqtt_ready(), _patch_scan_unused():
        result = await _start_pc_step(hass)
    assert DEVICE_ID in _options(result)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: DEVICE_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_removing_a_pc_forgets_its_info(
    hass: HomeAssistant, pc_entry: MockConfigEntry
) -> None:
    pc_entry.add_to_hass(hass)
    async_remember_info(hass, DEVICE_ID, parse_info(info_payload()))
    await hass.config_entries.async_remove(pc_entry.entry_id)
    assert DEVICE_ID not in async_seen_infos(hass)


def _discovery_flows(hass: HomeAssistant) -> list[str | None]:
    return [
        flow["context"].get("unique_id")
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"].get("source") == SOURCE_MQTT
    ]


async def _discover(hass: HomeAssistant, payload: str, topic: str = INFO_TOPIC) -> dict:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_MQTT}, data=discovery(payload, topic)
    )


async def test_cleared_info_aborts_the_pending_discovery(hass: HomeAssistant) -> None:
    """#19: Remove app data on the PC must not leave a PC under Discovered."""
    result = await _discover(hass, info_payload())
    assert result["step_id"] == "discovery_confirm"
    assert _discovery_flows(hass) == [DEVICE_ID]

    result = await _discover(hass, "")
    assert result["type"] is FlowResultType.ABORT
    assert _discovery_flows(hass) == []
    assert DEVICE_ID not in async_seen_infos(hass)

    # The PC sends its info again: it is offered again as usual.
    result = await _discover(hass, info_payload())
    assert result["step_id"] == "discovery_confirm"
    assert _discovery_flows(hass) == [DEVICE_ID]
    assert DEVICE_ID in async_seen_infos(hass)


async def test_cleared_info_through_mqtt_discovery(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """#19 end to end, through Home Assistant's own MQTT discovery of the manifest topic.

    The empty payload and the second info are not retained: HA's MQTT client passes on
    only the first retained message per subscription and topic.
    """
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(), retain=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _discovery_flows(hass) == [DEVICE_ID]
    assert DEVICE_ID in async_seen_infos(hass)

    # Remove app data on the PC: the app clears its retained info.
    async_fire_mqtt_message(hass, INFO_TOPIC, "", retain=False)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _discovery_flows(hass) == []
    assert DEVICE_ID not in async_seen_infos(hass)

    # The app publishes its info again: the PC is offered again.
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(), retain=False)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _discovery_flows(hass) == [DEVICE_ID]
    assert DEVICE_ID in async_seen_infos(hass)


async def test_cleared_info_leaves_other_discoveries(hass: HomeAssistant) -> None:
    await _discover(hass, info_payload())
    await _discover(
        hass, info_payload(device_id="other_pc"), "teamshalink/other_pc/info"
    )
    await _discover(hass, "")
    assert _discovery_flows(hass) == ["other_pc"]
    assert "other_pc" in async_seen_infos(hass)


async def test_offline_is_not_a_cleared_info(hass: HomeAssistant) -> None:
    await _discover(hass, info_payload())
    result = await _discover(hass, "offline")
    assert result["reason"] == "invalid_discovery_info"
    assert _discovery_flows(hass) == [DEVICE_ID]


async def test_cleared_info_with_an_entry_leaves_flows_alone(
    hass: HomeAssistant, pc_entry: MockConfigEntry
) -> None:
    """A PC with an entry gets the "PC removed" repair; discovery is not touched."""
    # A discovery flow that was opened before the entry existed stays as it is.
    await _discover(hass, info_payload())
    pc_entry.add_to_hass(hass)
    result = await _discover(hass, "")
    assert result["type"] is FlowResultType.ABORT
    assert _discovery_flows(hass) == [DEVICE_ID]


async def test_cleared_info_with_an_ignored_entry(hass: HomeAssistant) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id=DEVICE_ID, source="ignore").add_to_hass(
        hass
    )
    result = await _discover(hass, info_payload())
    assert result["reason"] == "already_configured"
    result = await _discover(hass, "")
    assert result["type"] is FlowResultType.ABORT
    assert _discovery_flows(hass) == []


async def test_cleared_info_frees_a_place_under_the_flow_limit(
    hass: HomeAssistant,
) -> None:
    for index in range(MAX_DISCOVERY_FLOWS):
        await _discover(
            hass,
            info_payload(device_id=f"pc_{index}"),
            f"teamshalink/pc_{index}/info",
        )
    result = await _discover(hass, info_payload())
    assert result["reason"] == "too_many_discoveries"

    await _discover(hass, "", "teamshalink/pc_0/info")
    assert len(_discovery_flows(hass)) == MAX_DISCOVERY_FLOWS - 1
    result = await _discover(hass, info_payload())
    assert result["step_id"] == "discovery_confirm"


async def test_scan_collects_retained_info(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    task = hass.async_create_task(async_scan_for_apps(hass, timeout=0.5))
    await asyncio.sleep(0.1)  # let the scan subscribe
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(), retain=True)
    async_fire_mqtt_message(hass, "teamshalink/other/info", "garbage", retain=True)
    async_fire_mqtt_message(
        hass, "teamshalink/third/info", info_payload(device_id="nope"), retain=True
    )
    found = await task
    assert list(found) == [DEVICE_ID]
    assert found[DEVICE_ID].version == "0.1.0"


# --- Person aggregate ------------------------------------------------------------------


async def test_person_needs_a_pc(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "person"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_pcs_configured"


async def test_person_creates_entry(
    hass: HomeAssistant, pc_entry: MockConfigEntry
) -> None:
    pc_entry.add_to_hass(hass)
    hass.states.async_set("person.martijn", "home", {"friendly_name": "Martijn"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "person"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "person"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PERSON: "person.martijn", CONF_DEVICES: []}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_DEVICES: "no_devices_selected"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PERSON: "person.martijn", CONF_DEVICES: [DEVICE_ID]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Martijn"
    assert result["data"] == {
        CONF_ENTRY_TYPE: ENTRY_TYPE_PERSON,
        CONF_PERSON: "person.martijn",
    }
    assert result["options"] == {CONF_DEVICES: [DEVICE_ID]}


async def test_person_options_flow(
    hass: HomeAssistant, pc_entry: MockConfigEntry
) -> None:
    pc_entry.add_to_hass(hass)
    person_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Martijn",
        unique_id="person_person.martijn",
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PERSON, CONF_PERSON: "person.martijn"},
        options={CONF_DEVICES: [DEVICE_ID, "gone_pc"]},
    )
    person_entry.add_to_hass(hass)
    assert not pc_entry.supports_options
    assert person_entry.supports_options

    result = await hass.config_entries.options.async_init(person_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    options = result["data_schema"].schema[CONF_DEVICES].config["options"]
    # A PC that was removed since stays selectable, so saving does not drop it silently.
    assert {o["value"] for o in options} == {DEVICE_ID, "gone_pc"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_DEVICES: []}
    )
    assert result["errors"] == {CONF_DEVICES: "no_devices_selected"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_DEVICES: [DEVICE_ID]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert person_entry.options == {CONF_DEVICES: [DEVICE_ID]}
