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
   discovery config for it, and its registry hook went with the removal (MQTT keeps one
   per discovered entity, a disabled one included, and drops it on `remove`);
2. moves it to this integration with `async_update_entity_platform` and the unique_id
   `teams_ha_link_<id>_<key>` (allowed because it is not loaded).

The entity therefore keeps its registry id, so device triggers, conditions and actions that
refer to the entity keep working, and its entity_id, so the recorder (which only reacts to
an entity_id rename) keeps one continuous history and long-term statistics: unit, device
class and state class are those of the app (see entities.py). An entity without a deleted
entry (removed by the user meanwhile) is created anew with its old object id.

Checked in the Home Assistant 2026.12.3 source: `helpers/entity_registry.py`
(`async_remove` keeps the full entry in `deleted_entities`; `async_get_or_create` restores
it; `_entity_id_available` ignores deleted entries but not states; a removed entry also
loses its restored state; `async_update_entity_platform` only refuses loaded entities),
`helpers/device_registry.py` (`async_update_device` validates a new area and new labels;
`remove_config_entry_id` is deprecated, so a device goes with `async_remove_device`),
`components/mqtt/entity.py` (a discovered entity, also a disabled one that is not
loaded, has a registry hook that acts only on `remove`: it drops itself and, for a
single-component topic like the app's, publishes an empty retained payload to it),
`components/mqtt/discovery.py` (an empty payload removes a disabled entity from the
registry), `components/mqtt/util.py` (`async_cleanup_device_registry`) and
`components/recorder/entity_registry.py`.

The steps per PC are kept in a Store so that a restart in between finishes the migration:
`legacy` (no record) → `asking` → `waiting_for_removal` → `moved` (`owns_entities` in the
entry data) → `owned` (record removed). Every step can run again without duplicates:

- The entities to move are those in the record plus every MQTT entity of the PC that still
  exists or has a deleted entry, so a PC whose MQTT entities are already gone (discovery
  turned off in the app, a late answer, a restart) keeps its registry ids too.
- Nothing is removed or moved while the app's discovery is on, or while MQTT entities of
  the PC exist again: the record stays and the migration continues once discovery is off.
- `moved` stays until a setup in a later process finds nothing left to move: only then
  does the entity registry on disk surely have the move. It saves with a delay (10 s,
  180 s while Home Assistant starts, postponed by every change), so a crash before that
  repeats the move at the next start.

A migration whose app has discovery off can still wait on MQTT entities that stay loaded,
for example when a retained discovery config was not cleared or a second app publishes
with the same device id. Those are never removed here. After `STUCK_AFTER` seconds of
that, on the automatic path as well as after a click, the repair `migration_waiting`
(#29) names them and the way out; it goes when the wait ends or the entry unloads.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any, Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HassJob, HomeAssistant, callback, split_entity_id
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util.dt import utcnow
from homeassistant.util.hass_dict import HassKey

from .const import CONF_OWNS_ENTITIES, DOMAIN, MQTT_DOMAIN
from .entities import ENTITIES_BY_KEY, unique_id, unknown_features
from .helpers import companion_device_identifier, find_mqtt_device, mqtt_unique_id
from .issues import (
    async_create_migration_waiting_issue,
    async_delete_migration_waiting_issue,
)
from .managed import Outcome, supports_managed_discovery

if TYPE_CHECKING:
    from . import PcData

_LOGGER = logging.getLogger(__name__)

STORE_VERSION: Final = 1
STORE_KEY: Final = f"{DOMAIN}.migration"
DATA_STORE: HassKey[MigrationStore] = HassKey(f"{DOMAIN}_migration_store")

STEP_ASKING: Final = "asking"
STEP_WAITING: Final = "waiting_for_removal"
STEP_MOVED: Final = "moved"

# Seconds to wait for MQTT to remove the app's entities after the app cleared its
# discovery configs; what is left after that and not loaded is removed here (which makes
# MQTT clear the entity's discovery topic once more, see `_async_wait_for_mqtt_removal`).
REMOVAL_TIMEOUT: Final = 30.0
# Seconds to wait, after the registry entries are gone, for their states to go: the entity
# is removed in a task after its registry entry, and an entity_id with a state is not
# available, so restoring it earlier would give `_2`.
STATES_TIMEOUT: Final = 10.0
STATES_POLL: Final = 0.1
# PCs moved in this process: their `moved` record stays until a later process.
DATA_MOVED_HERE: HassKey[set[str]] = HassKey(f"{DOMAIN}_moved_here")
# Seconds before an interrupted migration is tried again; doubled each time, up to the max.
RETRY_DELAY: Final = 60.0
RETRY_DELAY_MAX: Final = 3600.0
# Seconds a migration may wait on MQTT entities that are still loaded before the repair
# `migration_waiting` says so (#29). A migration normally takes less than a minute; with
# the retries above the repair appears after about 17 minutes of waiting.
STUCK_AFTER: Final = 900.0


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
            if device_id not in self._data:
                return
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


def record_step(record: dict[str, Any] | None) -> str | None:
    """Return the step of a record, or None without one."""
    step = record.get("step") if record is not None else None
    return step if isinstance(step, str) else None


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


def deleted_mqtt_entities(hass: HomeAssistant, device_id: str) -> dict[str, str]:
    """Return {key: entity_id} of the app's MQTT entities of one PC that were removed.

    Home Assistant keeps them as deleted entries, with their registry id and settings.
    """
    deleted = er.async_get(hass).deleted_entities
    return {
        key: entry.entity_id
        for key, description in ENTITIES_BY_KEY.items()
        if (
            entry := deleted.get(
                (str(description.platform), MQTT_DOMAIN, mqtt_unique_id(device_id, key))
            )
        )
        is not None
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
        self._retries = 0
        self._cancel_retry: Callable[[], None] | None = None
        # Set when the entry unloads (or is removed): a running request or wait then
        # ends without moving, saving or planning anything; the next setup resumes.
        self._stopped = False
        # Since when the migration waits on MQTT entities that are still loaded (#29).
        self._loaded_since: datetime | None = None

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

    @callback
    def async_cancel(self) -> None:
        """Stop for good; called when the entry unloads.

        A planned retry is cancelled, and a running migration (a click whose answer is
        still coming, or a wait for MQTT) stops at its next step: the entities would be
        linked to an entry that may be gone, and a removed entry's record must not come
        back.
        """
        self._stopped = True
        self._cancel_retry_only()
        self._async_not_waiting_on_mqtt()

    @callback
    def _cancel_retry_only(self) -> None:
        if self._cancel_retry is not None:
            self._cancel_retry()
            self._cancel_retry = None

    async def async_migrate(self) -> Outcome:
        """Migrate after the user's click: ask the app, then move the entities.

        An existing record (an earlier click, a refusal, an interrupted move) is
        continued, never replaced: it may hold entities and device settings that are
        gone from the registries by now.
        """
        settings = self.data.settings
        if settings is None or self.data.owns_entities:
            return Outcome.OK if self.data.owns_entities else Outcome.NO_STATE
        if settings.state is None:
            return Outcome.NO_STATE
        if not self.can_migrate():
            return Outcome.INVALID
        if self._lock.locked():
            return Outcome.BUSY
        async with self._lock:
            # Recorded before the question: MQTT removes the device when the app
            # clears its discovery, and a restart can come in between.
            record = self._snapshot(self.record)
            if record["step"] != STEP_WAITING:
                record["step"] = STEP_ASKING
            await self.store.async_set(self.device_id, record)
            # Never ask for an entry that unloaded during the write.
            outcome = (
                Outcome.MIGRATION_INCOMPLETE
                if self._stopped
                else await settings.async_request_discovery_off()
            )
            if self._stopped:
                # Unloaded or removed meanwhile: a reloaded entry continues from the
                # record; a removed one has forgotten it.
                outcome = Outcome.MIGRATION_INCOMPLETE
            if outcome is not Outcome.OK:
                # The record stays: the app may still turn its discovery off (a late
                # state after `no_answer` or `not_applied`). The settings state decides
                # in `async_resume`.
                return outcome
            await self._async_set_step(STEP_WAITING)
            return await self._async_finish_or_retry()

    async def async_resume(self) -> None:
        """Continue an interrupted migration, or own a PC whose discovery is off.

        Called at setup, when the app's info or settings state changes, and by a
        planned retry. Unknown is not "no": without a settings state nothing happens.
        """
        if self._stopped or self._lock.locked() or self.data.owns_entities:
            return
        async with self._lock:
            record = self.record
            settings = self.data.settings
            state = settings.state if settings is not None else None
            if state is None:
                return
            if state.ha_discovery:
                # Not stuck: the app publishes its discovery on purpose (other repairs).
                self._async_not_waiting_on_mqtt()
            step = record_step(record)
            if step in (None, STEP_ASKING):
                if state.ha_discovery:
                    # Not allowed, or not (yet) answered: still legacy. An `asking`
                    # record stays, with the device settings, in case Allow comes
                    # after all; `_snapshot` refreshes it while the MQTT device exists.
                    if record is not None and (
                        find_mqtt_device(self.hass, self.device_id) is not None
                    ):
                        refreshed = self._snapshot(record)
                        if refreshed != record:
                            await self.store.async_set(self.device_id, refreshed)
                    return
                # Discovery is off: the user allowed it, or turned it off in the app.
                if not self.can_migrate():
                    return
                record = self._snapshot(record)
                record["step"] = STEP_WAITING
                await self.store.async_set(self.device_id, record)
            elif step != STEP_WAITING or state.ha_discovery:
                # Discovery back on before the move: wait until it is off again.
                return
            await self._async_finish_or_retry()

    def _snapshot(self, previous: dict[str, Any] | None) -> dict[str, Any]:
        """Return the record to keep, adding what the registries know to `previous`.

        Entities: those of `previous`, then the deleted and the existing MQTT entities.
        Device: the MQTT device's settings if it still exists, else those of `previous`.
        """
        previous = previous or {}
        old = previous.get("entities")
        entities = {
            key: entity_id
            for key, entity_id in (old if isinstance(old, dict) else {}).items()
            if isinstance(key, str) and isinstance(entity_id, str)
        }
        entities.update(deleted_mqtt_entities(self.hass, self.device_id))
        entities.update(mqtt_entities(self.hass, self.device_id))
        device = previous.get("device")
        device = (
            dict(device)
            if isinstance(device, dict)
            else {"area_id": None, "name_by_user": None, "labels": []}
        )
        if (mqtt_device := find_mqtt_device(self.hass, self.device_id)) is not None:
            device = {
                "area_id": mqtt_device.area_id,
                "name_by_user": mqtt_device.name_by_user,
                "labels": sorted(mqtt_device.labels),
                "disabled_by_user": (
                    mqtt_device.disabled_by is dr.DeviceEntryDisabler.USER
                ),
            }
        return {
            "step": record_step(previous) or STEP_ASKING,
            "entities": entities,
            "device": device,
        }

    async def _async_set_step(self, step: str) -> None:
        record = dict(self.record or self._snapshot(None))
        record["step"] = step
        await self.store.async_set(self.device_id, record)

    def _discovery_off(self) -> bool:
        """Return True only if the app's last settings state says discovery is off."""
        settings = self.data.settings
        state = settings.state if settings is not None else None
        return state is not None and state.ha_discovery is False

    async def _async_finish_or_retry(self) -> Outcome:
        """Finish; plan a retry if that cannot happen yet (the record stays)."""
        try:
            done = await self._async_finish()
        except Exception:
            _LOGGER.exception("Moving the entities of %s failed", self.device_id)
            done = False
        if done:
            self._retries = 0
            return Outcome.OK
        self._async_schedule_retry()
        return Outcome.MIGRATION_INCOMPLETE

    @callback
    def _async_schedule_retry(self) -> None:
        self._cancel_retry_only()
        if self._stopped:
            return
        delay = min(RETRY_DELAY * 2**self._retries, RETRY_DELAY_MAX)
        self._retries += 1
        _LOGGER.info(
            "The migration of %s continues by itself in %d s", self.device_id, delay
        )

        @callback
        def retry(_now: Any) -> None:
            self._cancel_retry = None
            if self._stopped:
                return
            if self._lock.locked():
                # A click is running; it may end without a move: plan again.
                self._async_schedule_retry()
                return
            self.entry.async_create_background_task(
                self.hass, self.async_resume(), f"{DOMAIN} migration {self.device_id}"
            )

        self._cancel_retry = async_call_later(
            self.hass, delay, HassJob(retry, cancel_on_shutdown=True)
        )

    async def _async_finish(self) -> bool:
        """Wait for MQTT to remove its entities, then move them and own the PC.

        Returns False, with the record kept, if that cannot happen now.
        """
        if self._stopped or self._mqtt_is_back(check_entities=False):
            return False
        if not await self._async_wait_for_mqtt_removal():
            return False
        self._async_not_waiting_on_mqtt()
        if (record := self.record) is None or not (
            await self._async_wait_for_states_gone(record)
        ):
            return False
        # No await from this check until the entry says it owns the entities. Stopped:
        # the entry unloaded during the waits above, and may be gone.
        if self._stopped or self._mqtt_is_back(check_entities=True):
            return False
        self._async_move_entities(record)
        self._async_merge_device(record)
        self.data.owns_entities = True
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, CONF_OWNS_ENTITIES: True}
        )
        self.hass.data.setdefault(DATA_MOVED_HERE, set()).add(self.device_id)
        # Shielded: the move is done, so the record must say so even if this task is
        # cancelled now (an unload, a shutdown). Otherwise a later setup would see a
        # `waiting_for_removal` record of a PC whose entry owns its entities. An eager
        # task: the record in memory changes before this line returns.
        await asyncio.shield(
            self.hass.async_create_task(
                self.store.async_set(self.device_id, {**record, "step": STEP_MOVED}),
                f"{DOMAIN} migration record {self.device_id}",
            )
        )
        _LOGGER.info(
            "The entities of %s now belong to this integration", self.device_id
        )
        self.hass.config_entries.async_schedule_reload(self.entry.entry_id)
        return True

    def _mqtt_is_back(self, *, check_entities: bool) -> bool:
        """Return True (and log it) if MQTT discovery or MQTT entities are back."""
        if not self._discovery_off():
            _LOGGER.warning(
                "MQTT discovery of %s is on again; the migration waits until it is off",
                self.device_id,
            )
            # Not stuck: the app publishes its discovery on purpose (other repairs).
            self._async_not_waiting_on_mqtt()
            return True
        if check_entities and (left := mqtt_entities(self.hass, self.device_id)):
            _LOGGER.warning(
                "MQTT entities of %s are back (%s); the migration waits",
                self.device_id,
                sorted(left.values()),
            )
            return True
        return False

    async def _async_wait_for_mqtt_removal(self) -> bool:
        """Wait for MQTT to remove the PC's entities; remove what is left after that.

        Returns False if discovery was turned back on meanwhile: then MQTT's entities are
        current again, and removing one would also clear the app's discovery config.
        """
        if not mqtt_entities(self.hass, self.device_id):
            return True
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
            if self._stopped:
                # Unloaded during the wait: the settings state is no longer followed,
                # so "discovery is off" may be stale. Never remove on it.
                return False
            if not self._discovery_off():
                _LOGGER.warning(
                    "MQTT discovery of %s is on again; its entities stay",
                    self.device_id,
                )
                self._async_not_waiting_on_mqtt()
                return False
            left = mqtt_entities(self.hass, self.device_id)
            # Only entries nothing loads (no state, or the registry's restored one): a
            # loaded MQTT entity still has its discovery config, and removing it here
            # would also clear that config.
            # An entry that is not loaded can still have an MQTT registry hook: MQTT
            # (2026.12) keeps one for every discovered entity, also a disabled one. Then
            # `async_remove` below makes MQTT publish an empty retained payload to that
            # entity's discovery topic. Accepted: we only get here while the app's last
            # settings state says discovery is off, so the app has cleared that topic
            # itself. Only if the app turned discovery back on right in between would
            # this clear its new config, until the app publishes its configs again.
            loaded = sorted(
                entity_id
                for entity_id in left.values()
                if (state := self.hass.states.get(entity_id)) is not None
                and not state.attributes.get("restored")
            )
            if loaded:
                _LOGGER.warning(
                    "MQTT entities %s of %s are still loaded; the migration waits",
                    loaded,
                    self.device_id,
                )
                self._async_waiting_on_mqtt(loaded)
                return False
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
        return True

    @callback
    def _async_waiting_on_mqtt(self, loaded: list[str]) -> None:
        """Note a wait on loaded MQTT entities; raise the repair once it lasts (#29).

        Only shows it: the loaded entities stay, and the retries go on as before.
        """
        now = utcnow()
        if self._loaded_since is None:
            self._loaded_since = now
        if now - self._loaded_since >= timedelta(seconds=STUCK_AFTER):
            async_create_migration_waiting_issue(self.hass, self.entry, loaded)

    @callback
    def _async_not_waiting_on_mqtt(self) -> None:
        """End the wait on loaded MQTT entities: it went on, or the entry unloads."""
        self._loaded_since = None
        async_delete_migration_waiting_issue(self.hass, self.device_id)

    async def _async_wait_for_states_gone(self, record: dict[str, Any]) -> bool:
        """Wait until the old entity_ids have no state; False after the timeout.

        Moving earlier would give each such entity a new entity_id (`_2`).
        """
        entities = record.get("entities")
        wanted = [
            entity_id
            for entity_id in (entities if isinstance(entities, dict) else {}).values()
            if isinstance(entity_id, str)
        ]
        ent_reg = er.async_get(self.hass)

        def taken() -> list[str]:
            return [
                entity_id
                for entity_id in wanted
                if not self.hass.states.async_available(entity_id)
                and not ent_reg.async_is_registered(entity_id)
            ]

        try:
            async with asyncio.timeout(STATES_TIMEOUT):
                while taken():
                    await asyncio.sleep(STATES_POLL)
        except TimeoutError:
            _LOGGER.warning(
                "States of %s are still there (%s); the migration waits",
                self.device_id,
                sorted(taken()),
            )
            return False
        return True

    async def async_complete_moved(self) -> None:
        """Finish a `moved` record at setup, before the platforms load.

        After a crash before the entity registry saved the move, the registry has the
        removed (or still the) MQTT entries: move them again, and keep the record until
        a later process. In a later process with nothing left to move, the registry on
        disk has the move: forget the record. The device settings are copied again only
        with a repeated move, so changes the user made since then stay.
        """
        record = self.record
        if record is None or record_step(record) != STEP_MOVED:
            return
        moved_here = self.hass.data.setdefault(DATA_MOVED_HERE, set())
        if self._async_move_entities(record):
            _LOGGER.warning(
                "Repeated the move of the entities of %s (the entity registry had not "
                "saved it)",
                self.device_id,
            )
            self._async_merge_device(record)
            moved_here.add(self.device_id)
        elif self.device_id not in moved_here:
            await self.store.async_set(self.device_id, None)

    @callback
    def _async_move_entities(self, record: dict[str, Any]) -> bool:
        """Restore each removed MQTT entry and move it here; no await in between.

        Returns True if anything had to be moved or created.
        """
        ent_reg = er.async_get(self.hass)
        companion = self._companion()
        entities = record.get("entities")
        wanted = {
            key: entity_id
            for key, entity_id in (
                entities if isinstance(entities, dict) else {}
            ).items()
            if isinstance(entity_id, str)
        }
        # Also what the registry knows, for a record that missed some.
        wanted.update(
            {
                key: entity_id
                for key, entity_id in deleted_mqtt_entities(
                    self.hass, self.device_id
                ).items()
                if key not in wanted
            }
        )
        live = mqtt_entities(self.hass, self.device_id)
        changed = False
        for key, old_entity_id in wanted.items():
            description = ENTITIES_BY_KEY.get(key)
            if description is None:
                continue
            domain = str(description.platform)
            new_unique_id = unique_id(self.device_id, key)
            if ent_reg.async_get_entity_id(domain, DOMAIN, new_unique_id):
                continue  # Moved before.
            changed = True
            old_unique_id = mqtt_unique_id(self.device_id, key)
            if (domain, MQTT_DOMAIN, old_unique_id) in ent_reg.deleted_entities:
                restored = ent_reg.async_get_or_create(
                    domain,
                    MQTT_DOMAIN,
                    old_unique_id,
                    config_entry=self.entry,
                    device_id=companion,
                )
                moved = self._async_move(restored.entity_id, new_unique_id, companion)
            elif key in live:
                # Only after a crash right after the move (an older registry on disk):
                # an MQTT entry without discovery config, which nothing loads.
                moved = self._async_move(live[key], new_unique_id, companion)
            else:
                moved = ent_reg.async_get_or_create(
                    domain,
                    DOMAIN,
                    new_unique_id,
                    config_entry=self.entry,
                    device_id=companion,
                    suggested_object_id=split_entity_id(old_entity_id)[1],
                ).entity_id
            if moved is not None and moved != old_entity_id:
                _LOGGER.warning(
                    "%s of %s is now %s: its entity_id was taken",
                    old_entity_id,
                    self.device_id,
                    moved,
                )
        return changed

    @callback
    def _async_move(
        self, entity_id: str, new_unique_id: str, companion: str | None
    ) -> str | None:
        try:
            return (
                er.async_get(self.hass)
                .async_update_entity_platform(
                    entity_id,
                    DOMAIN,
                    new_config_entry_id=self.entry.entry_id,
                    new_unique_id=new_unique_id,
                    new_device_id=companion,
                )
                .entity_id
            )
        except ValueError as err:
            # Loaded by MQTT after all: leave it.
            _LOGGER.warning(
                "Could not move %s of %s: %s", entity_id, self.device_id, err
            )
            return None

    @callback
    def _async_merge_device(self, record: dict[str, Any]) -> None:
        """Make the companion device the only device of this PC.

        It takes over the area, name and labels the user gave the MQTT device; an area or
        label removed since is skipped. A name the user gave the companion itself stays
        if the MQTT device had none.
        """
        dev_reg = dr.async_get(self.hass)
        if (companion := self._companion()) is None:
            return
        saved = record.get("device")
        saved = saved if isinstance(saved, dict) else {}
        current = dev_reg.async_get(companion)
        changes: dict[str, Any] = {"via_device_id": None}
        area_id = saved.get("area_id")
        if isinstance(area_id, str):
            if ar.async_get(self.hass).async_get_area(area_id) is not None:
                changes["area_id"] = area_id
            else:
                _LOGGER.warning("The area %s of %s is gone", area_id, self.device_id)
        if isinstance(name := saved.get("name_by_user"), str):
            changes["name_by_user"] = name
        labels = saved.get("labels")
        if isinstance(labels, list) and current is not None:
            label_reg = lr.async_get(self.hass)
            changes["labels"] = current.labels | {
                label
                for label in labels
                if isinstance(label, str) and label_reg.async_get_label(label)
            }
        if (
            saved.get("disabled_by_user") is True
            and current is not None
            and current.disabled_by is None
        ):
            # The user disabled the PC's device: its entities stay disabled.
            changes["disabled_by"] = dr.DeviceEntryDisabler.USER
        dev_reg.async_update_device(companion, **changes)
        # MQTT removes its empty device itself; anything left without entities goes.
        mqtt_device = find_mqtt_device(self.hass, self.device_id)
        if mqtt_device is not None and not er.async_entries_for_device(
            er.async_get(self.hass), mqtt_device.id, include_disabled_entities=True
        ):
            dev_reg.async_remove_device(mqtt_device.id)

    def _companion(self) -> str | None:
        devices = dr.async_get(self.hass).async_get_devices(
            identifiers={companion_device_identifier(self.device_id)}
        )
        return devices[0].id if devices else None
