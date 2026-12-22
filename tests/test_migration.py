"""The migration from the app's MQTT discovery entities to this integration (#23, C)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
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

from custom_components.teams_ha_link import managed, migration
from custom_components.teams_ha_link.const import (
    CONF_DEVICE_ID,
    CONF_ENTRY_TYPE,
    CONF_OWNS_ENTITIES,
    DOMAIN,
    ENTRY_TYPE_PC,
    PC_REMOVED_DELAY,
)
from custom_components.teams_ha_link.entities import APP_ENTITIES, AppEntity
from custom_components.teams_ha_link.helpers import find_mqtt_device
from custom_components.teams_ha_link.managed import Outcome
from custom_components.teams_ha_link.migration import (
    DATA_MOVED_HERE,
    RETRY_DELAY,
    RETRY_DELAY_MAX,
    STEP_ASKING,
    STEP_MOVED,
    STEP_WAITING,
    STORE_KEY,
    STUCK_AFTER,
    automations_using_mqtt_device,
)
from homeassistant.core import CoreState, HomeAssistant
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
WAITING = f"migration_waiting_{DEVICE_ID}"


def old_entity_id(platform: str, key: str) -> str:
    return f"{platform}.teams_ha_link_{DEVICE_ID}_{key}"


def state(revision: int = 4, *, remote: bool = True, discovery: bool = True) -> str:
    return json.dumps(
        {"revision": revision, "remote_allowed": remote, "ha_discovery": discovery}
    )


def result(revision: int, /, **errors: str) -> str:
    return json.dumps({"revision": revision, "ok": not errors, "errors": errors})


def discovery_config(e: AppEntity) -> tuple[str, str]:
    """Return the topic and payload of one of the app's MQTT Discovery configs."""
    platform = str(e.platform)
    config: dict[str, Any] = {
        "name": e.key,
        "unique_id": f"teamshalink_{DEVICE_ID}_{e.key}",
        "default_entity_id": old_entity_id(platform, e.key),
        "device": {
            "identifiers": [f"teamshalink_{DEVICE_ID}"],
            "name": TITLE,
            "manufacturer": "Teams HA Link",
            "model": "Windows tray app",
        },
    }
    if platform in ("sensor", "binary_sensor", "switch"):
        config["state_topic"] = f"{BASE}/{e.key}/state"
    if platform in ("switch", "notify"):
        config["command_topic"] = f"{BASE}/{e.key}/set"
    if platform == "sensor":
        for field, value in (
            ("device_class", e.device_class),
            ("state_class", e.state_class),
            ("unit_of_measurement", e.unit),
            ("options", list(e.options) if e.options else None),
        ):
            if value is not None:
                config[field] = value
    topic = f"homeassistant/{platform}/teamshalink_{DEVICE_ID}/{e.key}/config"
    return topic, json.dumps(config)


async def discover_app_entities(hass: HomeAssistant) -> dr.DeviceEntry:
    """Publish the app's discovery configs: real MQTT entities and device."""
    for e in APP_ENTITIES:
        async_fire_mqtt_message(hass, *discovery_config(e))
    await hass.async_block_till_done()
    (device,) = dr.async_get(hass).async_get_devices(
        identifiers={("mqtt", f"teamshalink_{DEVICE_ID}")}
    )
    assert len(migration.mqtt_entities(hass, DEVICE_ID)) == len(APP_ENTITIES)
    return device


def clear_app_discovery(hass: HomeAssistant) -> None:
    """What the app does when it turns discovery off: clear its configs."""
    for e in APP_ENTITIES:
        async_fire_mqtt_message(hass, discovery_config(e)[0], "")


def register_app_entities(hass: HomeAssistant) -> dr.DeviceEntry:
    """Register the app's device and entities without loading them.

    As left in the registry when the app cleared its configs while Home Assistant was
    down, or as on disk before a crash.
    """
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


def remove_registered_app_entities(hass: HomeAssistant) -> None:
    """Remove what `register_app_entities` registered, as MQTT does."""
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


def registry_ids(hass: HomeAssistant) -> dict[str, str]:
    """Return {entity_id: registry id} of the app's entities, live or deleted."""
    ent_reg = er.async_get(hass)
    ids = {
        e.entity_id: e.id
        for e in ent_reg.deleted_entities.values()
        if e.unique_id.startswith(
            (f"teamshalink_{DEVICE_ID}_", f"{DOMAIN}_{DEVICE_ID}_")
        )
    }
    ids.update(
        {
            e.entity_id: e.id
            for e in ent_reg.entities.values()
            if e.unique_id.startswith(
                (f"teamshalink_{DEVICE_ID}_", f"{DOMAIN}_{DEVICE_ID}_")
            )
        }
    )
    return ids


class FakeApp:
    """Answers `settings/set` like the app, and clears its discovery like MQTT."""

    def __init__(
        self,
        hass: HomeAssistant,
        mqtt_mock: MqttMockHAClient,
        *,
        allow: bool = True,
        remove: Callable[[HomeAssistant], None] | None = clear_app_discovery,
        also: Any = None,
        state_delay: float | None = None,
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
            later: list[Any] = []
            if allow:
                steps.append(("result", result(rev + 1)))
                # `state_delay`: the state comes after Home Assistant stopped waiting.
                done = later if state_delay is not None else steps
                done.append(("settings/state", state(rev + 1, discovery=value)))
                if remove is not None and value is False:
                    done.append(lambda: remove(hass))
                if also is not None:
                    done.append(also)
            else:
                steps.append(("result", result(rev, request="declined")))
            run(steps)
            if later:
                hass.loop.call_later(state_delay or 0.0, run, later)

        def run(group: list[Any]) -> None:
            for step in group:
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


def _assert_same_ids(hass: HomeAssistant, before: dict[str, str]) -> None:
    """Every entity kept its entity_id and registry id (UUID)."""
    ent_reg = er.async_get(hass)
    assert len(before) == len(APP_ENTITIES)
    for entity_id, registry_id in before.items():
        entry = ent_reg.async_get(entity_id)
        assert entry is not None, entity_id
        assert entry.platform == DOMAIN, entity_id
        assert entry.id == registry_id, entity_id


async def _forget_moved_record(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """The `moved` record stays in this process, also long after the move.

    Only a setup in a later process with nothing left to move (the entity registry on
    disk has the move) forgets it: simulated by dropping this process's mark and
    reloading the entry.
    """
    assert hass_storage[STORE_KEY]["data"][DEVICE_ID]["step"] == STEP_MOVED
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=3600))
    await hass.async_block_till_done()
    assert hass_storage[STORE_KEY]["data"][DEVICE_ID]["step"] == STEP_MOVED
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass_storage[STORE_KEY]["data"][DEVICE_ID]["step"] == STEP_MOVED
    # A later process: the device settings the user changed since then stay.
    dr.async_get(hass).async_update_device(_companion(hass).id, name_by_user="Nieuw")
    hass.data[DATA_MOVED_HERE].clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass_storage[STORE_KEY]["data"] == {}
    assert _companion(hass).name_by_user == "Nieuw"


async def _retry(hass: HomeAssistant) -> None:
    """Let a planned retry of the migration run."""
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=RETRY_DELAY + 1))
    await hass.async_block_till_done(wait_background_tasks=True)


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
    await discover_app_entities(hass)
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
    hass_storage: dict[str, Any],
) -> None:
    mqtt_device = await discover_app_entities(hass)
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
    # MQTT itself removed its entities: nothing was removed here, nothing re-published.
    # Since Home Assistant 2026.12 MQTT clears the discovery topic of a disabled entity
    # it removes (the camera here) with an empty retained payload; the app had already
    # cleared it. Nothing else is published there.
    camera_topic = (
        f"homeassistant/binary_sensor/teamshalink_{DEVICE_ID}/camera_in_use/config"
    )
    assert not [
        c
        for c in mqtt_mock.async_publish.call_args_list
        if c.args[0].startswith("homeassistant/")
        and (c.args[0] != camera_topic or c.args[1])
    ]
    await _forget_moved_record(hass, hass_storage)


async def test_fallback_without_a_deleted_entry(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """An entity whose deleted entry is gone is created anew with its old entity_id."""
    await discover_app_entities(hass)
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
    register_app_entities(hass)
    presence = old_entity_id("sensor", "presence")
    hass.states.async_set(presence, "busy")

    def state_goes_later() -> None:
        hass.loop.call_later(0.2, hass.states.async_remove, presence)

    FakeApp(
        hass, mqtt_mock, remove=remove_registered_app_entities, also=state_goes_later
    )
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    _assert_owned(hass, pc_entry)


async def test_loaded_leftovers_are_never_removed_here(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """MQTT entities that are still loaded keep their discovery config: wait.

    Stale entries (no live state) are removed after the timeout; see
    `test_discovery_already_off_in_the_app`.
    """
    await discover_app_entities(hass)
    before = registry_ids(hass)
    FakeApp(hass, mqtt_mock, remove=None)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.MIGRATION_INCOMPLETE
    assert len(migration.mqtt_entities(hass, DEVICE_ID)) == len(APP_ENTITIES)
    assert not [
        c
        for c in mqtt_mock.async_publish.call_args_list
        if c.args[0].startswith("homeassistant/")
    ]
    # The app clears its configs after all: the retry finishes.
    clear_app_discovery(hass)
    await hass.async_block_till_done()
    await _retry(hass)
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)


class Clock:
    """The migration's clock for the wait on loaded entities, moved by hand.

    Not freezegun: that also stops the event loop's clock, and with it the real
    (shortened) timeouts the migration awaits.
    """

    def __init__(self) -> None:
        self.now = utcnow()

    async def tick(self, hass: HomeAssistant, seconds: float) -> None:
        """Let `seconds` pass, and any retry planned within them run."""
        self.now += timedelta(seconds=seconds)
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
def clock() -> Any:
    clock = Clock()
    with patch.object(migration, "utcnow", lambda: clock.now):
        yield clock


def _assert_mqtt_untouched(hass: HomeAssistant, mqtt_mock: MqttMockHAClient) -> None:
    """The safety net: loaded MQTT entities stay, and their configs are not cleared."""
    assert len(migration.mqtt_entities(hass, DEVICE_ID)) == len(APP_ENTITIES)
    assert not [
        c
        for c in mqtt_mock.async_publish.call_args_list
        if c.args[0].startswith("homeassistant/")
    ]


async def test_waiting_on_loaded_entities_after_a_click_raises_a_repair(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    clock: Clock,
) -> None:
    """#29: the app said yes, but MQTT keeps its entities loaded (a retained config)."""
    await discover_app_entities(hass)
    before = registry_ids(hass)
    FakeApp(hass, mqtt_mock, remove=None)
    await _setup(hass, pc_entry, aioclient_mock)
    issues = ir.async_get(hass)
    assert await _migrate(hass, pc_entry) is Outcome.MIGRATION_INCOMPLETE
    assert issues.async_get_issue(DOMAIN, WAITING) is None

    # Still waiting at the first retry, before the threshold: no repair yet.
    await clock.tick(hass, RETRY_DELAY + 1)
    assert issues.async_get_issue(DOMAIN, WAITING) is None
    _assert_mqtt_untouched(hass, mqtt_mock)

    # The first retry after the threshold raises it, and still removes nothing.
    await clock.tick(hass, STUCK_AFTER)
    issue = issues.async_get_issue(DOMAIN, WAITING)
    assert issue is not None
    assert not issue.is_fixable
    assert not issue.is_persistent
    assert issue.translation_key == "migration_waiting"
    placeholders = issue.translation_placeholders
    assert placeholders["title"] == TITLE
    assert placeholders["device_id"] == DEVICE_ID
    listed = placeholders["entities"].split("\n")
    assert len(listed) == 6
    assert listed[-1] == f"- … (+{len(APP_ENTITIES) - 5})"
    _assert_mqtt_untouched(hass, mqtt_mock)
    assert CONF_OWNS_ENTITIES not in pc_entry.data

    # The way out: the leftover configs are cleared. The next retry finishes, and the
    # repair goes.
    clear_app_discovery(hass)
    await hass.async_block_till_done()
    await clock.tick(hass, RETRY_DELAY_MAX)
    assert issues.async_get_issue(DOMAIN, WAITING) is None
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)


async def test_waiting_on_loaded_entities_by_itself_raises_a_repair(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    clock: Clock,
) -> None:
    """#29, automatic path: discovery already off in the app, no click, no other repair."""
    await discover_app_entities(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(discovery=False))
    await hass.async_block_till_done(wait_background_tasks=True)
    issues = ir.async_get(hass)
    assert pc_entry.runtime_data.migration.record["step"] == STEP_WAITING
    assert issues.async_get_issue(DOMAIN, MIGRATE) is None
    assert issues.async_get_issue(DOMAIN, WAITING) is None

    await clock.tick(hass, RETRY_DELAY + 1)
    assert issues.async_get_issue(DOMAIN, WAITING) is None
    await clock.tick(hass, STUCK_AFTER)
    assert issues.async_get_issue(DOMAIN, WAITING) is not None
    _assert_mqtt_untouched(hass, mqtt_mock)
    assert app.requests == []

    # Unloading the entry clears it; the record stays for the next setup.
    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, WAITING) is None
    _assert_mqtt_untouched(hass, mqtt_mock)


async def test_waiting_repair_goes_when_discovery_is_back_on(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    clock: Clock,
) -> None:
    """Discovery on again: MQTT's entities are wanted now, so the migration is not stuck."""
    await discover_app_entities(hass)
    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(discovery=False))
    await hass.async_block_till_done(wait_background_tasks=True)
    await clock.tick(hass, RETRY_DELAY + 1)
    await clock.tick(hass, STUCK_AFTER)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, WAITING) is not None

    async_fire_mqtt_message(hass, f"{BASE}/settings/state", state(10, discovery=True))
    await hass.async_block_till_done()
    await clock.tick(hass, RETRY_DELAY_MAX)
    assert issues.async_get_issue(DOMAIN, WAITING) is None
    assert issues.async_get_issue(DOMAIN, MIGRATE) is not None


async def test_waiting_repair_goes_with_the_entry(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    clock: Clock,
) -> None:
    await discover_app_entities(hass)
    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(discovery=False))
    await hass.async_block_till_done(wait_background_tasks=True)
    await clock.tick(hass, RETRY_DELAY + 1)
    await clock.tick(hass, STUCK_AFTER)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, WAITING) is not None

    await hass.config_entries.async_remove(pc_entry.entry_id)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, WAITING) is None
    _assert_mqtt_untouched(hass, mqtt_mock)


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
    await discover_app_entities(hass)
    if app is not None:
        FakeApp(hass, mqtt_mock, **app)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is expected
    assert CONF_OWNS_ENTITIES not in pc_entry.data
    assert len(migration.mqtt_entities(hass, DEVICE_ID)) == len(APP_ENTITIES)
    # The record stays until the settings state decides (a late answer, B1).
    assert pc_entry.runtime_data.migration.record["step"] == STEP_ASKING
    assert ir.async_get(hass).async_get_issue(DOMAIN, MIGRATE) is not None
    # The app's next state still shows discovery on: still legacy, and the record
    # (with the device settings) stays in case Allow comes after all.
    async_fire_mqtt_message(hass, f"{BASE}/settings/state", state(7))
    await hass.async_block_till_done()
    assert pc_entry.runtime_data.migration.record["step"] == STEP_ASKING
    assert CONF_OWNS_ENTITIES not in pc_entry.data
    assert len(migration.mqtt_entities(hass, DEVICE_ID)) == len(APP_ENTITIES)


async def test_app_without_settings_state(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """Offline (or never published its settings): nothing is asked."""
    await discover_app_entities(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=None)
    assert await _migrate(hass, pc_entry) is Outcome.NO_STATE
    assert app.requests == []
    assert CONF_OWNS_ENTITIES not in pc_entry.data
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
    await discover_app_entities(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, features=features)
    assert ir.async_get(hass).async_get_issue(DOMAIN, MIGRATE) is None
    assert await _migrate(hass, pc_entry) is Outcome.INVALID
    assert app.requests == []


# Interrupted migrations.


def _stored(
    hass_storage: dict[str, Any], step: str, device: dict[str, Any] | None = None
) -> None:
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
                "device": device
                or {"area_id": None, "name_by_user": "Werklaptop", "labels": []},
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
    await discover_app_entities(hass)
    before = registry_ids(hass)
    clear_app_discovery(hass)
    await hass.async_block_till_done()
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
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=None)
    # Unknown is not "off": nothing moves before the app's retained state is seen.
    assert CONF_OWNS_ENTITIES not in pc_entry.data
    async_fire_mqtt_message(
        hass, f"{BASE}/settings/state", state(5, discovery=False), retain=True
    )
    await hass.async_block_till_done()
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)
    assert _companion(hass).name_by_user == "Werklaptop"
    assert app.requests == []
    await _forget_moved_record(hass, hass_storage)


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
    await discover_app_entities(hass)
    if not discovery:
        clear_app_discovery(hass)
        await hass.async_block_till_done()
    _stored(hass_storage, STEP_ASKING)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(5, discovery=discovery))
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(pc_entry.entry_id)
    assert bool(entry.data.get(CONF_OWNS_ENTITIES)) is owned
    if owned:
        _assert_owned(hass, pc_entry)
        await _forget_moved_record(hass, hass_storage)
    else:
        assert len(migration.mqtt_entities(hass, DEVICE_ID)) == len(APP_ENTITIES)
        assert hass_storage[STORE_KEY]["data"][DEVICE_ID]["step"] == STEP_ASKING
    # Never asked again by itself.
    assert app.requests == []


# B1: a PC whose MQTT entities are already gone keeps their registry ids and settings.


@pytest.mark.parametrize("left", ["deleted", "stale"])
async def test_discovery_already_off_in_the_app(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    left: str,
) -> None:
    """Discovery turned off in the app's window, without the repair.

    `deleted`: MQTT removed the entities while Home Assistant ran. `stale`: the app
    cleared its configs while Home Assistant was down, so MQTT never removed them.
    """
    if left == "deleted":
        await discover_app_entities(hass)
        presence = old_entity_id("sensor", "presence")
        er.async_get(hass).async_update_entity(presence, name="Teams-status")
        clear_app_discovery(hass)
        await hass.async_block_till_done()
        assert not migration.mqtt_entities(hass, DEVICE_ID)
    else:
        register_app_entities(hass)
        presence = old_entity_id("sensor", "presence")
        er.async_get(hass).async_update_entity(presence, name="Teams-status")
    before = registry_ids(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(discovery=False))
    # `stale`: removed here after the removal timeout.
    await hass.async_block_till_done(wait_background_tasks=True)
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)
    assert er.async_get(hass).async_get(presence).name == "Teams-status"
    assert app.requests == []
    await _forget_moved_record(hass, hass_storage)


@pytest.mark.parametrize("outcome", [Outcome.NOT_APPLIED, Outcome.NO_ANSWER])
async def test_late_answer_still_keeps_the_ids(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    outcome: Outcome,
) -> None:
    """The app turned discovery off after Home Assistant stopped waiting."""
    mqtt_device = await discover_app_entities(hass)
    dr.async_get(hass).async_update_device(mqtt_device.id, name_by_user="Werklaptop")
    before = registry_ids(hass)
    if outcome is Outcome.NOT_APPLIED:
        FakeApp(hass, mqtt_mock, state_delay=1.0)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is outcome
    assert pc_entry.runtime_data.migration.record["step"] == STEP_ASKING
    if outcome is Outcome.NO_ANSWER:
        # Allowed on the PC, but the answer got lost: the state still says so.
        async_fire_mqtt_message(
            hass, f"{BASE}/settings/state", state(9, discovery=False)
        )
        clear_app_discovery(hass)
    else:
        await asyncio.sleep(1.2)
    await hass.async_block_till_done()
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)
    # The device was recorded before the question.
    assert _companion(hass).name_by_user == "Werklaptop"
    await _forget_moved_record(hass, hass_storage)


async def test_allowed_after_a_restart_while_asking(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """A restart while asking (discovery still on), then Allow came after all."""
    mqtt_device = await discover_app_entities(hass)
    office = ar.async_get(hass).async_create("Kantoor")
    dr.async_get(hass).async_update_device(
        mqtt_device.id, area_id=office.id, name_by_user="Werkpc"
    )
    before = registry_ids(hass)
    _stored(hass_storage, STEP_ASKING)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(5))
    # The record stays, refreshed from the MQTT device.
    record = hass_storage[STORE_KEY]["data"][DEVICE_ID]
    assert record["step"] == STEP_ASKING
    assert record["device"]["name_by_user"] == "Werkpc"
    async_fire_mqtt_message(hass, f"{BASE}/settings/state", state(6, discovery=False))
    clear_app_discovery(hass)
    await hass.async_block_till_done()
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)
    assert _companion(hass).name_by_user == "Werkpc"
    assert _companion(hass).area_id == office.id


async def test_allow_after_no_answer_and_a_state_with_discovery_on(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """No answer, a state that still says on, then Allow: the device settings stay."""
    mqtt_device = await discover_app_entities(hass)
    office = ar.async_get(hass).async_create("Kantoor")
    work = lr.async_get(hass).async_create("Werk")
    dr.async_get(hass).async_update_device(
        mqtt_device.id,
        area_id=office.id,
        name_by_user="Werkpc",
        labels={work.label_id},
    )
    before = registry_ids(hass)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.NO_ANSWER
    async_fire_mqtt_message(hass, f"{BASE}/settings/state", state(7))
    await hass.async_block_till_done()
    assert pc_entry.runtime_data.migration.record["step"] == STEP_ASKING
    # Allow after all: MQTT removes the device before anything else happens.
    clear_app_discovery(hass)
    await hass.async_block_till_done()
    assert find_mqtt_device(hass, DEVICE_ID) is None
    async_fire_mqtt_message(hass, f"{BASE}/settings/state", state(8, discovery=False))
    await hass.async_block_till_done()
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)
    companion = _companion(hass)
    assert (companion.name_by_user, companion.area_id, companion.labels) == (
        "Werkpc",
        office.id,
        {work.label_id},
    )


@pytest.mark.parametrize("registry_on_disk", ["deleted", "stale"])
async def test_crash_right_after_the_move(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    registry_on_disk: str,
) -> None:
    """The Store says `moved`, but neither the registry nor the entry were saved.

    The entity registry saves 10 s after a change, the config entries 1 s after:
    on disk the entities are still removed MQTT entries (`deleted`), or still MQTT
    entries (`stale`, the removal was not saved either).
    """
    register_app_entities(hass)
    before = registry_ids(hass)
    if registry_on_disk == "deleted":
        remove_registered_app_entities(hass)
    _stored(hass_storage, STEP_MOVED)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(discovery=False))
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)
    assert _companion(hass).name_by_user == "Werklaptop"
    assert app.requests == []
    await _forget_moved_record(hass, hass_storage)


async def test_moved_record_outlives_a_slow_registry_save(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """While Home Assistant starts, the entity registry saves only after 180 s.

    The record must still be there then: a crash before that save is recovered from
    it at the next start (`test_crash_right_after_the_move`).
    """
    await discover_app_entities(hass)
    before = registry_ids(hass)
    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    hass.set_state(CoreState.starting)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=200))
    await hass.async_block_till_done()
    assert hass_storage[STORE_KEY]["data"][DEVICE_ID]["step"] == STEP_MOVED
    hass.set_state(CoreState.running)
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)
    await _forget_moved_record(hass, hass_storage)


# B2: a second click continues the record, it never starts a new one.


class _MoveFails:
    """Make the platform move fail once, at the 12th entity."""

    def __init__(self) -> None:
        self.calls = 0
        self.original = er.EntityRegistry.async_update_entity_platform

    def __call__(self, ent_reg: er.EntityRegistry, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if self.calls == 12:
            raise RuntimeError("boom")
        return self.original(ent_reg, *args, **kwargs)


@pytest.mark.parametrize("then", ["click_again", "retry_by_itself"])
async def test_error_during_the_move_keeps_every_id(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    then: str,
) -> None:
    mqtt_device = await discover_app_entities(hass)
    office = ar.async_get(hass).async_create("Kantoor")
    dr.async_get(hass).async_update_device(
        mqtt_device.id, area_id=office.id, name_by_user="Werklaptop"
    )
    before = registry_ids(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    with patch.object(er.EntityRegistry, "async_update_entity_platform", _MoveFails()):
        assert await _migrate(hass, pc_entry) is Outcome.MIGRATION_INCOMPLETE
    assert CONF_OWNS_ENTITIES not in pc_entry.data
    assert pc_entry.runtime_data.migration.record["step"] == STEP_WAITING
    # The MQTT device is gone by now; the record still has its settings.
    assert find_mqtt_device(hass, DEVICE_ID) is None
    if then == "click_again":
        assert await _migrate(hass, pc_entry) is Outcome.OK
    else:
        await _retry(hass)
    await hass.async_block_till_done()
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)
    assert _companion(hass).name_by_user == "Werklaptop"
    assert _companion(hass).area_id == office.id
    # Discovery was already off: the second click asked nothing.
    assert len(app.requests) == 1


# An entry that unloads or is removed stops its migration.


def _assert_stopped(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nothing moved, no record came back, and no retry runs."""
    assert hass.config_entries.async_get_entry(entry.entry_id) is None
    assert hass_storage[STORE_KEY]["data"] == {}
    assert not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert "Moving the entities" not in caplog.text
    assert "continues by itself" not in caplog.text
    assert "unknown config entry" not in caplog.text


async def test_removing_the_entry_while_the_app_is_asked(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The user allows it on the PC, but removed the PC's entry meanwhile."""
    await discover_app_entities(hass)
    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    pc_migration = pc_entry.runtime_data.migration
    settings = pc_entry.runtime_data.settings
    ask = settings.async_request_discovery_off

    async def ask_then_remove() -> Outcome:
        outcome = await ask()
        assert await hass.config_entries.async_remove(pc_entry.entry_id)
        return outcome

    with patch.object(settings, "async_request_discovery_off", ask_then_remove):
        assert await pc_migration.async_migrate() is Outcome.MIGRATION_INCOMPLETE
    await hass.async_block_till_done()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=RETRY_DELAY_MAX * 2))
    await hass.async_block_till_done(wait_background_tasks=True)
    _assert_stopped(hass, pc_entry, hass_storage, caplog)
    # The app's own discovery change is the user's; its MQTT entries stay deleted.
    assert migration.deleted_mqtt_entities(hass, DEVICE_ID)


async def test_removing_the_entry_while_waiting_for_mqtt(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Removed during the waits before the move: nothing is linked to the gone entry."""
    await discover_app_entities(hass)
    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    pc_migration = pc_entry.runtime_data.migration

    async def remove_meanwhile(record: dict[str, Any]) -> bool:
        assert await hass.config_entries.async_remove(pc_entry.entry_id)
        return True

    with patch.object(pc_migration, "_async_wait_for_states_gone", remove_meanwhile):
        assert await pc_migration.async_migrate() is Outcome.MIGRATION_INCOMPLETE
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=RETRY_DELAY_MAX * 2))
    await hass.async_block_till_done(wait_background_tasks=True)
    _assert_stopped(hass, pc_entry, hass_storage, caplog)
    # A stopped migration does not start again.
    await pc_migration.async_resume()
    _assert_stopped(hass, pc_entry, hass_storage, caplog)


async def test_removing_the_entry_while_waiting_for_mqtt_removes_nothing(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Removed while waiting for MQTT: its stale state never removes MQTT entities.

    The stopped migration no longer follows the settings state, so discovery may be
    back on by now; removing would make MQTT clear a fresh discovery config.
    """
    register_app_entities(hass)

    def remove_entry_soon() -> None:
        hass.loop.call_later(
            0.1,
            lambda: hass.async_create_task(
                hass.config_entries.async_remove(pc_entry.entry_id)
            ),
        )

    FakeApp(hass, mqtt_mock, remove=None, also=remove_entry_soon)
    await _setup(hass, pc_entry, aioclient_mock)
    pc_migration = pc_entry.runtime_data.migration
    assert await pc_migration.async_migrate() is Outcome.MIGRATION_INCOMPLETE
    await hass.async_block_till_done(wait_background_tasks=True)
    _assert_stopped(hass, pc_entry, hass_storage, caplog)
    assert len(migration.mqtt_entities(hass, DEVICE_ID)) == len(APP_ENTITIES)
    assert "removing them here" not in caplog.text


async def test_moved_record_is_saved_even_if_cancelled(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """A cancel right after the move still saves the `moved` step."""
    await discover_app_entities(hass)
    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    pc_migration = pc_entry.runtime_data.migration
    store = pc_migration.store
    save = store.async_set
    saving = asyncio.Event()
    release = asyncio.Event()

    async def slow_save(device_id: str, record: dict[str, Any] | None) -> None:
        if migration.record_step(record) == STEP_MOVED:
            saving.set()
            await release.wait()
        await save(device_id, record)

    def saved_step() -> str | None:
        return hass_storage[STORE_KEY]["data"].get(DEVICE_ID, {}).get("step")

    with patch.object(store, "async_set", slow_save):
        task = hass.async_create_task(pc_migration.async_migrate())
        await saving.wait()
        assert saved_step() == STEP_WAITING
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        async with asyncio.timeout(5):
            while saved_step() != STEP_MOVED:
                await asyncio.sleep(0.01)
    assert hass.config_entries.async_get_entry(pc_entry.entry_id).data[
        CONF_OWNS_ENTITIES
    ]


# M1/M2: never a new entity_id, never removing live MQTT entities.


async def test_a_state_that_stays_stops_the_move(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Moving with a state on the old entity_id would give it a new one (`_2`)."""
    register_app_entities(hass)
    before = registry_ids(hass)
    presence = old_entity_id("sensor", "presence")
    hass.states.async_set(presence, "busy")
    FakeApp(hass, mqtt_mock, remove=remove_registered_app_entities)
    await _setup(hass, pc_entry, aioclient_mock)
    with patch.object(migration, "STATES_TIMEOUT", 0.2):
        assert await _migrate(hass, pc_entry) is Outcome.MIGRATION_INCOMPLETE
    assert CONF_OWNS_ENTITIES not in pc_entry.data
    assert pc_entry.runtime_data.migration.record["step"] == STEP_WAITING
    # Nothing moved.
    assert not _pc_entities(hass, pc_entry)
    hass.states.async_remove(presence)
    # A retry while a click holds the lock is planned again, not lost.
    lock = pc_entry.runtime_data.migration._lock
    await lock.acquire()
    await _retry(hass)
    assert CONF_OWNS_ENTITIES not in pc_entry.data
    lock.release()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=3600))
    await hass.async_block_till_done(wait_background_tasks=True)
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)


def _discovery_on_again(hass: HomeAssistant, *, rediscover: bool) -> None:
    async_fire_mqtt_message(hass, f"{BASE}/settings/state", state(9))
    if rediscover:
        for e in APP_ENTITIES:
            async_fire_mqtt_message(hass, *discovery_config(e))


@pytest.mark.parametrize("rediscover", [False, True])
async def test_discovery_back_on_before_the_move(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    rediscover: bool,
) -> None:
    """Turned back on in the app while the migration waits: MQTT keeps its entities.

    Without rediscover the app has not cleared its configs yet: removing the loaded
    MQTT entities after the removal timeout would also clear them. With rediscover
    MQTT restored its deleted entries after it removed them: moving now would give
    the moved entities `_2`.
    """
    await discover_app_entities(hass)
    before = registry_ids(hass)
    original = migration.PcMigration._async_wait_for_states_gone

    async def back_on_while_waiting(self: Any, record: dict[str, Any]) -> bool:
        _discovery_on_again(hass, rediscover=True)
        await hass.async_block_till_done()
        return await original(self, record)

    if rediscover:
        FakeApp(hass, mqtt_mock)
        waiting = patch.object(
            migration.PcMigration,
            "_async_wait_for_states_gone",
            back_on_while_waiting,
        )
    else:
        FakeApp(
            hass,
            mqtt_mock,
            remove=None,
            # While the migration waits for MQTT to remove its entities.
            also=lambda: hass.loop.call_later(
                0.2, lambda: _discovery_on_again(hass, rediscover=False)
            ),
        )
        waiting = patch.object(migration, "STATES_POLL", 0.01)
    await _setup(hass, pc_entry, aioclient_mock)
    with waiting:
        assert await _migrate(hass, pc_entry) is Outcome.MIGRATION_INCOMPLETE
    await hass.async_block_till_done()
    assert CONF_OWNS_ENTITIES not in pc_entry.data
    assert pc_entry.runtime_data.migration.record["step"] == STEP_WAITING
    assert not _pc_entities(hass, pc_entry)
    # MQTT's entities are there with their own ids, and nothing cleared their configs.
    ent_reg = er.async_get(hass)
    for entity_id, registry_id in before.items():
        entry = ent_reg.async_get(entity_id)
        assert entry is not None, entity_id
        assert (entry.platform, entry.id) == ("mqtt", registry_id)
    assert not [
        c
        for c in mqtt_mock.async_publish.call_args_list
        if c.args[0].startswith("homeassistant/")
    ]
    # A retry while discovery is on changes nothing.
    await _retry(hass)
    assert CONF_OWNS_ENTITIES not in pc_entry.data
    # Turned off again in the app: the migration finishes, with the same ids.
    async_fire_mqtt_message(hass, f"{BASE}/settings/state", state(10, discovery=False))
    clear_app_discovery(hass)
    await hass.async_block_till_done()
    _assert_owned(hass, pc_entry)
    _assert_same_ids(hass, before)


# The device.


async def test_device_settings_that_are_gone_are_skipped(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A removed area or label does not cost the name or the other labels."""
    register_app_entities(hass)
    remove_registered_app_entities(hass)
    work = lr.async_get(hass).async_create("Werk")
    _stored(
        hass_storage,
        STEP_WAITING,
        {
            "area_id": "removed_area",
            "name_by_user": "Werklaptop",
            "labels": [work.label_id, "removed_label"],
        },
    )
    await _setup(hass, pc_entry, aioclient_mock, settings=state(discovery=False))
    _assert_owned(hass, pc_entry)
    companion = _companion(hass)
    assert companion.name_by_user == "Werklaptop"
    assert companion.labels == {work.label_id}
    assert companion.area_id is None
    assert "remove_config_entry_id" not in caplog.text


async def test_a_disabled_pc_stays_disabled(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    mqtt_device = await discover_app_entities(hass)
    camera = old_entity_id("binary_sensor", "camera_in_use")
    er.async_get(hass).async_update_entity(
        camera, disabled_by=er.RegistryEntryDisabler.USER
    )
    dr.async_get(hass).async_update_device(
        mqtt_device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()
    FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    _assert_owned(hass, pc_entry)
    assert _companion(hass).disabled_by is dr.DeviceEntryDisabler.USER
    ent_reg = er.async_get(hass)
    for entry in _pc_entities(hass, pc_entry):
        expected = (
            er.RegistryEntryDisabler.USER
            if entry.entity_id == camera
            else er.RegistryEntryDisabler.DEVICE
        )
        assert ent_reg.async_get(entry.entity_id).disabled_by is expected


# Removal.


async def test_removing_a_migrated_pc_asks_for_discovery_again(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    await discover_app_entities(hass)
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock)
    assert await _migrate(hass, pc_entry) is Outcome.OK
    assert await hass.config_entries.async_remove(pc_entry.entry_id)
    # The `moved` record goes with the entry.
    assert hass_storage[STORE_KEY]["data"] == {}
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
    await discover_app_entities(hass)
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
    await discover_app_entities(hass)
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
    device = await discover_app_entities(hass)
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
