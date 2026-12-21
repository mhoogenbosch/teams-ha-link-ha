"""The migration from the app's MQTT discovery entities to this integration (#23, C)."""

from __future__ import annotations

from datetime import timedelta
import json
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import MqttMockHAClient

from custom_components.teams_ha_link import managed, migration
from custom_components.teams_ha_link.const import (
    CONF_DEVICE_ID,
    CONF_ENTRY_TYPE,
    CONF_OWNS_ENTITIES,
    DOMAIN,
    ENTRY_TYPE_PC,
    PC_REMOVED_DELAY,
)
from custom_components.teams_ha_link.entities import APP_ENTITIES
from custom_components.teams_ha_link.managed import Outcome
from custom_components.teams_ha_link.migration import (
    STEP_ASKING,
    STEP_WAITING,
    STORE_KEY,
    automations_using_mqtt_device,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    label_registry as lr,
)
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow

from .conftest import DEVICE_ID, INFO_TOPIC, RELEASES_URL, TITLE, info_payload, release

BASE = f"teamshalink/{DEVICE_ID}"
ALL_KEYS = [e.key for e in APP_ENTITIES]
FEATURES = [*ALL_KEYS, "managed_settings", "ha_discovery_setting"]
MIGRATE = f"migrate_entities_{DEVICE_ID}"


def old_entity_id(platform: str, key: str) -> str:
    return f"{platform}.teams_ha_link_{DEVICE_ID}_{key}"


def state(revision: int = 4, *, remote: bool = True, discovery: bool = True) -> str:
    return json.dumps(
        {"revision": revision, "remote_allowed": remote, "ha_discovery": discovery}
    )


def result(revision: int, /, **errors: str) -> str:
    return json.dumps({"revision": revision, "ok": not errors, "errors": errors})


def add_app_entities(hass: HomeAssistant) -> dr.DeviceEntry:
    """Register the app's device and all its entities as MQTT Discovery would."""
    mqtt_entry = hass.config_entries.async_entries("mqtt")[0]
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=mqtt_entry.entry_id,
        identifiers={("mqtt", f"teamshalink_{DEVICE_ID}")},
        name=TITLE,
        manufacturer="Teams HA Link",
        model="Windows tray app",
    )
    ent_reg = er.async_get(hass)
    for e in APP_ENTITIES:
        ent_reg.async_get_or_create(
            str(e.platform),
            "mqtt",
            f"teamshalink_{DEVICE_ID}_{e.key}",
            suggested_object_id=f"teams_ha_link_{DEVICE_ID}_{e.key}",
            config_entry=mqtt_entry,
            device_id=device.id,
            unit_of_measurement=e.unit,
        )
    return device


def remove_app_entities(hass: HomeAssistant) -> None:
    """What MQTT does when the app clears its discovery configs."""
    ent_reg = er.async_get(hass)
    for entry in list(ent_reg.entities.values()):
        if entry.platform == "mqtt" and entry.unique_id.startswith(
            f"teamshalink_{DEVICE_ID}_"
        ):
            ent_reg.async_remove(entry.entity_id)
    dev_reg = dr.async_get(hass)
    for device in dev_reg.async_get_devices(
        identifiers={("mqtt", f"teamshalink_{DEVICE_ID}")}
    ):
        dev_reg.async_remove_device(device.id)


class FakeApp:
    """Answers `settings/set` like the app, and clears its discovery like MQTT."""

    def __init__(
        self,
        hass: HomeAssistant,
        mqtt_mock: MqttMockHAClient,
        *,
        allow: bool = True,
        remove: bool = True,
        also: Any = None,
    ) -> None:
        self.requests: list[dict[str, Any]] = []

        async def publish(topic: str, payload: Any, *args: Any, **kwargs: Any) -> None:
            if topic != f"{BASE}/settings/set":
                return
            request = json.loads(payload)
            self.requests.append(request)
            rev = request["revision"]
            value = request["changes"]["ha_discovery"]
            steps: list[Any] = [("result", result(rev, request="pending"))]
            if allow:
                steps += [
                    ("result", result(rev + 1)),
                    ("settings/state", state(rev + 1, discovery=value)),
                ]
                if remove and value is False:
                    steps.append(lambda: remove_app_entities(hass))
                if also is not None:
                    steps.append(also)
            else:
                steps.append(("result", result(rev, request="declined")))
            for step in steps:
                if callable(step):
                    hass.loop.call_soon(step)
                else:
                    name, body = step
                    name = name if "/" in name else f"settings/{name}"
                    hass.loop.call_soon(
                        async_fire_mqtt_message, hass, f"{BASE}/{name}", body
                    )

        mqtt_mock.async_publish.side_effect = publish


@pytest.fixture(autouse=True)
def short_timeouts() -> Any:
    with (
        patch.object(managed, "FIRST_ANSWER_TIMEOUT", 0.5),
        patch.object(managed, "FINAL_ANSWER_TIMEOUT", 0.5),
        patch.object(managed, "STATE_TIMEOUT", 0.5),
        patch.object(managed, "DONT_ASK_WAIT", 0.05),
        patch.object(migration, "REMOVAL_TIMEOUT", 0.5),
        patch.object(migration, "STATES_TIMEOUT", 2.0),
        patch.object(migration, "STATES_POLL", 0.01),
    ):
        yield


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    *,
    features: list[str] | None = None,
    settings: str | None = state(),
) -> None:
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    async_fire_mqtt_message(
        hass,
        INFO_TOPIC,
        info_payload(features=FEATURES if features is None else features),
    )
    if settings is not None:
        async_fire_mqtt_message(hass, f"{BASE}/settings/state", settings)
    await hass.async_block_till_done()


def _companion(hass: HomeAssistant) -> dr.DeviceEntry:
    (device,) = dr.async_get(hass).async_get_devices(identifiers={(DOMAIN, DEVICE_ID)})
    return device


def _pc_entities(hass: HomeAssistant, entry: MockConfigEntry) -> list[er.RegistryEntry]:
    return [
        e
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.domain != "update"
    ]


async def _migrate(hass: HomeAssistant, entry: MockConfigEntry) -> Outcome:
    outcome = await entry.runtime_data.migration.async_migrate()
    await hass.async_block_till_done()
    return outcome


def _assert_owned(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    assert entry.data[CONF_OWNS_ENTITIES] is True
    entities = _pc_entities(hass, entry)
    assert sorted(e.unique_id for e in entities) == sorted(
        f"teams_ha_link_{DEVICE_ID}_{key}" for key in ALL_KEYS
    )
    companion = _companion(hass)
    assert {e.device_id for e in entities} == {companion.id}
    assert all(e.platform == DOMAIN for e in entities)
    # No `_2`: every entity kept the entity_id the MQTT entity had.
    assert sorted(e.entity_id for e in entities) == sorted(
        old_entity_id(str(e.platform), e.key) for e in APP_ENTITIES
    )
    # One device: the MQTT device is gone, the companion is the PC.
    assert not dr.async_get(hass).async_get_devices(
        identifiers={("mqtt", f"teamshalink_{DEVICE_ID}")}
    )
    assert companion.model == "Windows tray app"
    assert companion.via_device_id is None


# Fresh install.


async def test_fresh_pc_with_discovery_off_is_owned_at_once(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """Nothing to move, so nothing to ask: one device with all entities."""
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(discovery=False))
    await hass.async_block_till_done()
    # After the reload the broker delivers the retained info again.
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=FEATURES))
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(pc_entry.entry_id)
    assert entry.data[CONF_OWNS_ENTITIES] is True
    entities = _pc_entities(hass, entry)
    assert len(entities) == len(APP_ENTITIES)
    assert {e.device_id for e in entities} == {_companion(hass).id}
    assert app.requests == []
    assert ir.async_get(hass).async_get_issue(DOMAIN, MIGRATE) is None


async def test_fresh_pc_with_discovery_on_offers_the_migration(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    add_app_entities(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    assert ir.async_get(hass).async_get_issue(DOMAIN, MIGRATE) is not None
    # Nothing happens by itself.
    assert app.requests == []
    assert CONF_OWNS_ENTITIES not in pc_entry.data


# The migration.


async def test_migration_keeps_everything(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    mqtt_device = add_app_entities(hass)
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    office = ar.async_get(hass).async_create("Kantoor")
    room = ar.async_get(hass).async_create("Zolder")
    work = lr.async_get(hass).async_create("Werk")
    dev_reg.async_update_device(
        mqtt_device.id,
        area_id=office.id,
        name_by_user="Werklaptop",
        labels={work.label_id},
    )
    presence = old_entity_id("sensor", "presence")
    minutes = old_entity_id("sensor", "meeting_minutes_today")
    camera = old_entity_id("binary_sensor", "camera_in_use")
    locked = old_entity_id("binary_sensor", "session_locked")
    ent_reg.async_update_entity(
        presence,
        name="Teams-status",
        icon="mdi:account",
        area_id=room.id,
        labels={work.label_id},
        categories={"helpers": "cat_1"},
        aliases=[er.COMPUTED_NAME, "status"],
    )
    ent_reg.async_update_entity_options(minutes, "sensor", {"display_precision": 1})
    ent_reg.async_update_entity_options(
        minutes, "conversation", {"should_expose": True}
    )
    ent_reg.async_update_entity_options(
        minutes, "cloud.google_assistant", {"should_expose": False}
    )
    ent_reg.async_update_entity(camera, disabled_by=er.RegistryEntryDisabler.USER)
    ent_reg.async_update_entity(locked, hidden_by=er.RegistryEntryHider.USER)
    before = {e.entity_id: e for e in ent_reg.entities.values() if e.platform == "mqtt"}

    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    _assert_owned(hass, pc_entry)

    for entity_id, old in before.items():
        new = ent_reg.async_get(entity_id)
        assert new is not None, entity_id
        # The same registry entry: device triggers on the entity keep working.
        assert new.id == old.id
        assert new.created_at == old.created_at
        for field in (
            "name",
            "icon",
            "area_id",
            "labels",
            "categories",
            "aliases",
            "compat_aliases",
            "disabled_by",
            "hidden_by",
        ):
            assert getattr(new, field) == getattr(old, field), (entity_id, field)
        # The user's options stay; the sensor platform may add its own suggestions.
        for domain, options in old.options.items():
            for key, value in options.items():
                assert new.options[domain][key] == value, (entity_id, domain, key)
    assert ent_reg.async_get(presence).aliases == [er.COMPUTED_NAME, "status"]
    assert ent_reg.async_get(minutes).options["sensor"]["display_precision"] == 1
    assert ent_reg.async_get(camera).disabled_by is er.RegistryEntryDisabler.USER
    assert ent_reg.async_get(locked).hidden_by is er.RegistryEntryHider.USER

    companion = _companion(hass)
    assert companion.area_id == office.id
    assert companion.name_by_user == "Werklaptop"
    assert companion.labels == {work.label_id}
    # The entities work: the app's topics feed them.
    async_fire_mqtt_message(hass, f"{BASE}/availability", "online")
    async_fire_mqtt_message(hass, f"{BASE}/presence/state", "busy")
    await hass.async_block_till_done()
    assert hass.states.get(presence).state == "busy"
    assert hass.states.get(minutes).attributes["unit_of_measurement"] == "min"
    assert ir.async_get(hass).async_get_issue(DOMAIN, MIGRATE) is None


async def test_fallback_without_a_deleted_entry(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """An entity whose deleted entry is gone is created anew with its old entity_id."""
    add_app_entities(hass)
    ent_reg = er.async_get(hass)
    presence = old_entity_id("sensor", "presence")
    old_id = ent_reg.async_get(presence).id

    def forget() -> None:
        ent_reg.deleted_entities.pop(
            ("sensor", "mqtt", f"teamshalink_{DEVICE_ID}_presence")
        )

    FakeApp(hass, mqtt_mock, also=forget)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    _assert_owned(hass, pc_entry)
    assert ent_reg.async_get(presence).id != old_id


async def test_waits_for_the_old_states_to_go(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """MQTT removes the state of an entity a moment after its registry entry."""
    add_app_entities(hass)
    presence = old_entity_id("sensor", "presence")
    hass.states.async_set(presence, "busy")

    def state_goes_later() -> None:
        hass.loop.call_later(0.2, hass.states.async_remove, presence)

    FakeApp(hass, mqtt_mock, also=state_goes_later)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    _assert_owned(hass, pc_entry)


async def test_leftovers_are_removed_after_the_timeout(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """If MQTT does not remove an entity in time, the migration removes it."""
    add_app_entities(hass)
    FakeApp(hass, mqtt_mock, remove=False)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    _assert_owned(hass, pc_entry)


@pytest.mark.parametrize(
    ("app", "expected"),
    [
        ({"allow": False}, Outcome.DECLINED),
        (None, Outcome.NO_ANSWER),
    ],
)
async def test_refused_or_offline_changes_nothing(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    app: dict[str, Any] | None,
    expected: Outcome,
) -> None:
    add_app_entities(hass)
    if app is not None:
        FakeApp(hass, mqtt_mock, **app)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is expected
    assert CONF_OWNS_ENTITIES not in pc_entry.data
    assert len(migration.mqtt_entities(hass, DEVICE_ID)) == len(APP_ENTITIES)
    assert pc_entry.runtime_data.migration.record is None
    assert ir.async_get(hass).async_get_issue(DOMAIN, MIGRATE) is not None


async def test_app_without_settings_state(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """Offline (or never published its settings): nothing is asked."""
    add_app_entities(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=None)
    assert await _migrate(hass, pc_entry) is Outcome.NO_STATE
    assert app.requests == []
    assert pc_entry.runtime_data.migration.record is None


@pytest.mark.parametrize(
    "features",
    [
        # App too old: no managed settings.
        ALL_KEYS,
        # App newer than this integration: its unknown entity would be lost.
        [*FEATURES, "some_future_sensor"],
    ],
)
async def test_no_migration_for_this_app(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    features: list[str],
) -> None:
    add_app_entities(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, features=features)
    assert ir.async_get(hass).async_get_issue(DOMAIN, MIGRATE) is None
    assert await _migrate(hass, pc_entry) is Outcome.INVALID
    assert app.requests == []


# Interrupted migrations.


def _stored(hass_storage: dict[str, Any], step: str) -> None:
    hass_storage[STORE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORE_KEY,
        "data": {
            DEVICE_ID: {
                "step": step,
                "entities": {
                    e.key: old_entity_id(str(e.platform), e.key) for e in APP_ENTITIES
                },
                "device": {"area_id": None, "name_by_user": "Werklaptop", "labels": []},
            }
        },
    }


async def test_restart_while_waiting_for_removal_finishes(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Interrupted after MQTT removed the entities and one was moved already."""
    add_app_entities(hass)
    remove_app_entities(hass)
    pc_entry.add_to_hass(hass)
    # One entity moved before the restart, exactly as the migration does it.
    ent_reg = er.async_get(hass)
    restored = ent_reg.async_get_or_create(
        "sensor", "mqtt", f"teamshalink_{DEVICE_ID}_presence", config_entry=pc_entry
    )
    ent_reg.async_update_entity_platform(
        restored.entity_id,
        DOMAIN,
        new_config_entry_id=pc_entry.entry_id,
        new_unique_id=f"teams_ha_link_{DEVICE_ID}_presence",
    )
    _stored(hass_storage, STEP_WAITING)
    FakeApp(hass, mqtt_mock)
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    assert await hass.config_entries.async_setup(pc_entry.entry_id)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=FEATURES))
    await hass.async_block_till_done()
    _assert_owned(hass, pc_entry)
    assert _companion(hass).name_by_user == "Werklaptop"
    assert hass_storage[STORE_KEY]["data"] == {}


@pytest.mark.parametrize(("discovery", "owned"), [(False, True), (True, False)])
async def test_restart_while_asking(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    discovery: bool,
    owned: bool,
) -> None:
    """The state after the restart says whether the user allowed it."""
    add_app_entities(hass)
    if not discovery:
        remove_app_entities(hass)
    _stored(hass_storage, STEP_ASKING)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(5, discovery=discovery))
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(pc_entry.entry_id)
    assert bool(entry.data.get(CONF_OWNS_ENTITIES)) is owned
    if owned:
        _assert_owned(hass, pc_entry)
    else:
        assert len(migration.mqtt_entities(hass, DEVICE_ID)) == len(APP_ENTITIES)
    assert hass_storage[STORE_KEY]["data"] == {}
    # Never asked again by itself.
    assert app.requests == []


# Removal.


async def test_removing_a_migrated_pc_asks_for_discovery_again(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    add_app_entities(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    assert await hass.config_entries.async_remove(pc_entry.entry_id)
    # The short-lived client gets the retained state, then asks.
    async_fire_mqtt_message(
        hass, f"{BASE}/settings/state", state(5, discovery=False), retain=True
    )
    await hass.async_block_till_done()
    assert app.requests[-1] == {"revision": 5, "changes": {"ha_discovery": True}}
    assert not er.async_entries_for_config_entry(er.async_get(hass), pc_entry.entry_id)


async def test_removing_a_legacy_pc_asks_nothing(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    add_app_entities(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await hass.config_entries.async_remove(pc_entry.entry_id)
    await hass.async_block_till_done()
    assert app.requests == []


async def test_app_data_removed_on_a_migrated_pc(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """Remove app data clears the info: the existing "PC removed" repair follows."""
    add_app_entities(hass)
    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=FEATURES))
    async_fire_mqtt_message(hass, f"{BASE}/availability", "online")
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, INFO_TOPIC, "", retain=True)
    async_fire_mqtt_message(hass, f"{BASE}/availability", "")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=PC_REMOVED_DELAY + 1))
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"pc_removed_{DEVICE_ID}")
    assert hass.states.get(old_entity_id("sensor", "presence")).state == "unavailable"


# The old MQTT device in automations.


async def test_automations_on_the_mqtt_device_are_listed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = add_app_entities(hass)
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "id": "uses_device",
                    "alias": "Uses the PC",
                    "triggers": [{"trigger": "event", "event_type": "test"}],
                    "actions": [
                        {
                            "action": "homeassistant.update_entity",
                            "target": {"device_id": device.id},
                        }
                    ],
                },
                {
                    "id": "other",
                    "alias": "Other",
                    "triggers": [{"trigger": "event", "event_type": "test"}],
                    "actions": [],
                },
            ]
        },
    )
    await hass.async_block_till_done()
    assert automations_using_mqtt_device(hass, DEVICE_ID) == ["automation.uses_the_pc"]
    assert automations_using_mqtt_device(hass, "other_pc") == []


async def test_a_migrated_entry_survives_a_reload(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """An owned entry from the start: the companion is the PC device."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TITLE,
        unique_id=DEVICE_ID,
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_PC,
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_OWNS_ENTITIES: True,
        },
    )
    await _setup(hass, entry, aioclient_mock, settings=state(discovery=False))
    assert _companion(hass).model == "Windows tray app"
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(_pc_entities(hass, entry)) == len(APP_ENTITIES)
