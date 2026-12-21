"""Migration of a PC from the app's MQTT discovery entities to this integration (#23).

After the user clicks "Migrate now" and allows it on the PC, the app turns its MQTT
discovery off and clears its discovery configs. MQTT then removes its entities from the
entity registry; Home Assistant keeps each one as a `DeletedRegistryEntry` with everything
the user set: the registry id, entity_id, name, icon, area, labels, categories, aliases,
options (display precision, exposure to Assist and the voice assistants), and disabled or
hidden by the user. For each entity this module then, in one callback without an await in
between:

1. restores that deleted entry with `async_get_or_create(domain, "mqtt", <old unique_id>)`
   (restoring is unconditional for the same domain, platform and unique_id), linked to our
   config entry and companion device; nothing loads it, because MQTT no longer has a
   discovery config for it and its registry hooks were removed with the entity;
2. moves it to this integration with `async_update_entity_platform` and the unique_id
   `teams_ha_link_<id>_<key>` (allowed because it is not loaded).

The entity therefore keeps its registry id, so device triggers, conditions and actions that
refer to the entity keep working, and its entity_id, so the recorder (which only reacts to
an entity_id rename) keeps one continuous history and long-term statistics: unit, device
class and state class are those of the app (see entities.py). An entity without a deleted
entry (removed by the user meanwhile) is created anew with its old object id.

Checked in the Home Assistant 2026.12.3 source: `helpers/entity_registry.py`
(`async_remove` keeps the full entry in `deleted_entities`; `async_get_or_create` restores
it; `_entity_id_available` ignores deleted entries; `async_update_entity_platform` only
refuses loaded entities), `components/mqtt/entity.py` (the registry hook of a removed
entity is dropped; it only acts on `remove`), `components/mqtt/util.py`
(`async_cleanup_device_registry`) and `components/recorder/entity_registry.py`.

The steps per PC are kept in a Store so that a restart in between finishes the migration:
`legacy` (no record) → `asking` → `waiting_for_removal` → `owned` (`owns_entities` in the
entry data, record removed). Every step can run again without duplicates.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback, split_entity_id
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import CONF_OWNS_ENTITIES, DOMAIN, MQTT_DOMAIN
from .entities import ENTITIES_BY_KEY, unique_id, unknown_features
from .helpers import companion_device_identifier, find_mqtt_device, mqtt_unique_id
from .managed import Outcome, supports_managed_discovery

if TYPE_CHECKING:
    from . import PcData

_LOGGER = logging.getLogger(__name__)

STORE_VERSION: Final = 1
STORE_KEY: Final = f"{DOMAIN}.migration"
DATA_STORE: HassKey[MigrationStore] = HassKey(f"{DOMAIN}_migration_store")

STEP_ASKING: Final = "asking"
STEP_WAITING: Final = "waiting_for_removal"

# Seconds to wait for MQTT to remove the app's entities after the app cleared its
# discovery configs; what is left after that is removed here.
REMOVAL_TIMEOUT: Final = 30.0
# Seconds to wait, after the registry entries are gone, for their states to go: the entity
# is removed in a task after its registry entry, and an entity_id with a state is not
# available, so restoring it earlier would give `_2`.
STATES_TIMEOUT: Final = 10.0
STATES_POLL: Final = 0.1


class MigrationStore:
    """The migration records of all PCs, saved at once on every change."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise; call `async_load` before use."""
        self._store: Store[dict[str, dict[str, Any]]] = Store(
            hass, STORE_VERSION, STORE_KEY
        )
        self._data: dict[str, dict[str, Any]] = {}

    async def async_load(self) -> None:
        """Load the records."""
        data = await self._store.async_load()
        self._data = data if isinstance(data, dict) else {}

    def get(self, device_id: str) -> dict[str, Any] | None:
        """Return the record of one PC, or None (legacy or owned)."""
        record = self._data.get(device_id)
        return record if isinstance(record, dict) else None

    async def async_set(self, device_id: str, record: dict[str, Any] | None) -> None:
        """Set or remove the record of one PC and save it right away."""
        if record is None:
            self._data.pop(device_id, None)
        else:
            self._data[device_id] = record
        await self._store.async_save(self._data)


async def async_get_migration_store(hass: HomeAssistant) -> MigrationStore:
    """Return the loaded migration store, loading it once."""
    if (store := hass.data.get(DATA_STORE)) is None:
        store = MigrationStore(hass)
        await store.async_load()
        hass.data.setdefault(DATA_STORE, store)
        store = hass.data[DATA_STORE]
    return store


def _known_mqtt_unique_ids(device_id: str) -> dict[str, str]:
    """Return {MQTT unique_id: key} for every entity this integration knows."""
    return {mqtt_unique_id(device_id, key): key for key in ENTITIES_BY_KEY}


def mqtt_entities(hass: HomeAssistant, device_id: str) -> dict[str, str]:
    """Return {key: entity_id} of the app's MQTT entities of one PC that still exist."""
    ent_reg = er.async_get(hass)
    known = _known_mqtt_unique_ids(device_id)
    return {
        known[entry.unique_id]: entry.entity_id
        for entry in ent_reg.entities.values()
        if entry.platform == MQTT_DOMAIN and entry.unique_id in known
    }


def automations_using_mqtt_device(hass: HomeAssistant, device_id: str) -> list[str]:
    """Return automations and scripts that refer to the app's MQTT device (read only).

    That device goes away with the migration, so their device triggers, conditions and
    actions on it stop working.
    """
    if (device := find_mqtt_device(hass, device_id)) is None:
        return []
    # Imported here: automation and script are optional (after_dependencies).
    from homeassistant.components.automation import automations_with_device  # noqa: PLC0415
    from homeassistant.components.script import scripts_with_device  # noqa: PLC0415

    return sorted(
        {
            *automations_with_device(hass, device.id),
            *scripts_with_device(hass, device.id),
        }
    )


class PcMigration:
    """The migration of one PC; see the module docstring."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        data: PcData,
        store: MigrationStore,
    ) -> None:
        """Initialise for one loaded PC entry."""
        self.hass = hass
        self.entry = entry
        self.data = data
        self.store = store
        self._lock = asyncio.Lock()

    @property
    def device_id(self) -> str:
        """Return the app's device id of this PC."""
        return self.data.device_id

    @property
    def record(self) -> dict[str, Any] | None:
        """Return the stored record of this PC."""
        return self.store.get(self.device_id)

    def can_migrate(self) -> bool:
        """Return True if the app can turn discovery off and every entity is known.

        An app that lists entities this version does not know would lose them: MQTT
        removes them and this integration cannot create them. Update first.
        """
        info = self.data.info
        return (
            info is not None
            and supports_managed_discovery(info.features)
            and not unknown_features(info.features)
        )

    async def async_migrate(self) -> Outcome:
        """Migrate after the user's click: ask the app, then move the entities."""
        settings = self.data.settings
        if settings is None or self.data.owns_entities:
            return Outcome.OK if self.data.owns_entities else Outcome.NO_STATE
        if not self.can_migrate():
            return Outcome.INVALID
        if self._lock.locked():
            return Outcome.BUSY
        async with self._lock:
            # Recorded before the question: MQTT removes the device when the app
            # clears its discovery, and a restart can come in between.
            await self.store.async_set(self.device_id, self._snapshot(STEP_ASKING))
            outcome = await settings.async_request_discovery_off()
            if outcome is not Outcome.OK:
                await self.store.async_set(self.device_id, None)
                return outcome
            await self._async_set_step(STEP_WAITING)
            await self._async_finish()
        return Outcome.OK

    async def async_resume(self) -> None:
        """Continue an interrupted migration, or own a PC whose discovery is off.

        Called at setup and when the app's settings state changes.
        """
        if self._lock.locked() or self.data.owns_entities:
            return
        async with self._lock:
            record = self.record
            state = self.data.settings.state if self.data.settings else None
            if record is None:
                # A PC whose discovery is already off and that has no MQTT entities
                # (set so in the app): nothing to move, so no question is needed.
                if (
                    state is not None
                    and not state.ha_discovery
                    and self.can_migrate()
                    and not mqtt_entities(self.hass, self.device_id)
                ):
                    await self.store.async_set(
                        self.device_id, self._snapshot(STEP_WAITING)
                    )
                    await self._async_finish()
                return
            if record.get("step") == STEP_ASKING:
                if state is None:
                    return  # Unknown is not "no": wait for the state.
                if state.ha_discovery:
                    # Not allowed (or never answered) before the restart.
                    await self.store.async_set(self.device_id, None)
                    return
                await self._async_set_step(STEP_WAITING)
            await self._async_finish()

    def _snapshot(self, step: str) -> dict[str, Any]:
        mqtt_device = find_mqtt_device(self.hass, self.device_id)
        return {
            "step": step,
            "entities": mqtt_entities(self.hass, self.device_id),
            "device": {
                "area_id": mqtt_device.area_id if mqtt_device else None,
                "name_by_user": mqtt_device.name_by_user if mqtt_device else None,
                "labels": sorted(mqtt_device.labels) if mqtt_device else [],
            },
        }

    async def _async_set_step(self, step: str) -> None:
        record = dict(self.record or self._snapshot(step))
        record["step"] = step
        await self.store.async_set(self.device_id, record)

    async def _async_finish(self) -> None:
        """Wait for MQTT to remove its entities, then move them and own the PC."""
        await self._async_wait_for_mqtt_removal()
        record = self.record
        if record is None:
            return
        await self._async_wait_for_states_gone(record)
        self._async_move_entities(record)
        self._async_merge_device(record)
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, CONF_OWNS_ENTITIES: True}
        )
        await self.store.async_set(self.device_id, None)
        _LOGGER.info(
            "The entities of %s now belong to this integration", self.device_id
        )
        self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    async def _async_wait_for_mqtt_removal(self) -> None:
        if not mqtt_entities(self.hass, self.device_id):
            return
        gone = asyncio.Event()

        @callback
        def registry_updated(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
            if not mqtt_entities(self.hass, self.device_id):
                gone.set()

        remove = self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, registry_updated
        )
        try:
            async with asyncio.timeout(REMOVAL_TIMEOUT):
                await gone.wait()
        except TimeoutError:
            left = mqtt_entities(self.hass, self.device_id)
            _LOGGER.warning(
                "MQTT did not remove %s of %s; removing them here",
                sorted(left.values()),
                self.device_id,
            )
            ent_reg = er.async_get(self.hass)
            for entity_id in left.values():
                ent_reg.async_remove(entity_id)
        finally:
            remove()

    async def _async_wait_for_states_gone(self, record: dict[str, Any]) -> None:
        entities = record.get("entities")
        wanted = [
            entity_id
            for entity_id in (entities if isinstance(entities, dict) else {}).values()
            if isinstance(entity_id, str)
        ]
        ent_reg = er.async_get(self.hass)
        try:
            async with asyncio.timeout(STATES_TIMEOUT):
                while any(
                    not self.hass.states.async_available(entity_id)
                    and not ent_reg.async_is_registered(entity_id)
                    for entity_id in wanted
                ):
                    await asyncio.sleep(STATES_POLL)
        except TimeoutError:
            _LOGGER.warning(
                "States of %s are still there; some entity_ids may change",
                self.device_id,
            )

    @callback
    def _async_move_entities(self, record: dict[str, Any]) -> None:
        """Restore each removed MQTT entry and move it here; no await in between."""
        ent_reg = er.async_get(self.hass)
        companion = self._companion()
        entities = record.get("entities")
        for key, old_entity_id in (
            entities if isinstance(entities, dict) else {}
        ).items():
            description = ENTITIES_BY_KEY.get(key)
            if description is None or not isinstance(old_entity_id, str):
                continue
            domain = str(description.platform)
            new_unique_id = unique_id(self.device_id, key)
            if ent_reg.async_get_entity_id(domain, DOMAIN, new_unique_id):
                continue  # Moved before a restart.
            old_unique_id = mqtt_unique_id(self.device_id, key)
            if (domain, MQTT_DOMAIN, old_unique_id) in ent_reg.deleted_entities:
                restored = ent_reg.async_get_or_create(
                    domain,
                    MQTT_DOMAIN,
                    old_unique_id,
                    config_entry=self.entry,
                    device_id=companion,
                )
                ent_reg.async_update_entity_platform(
                    restored.entity_id,
                    DOMAIN,
                    new_config_entry_id=self.entry.entry_id,
                    new_unique_id=new_unique_id,
                    new_device_id=companion,
                )
                moved = restored.entity_id
            else:
                moved = ent_reg.async_get_or_create(
                    domain,
                    DOMAIN,
                    new_unique_id,
                    config_entry=self.entry,
                    device_id=companion,
                    suggested_object_id=split_entity_id(old_entity_id)[1],
                ).entity_id
            if moved != old_entity_id:
                _LOGGER.warning(
                    "%s of %s is now %s: its entity_id was taken",
                    old_entity_id,
                    self.device_id,
                    moved,
                )

    @callback
    def _async_merge_device(self, record: dict[str, Any]) -> None:
        """Make the companion device the only device of this PC."""
        dev_reg = dr.async_get(self.hass)
        if (companion := self._companion()) is None:
            return
        saved = record.get("device")
        saved = saved if isinstance(saved, dict) else {}
        current = dev_reg.async_get(companion)
        changes: dict[str, Any] = {"via_device_id": None}
        if isinstance(area_id := saved.get("area_id"), str):
            changes["area_id"] = area_id
        if isinstance(name := saved.get("name_by_user"), str):
            changes["name_by_user"] = name
        if isinstance(labels := saved.get("labels"), list) and current is not None:
            changes["labels"] = current.labels | {
                label for label in labels if isinstance(label, str)
            }
        try:
            dev_reg.async_update_device(companion, **changes)
        except ValueError as err:
            # A removed area or label: keep the rest.
            _LOGGER.warning("Could not copy everything to %s: %s", companion, err)
            dev_reg.async_update_device(companion, via_device_id=None)
        # MQTT removes its empty device itself; anything left without entities goes.
        mqtt_device = find_mqtt_device(self.hass, self.device_id)
        if mqtt_device is not None and not er.async_entries_for_device(
            er.async_get(self.hass), mqtt_device.id, include_disabled_entities=True
        ):
            dev_reg.async_update_device(
                mqtt_device.id, remove_config_entry_id=mqtt_device.config_entry_id
            )

    def _companion(self) -> str | None:
        devices = dr.async_get(self.hass).async_get_devices(
            identifiers={companion_device_identifier(self.device_id)}
        )
        return devices[0].id if devices else None
