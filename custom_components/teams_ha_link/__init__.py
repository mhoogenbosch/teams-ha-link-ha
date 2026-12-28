"""Teams HA Link companion integration.

Adds to the app's plain MQTT Discovery entities; it never duplicates them. It only listens
to the retained `teamshalink/<device_id>/info` topic through Home Assistant's own MQTT
integration: no tokens, and no connections to the PCs.

A PC whose entities this integration owns (#23, `CONF_OWNS_ENTITIES` in the entry data,
set by the migration once the app has turned its MQTT discovery off) also gets the app's
entities from this integration itself, fed by the same MQTT topics.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import logging

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .assist import async_setup_intents
from .const import (
    APP_MODEL,
    COMPANION_MODEL,
    CONF_DEVICE_ID,
    CONF_ENTRY_TYPE,
    CONF_OWNS_ENTITIES,
    DOMAIN,
    ENTRY_TYPE_PERSON,
    KEY_LOG_HEALTH,
    MANUFACTURER,
    TOPIC_BASE,
)
from .entities import APP_PLATFORMS, LOG_HEALTH_OPTIONS, parse_enum, unknown_features
from .github import ReleaseCoordinator, async_get_release_coordinator
from .helpers import companion_device_identifier, find_mqtt_device
from .history import StatisticsImport
from .install import InstallRequests
from .issues import (
    PcRemovedIssueTimer,
    async_delete_issues,
    async_delete_migration_waiting_issue,
    async_delete_orphaned_pc_removed_issues,
    async_delete_pc_removed_issue,
    async_delete_settings_issues,
    async_update_issues,
    async_update_log_format_issue,
    async_update_settings_issues,
    info_shows_pc_is_back,
)
from .managed import ManagedSettings, async_ask_discovery_on
from .meeting import CurrentMeeting
from .migration import (
    STEP_MOVED,
    MigrationStore,
    PcMigration,
    async_get_migration_store,
    record_step,
)
from .models import AppInfo, parse_info
from .popup import Popups
from .seen import async_remember_info
from .services import async_setup_services
from .toast import RichToasts

_LOGGER = logging.getLogger(__name__)

PC_PLATFORMS: list[Platform] = [Platform.UPDATE]
PERSON_PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class PcData:
    """Runtime data of one PC config entry."""

    device_id: str
    releases: ReleaseCoordinator
    info: AppInfo | None = None
    # This integration creates the app's entities itself (#23).
    owns_entities: bool = False
    platforms: list[Platform] = field(default_factory=list)
    # The app's managed settings (#23 part B); None only outside a loaded entry.
    settings: ManagedSettings | None = None
    # The migration from MQTT discovery (#23 part C); None only outside a loaded entry.
    migration: PcMigration | None = None
    # Rich toasts and their answers (#12); None only outside a loaded entry.
    toasts: RichToasts | None = None
    # Camera popups and their answers (#101); None only outside a loaded entry.
    popups: Popups | None = None
    # Install requests to the app and their answers (#94); None only outside a loaded
    # entry.
    installs: InstallRequests | None = None
    # Since when the PC is in its meeting (#15); None only outside a loaded entry.
    meeting: CurrentMeeting | None = None
    _listeners: list[Callable[[], None]] = field(default_factory=list)

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener` whenever the info payload changes."""
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            self._listeners.remove(listener)

        return remove

    @callback
    def async_set_info(self, info: AppInfo | None) -> None:
        """Store a new info payload and notify listeners."""
        self.info = info
        for listener in list(self._listeners):
            listener()


type TeamsHaLinkConfigEntry = ConfigEntry[PcData | None]


def is_person_entry(entry: ConfigEntry) -> bool:
    """Return True for a person-aggregate entry, False for a PC entry."""
    return entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PERSON


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions and the Assist intent, once for all entries."""
    async_setup_services(hass)
    async_setup_intents(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TeamsHaLinkConfigEntry) -> None:
    """Set up a PC or a person aggregate."""
    async_delete_orphaned_pc_removed_issues(hass)
    if is_person_entry(entry):
        entry.runtime_data = None
        await hass.config_entries.async_forward_entry_setups(entry, PERSON_PLATFORMS)
        return

    if not await mqtt.async_wait_for_mqtt_client(hass):
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="mqtt_not_available"
        )

    device_id: str = entry.data[CONF_DEVICE_ID]
    releases = await async_get_release_coordinator(hass)
    store, moved = await _async_migration_store(hass, entry, device_id)
    owns_entities = bool(entry.data.get(CONF_OWNS_ENTITIES, False))
    data = PcData(
        device_id=device_id,
        releases=releases,
        owns_entities=owns_entities,
        platforms=[*PC_PLATFORMS, *(APP_PLATFORMS if owns_entities else ())],
    )
    entry.runtime_data = data

    # Our own companion device, linked to the device MQTT Discovery created (a device
    # can only belong to one config entry). See helpers.py. Once this integration owns
    # the entities it is the only device of the PC, and it keeps its id.
    dev_reg = dr.async_get(hass)
    mqtt_device = None if owns_entities else find_mqtt_device(hass, device_id)
    companion = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={companion_device_identifier(device_id)},
        manufacturer=MANUFACTURER,
        model=APP_MODEL if owns_entities else COMPANION_MODEL,
        translation_key="pc" if owns_entities else "companion",
        translation_placeholders={"title": entry.title},
        via_device_id=mqtt_device.id if mqtt_device else None,
    )

    _async_follow_mqtt_device(hass, entry, data, companion.id)

    await _async_setup_toasts(hass, entry, data, companion.id)
    installs = data.installs = InstallRequests(hass, device_id)
    # Unloading ends a waiting install request with `no_answer`.
    entry.async_on_unload(await installs.async_subscribe())
    await _async_setup_topics(hass, entry, data)

    entry.async_on_unload(
        data.async_add_listener(
            lambda: _async_update_device_versions(hass, companion.id, data.info)
        )
    )

    @callback
    def update_issues() -> None:
        async_update_issues(hass, device_id, entry.title, data.info, releases.data)

    entry.async_on_unload(data.async_add_listener(update_issues))

    await _async_setup_settings(hass, entry, data, store, moved=moved)

    if owns_entities:
        entry.async_on_unload(_async_log_unknown_features(data))
    entry.async_on_unload(releases.async_add_listener(update_issues))

    removed_issue = PcRemovedIssueTimer(hass, entry)
    entry.async_on_unload(removed_issue.async_cancel)

    @callback
    def info_received(msg: mqtt.ReceiveMessage) -> None:
        if not msg.payload:
            # An empty retained message: the app moved to another device id or was
            # removed. Only this clears what we know, and after PC_REMOVED_DELAY s
            # without real info it offers to remove the entry (issue #7). A plain `offline` on availability never gets here: that is a
            # normal quit. A missing message at startup (cleared while Home Assistant
            # was down) is not acted on either: the broker may simply have lost its
            # retained messages, so silence is no proof the app is gone.
            async_remember_info(hass, device_id, None)
            data.async_set_info(None)
            removed_issue.async_schedule()
            return
        info = parse_info(msg.payload)
        if info is None:
            # Unreadable is not "gone": keep the previous info (unknown is not no).
            _LOGGER.debug("Ignoring an unreadable info message on %s", msg.topic)
            return
        if info.device_id not in (None, device_id):
            _LOGGER.debug("Ignoring info with a mismatching device id on %s", msg.topic)
            return
        async_remember_info(hass, device_id, info)
        if info_shows_pc_is_back(device_id, info):
            removed_issue.async_cancel()
            async_delete_pc_removed_issue(hass, device_id)
        data.async_set_info(info)

    entry.async_on_unload(
        await mqtt.async_subscribe(
            hass, f"{TOPIC_BASE}/{device_id}/info", info_received, qos=1
        )
    )

    await hass.config_entries.async_forward_entry_setups(entry, data.platforms)


@callback
def _async_follow_mqtt_device(
    hass: HomeAssistant, entry: TeamsHaLinkConfigEntry, data: PcData, companion_id: str
) -> None:
    """Keep the companion device linked to the app's MQTT device, whenever it appears."""
    dev_reg = dr.async_get(hass)

    @callback
    def device_registry_updated(
        event: Event[dr.EventDeviceRegistryUpdatedData],
    ) -> None:
        if data.owns_entities:
            # Discovery turned back on in the app: no link to its duplicate device.
            return
        if (mqtt_dev := find_mqtt_device(hass, data.device_id)) is None:
            return
        current = dev_reg.async_get(companion_id)
        if current is not None and current.via_device_id != mqtt_dev.id:
            dev_reg.async_update_device(companion_id, via_device_id=mqtt_dev.id)

    # Always listen: the MQTT device can also be removed and recreated (with a
    # new id) while this entry is loaded, not only appear after setup.
    entry.async_on_unload(
        hass.bus.async_listen(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            device_registry_updated,
            event_filter=_is_device_created_or_updated,
        )
    )


async def _async_setup_toasts(
    hass: HomeAssistant, entry: TeamsHaLinkConfigEntry, data: PcData, ha_device_id: str
) -> None:
    """Listen to the answers of rich toasts (#12) and camera popups (#101), per id.

    Unloading the entry ends every waiting toast and popup with `no_answer`.
    """
    toasts = RichToasts(hass, data.device_id, ha_device_id)
    entry.async_on_unload(await toasts.async_subscribe())
    data.toasts = toasts
    popups = Popups(hass, data.device_id, ha_device_id)
    entry.async_on_unload(await popups.async_subscribe())
    data.popups = popups


async def _async_setup_topics(
    hass: HomeAssistant, entry: TeamsHaLinkConfigEntry, data: PcData
) -> None:
    """Listen to the app's topics that feed something else than an entity."""
    # Since when the PC is in its meeting, for Assist (#15).
    meeting = data.meeting = CurrentMeeting(hass, data.device_id)
    entry.async_on_unload(await meeting.async_subscribe())
    # Meeting minutes and meetings per hour in long-term statistics (#11).
    entry.async_on_unload(
        await StatisticsImport(hass, entry, data.device_id).async_subscribe()
    )

    @callback
    def log_health_received(msg: mqtt.ReceiveMessage) -> None:
        async_update_log_format_issue(
            hass,
            data.device_id,
            entry.title,
            parse_enum(bytes(msg.payload), LOG_HEALTH_OPTIONS),
        )

    # The same topic for the app's own MQTT entity and for ours, so the repair does not
    # depend on who owns the entities or on whether the sensor is enabled.
    entry.async_on_unload(
        await mqtt.async_subscribe(
            hass,
            f"{TOPIC_BASE}/{data.device_id}/{KEY_LOG_HEALTH}/state",
            log_health_received,
            qos=1,
            encoding=None,
        )
    )


async def _async_migration_store(
    hass: HomeAssistant, entry: TeamsHaLinkConfigEntry, device_id: str
) -> tuple[MigrationStore, bool]:
    """Return the migration store, and whether this PC has a `moved` record.

    A `moved` record: the migration moved the entities just before, or right before a
    crash, when the entry data may not have been saved yet. See migration.py.
    """
    store = await async_get_migration_store(hass)
    moved = record_step(store.get(device_id)) == STEP_MOVED
    if moved and not entry.data.get(CONF_OWNS_ENTITIES):
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_OWNS_ENTITIES: True}
        )
    return store, moved


async def _async_setup_settings(
    hass: HomeAssistant,
    entry: TeamsHaLinkConfigEntry,
    data: PcData,
    store: MigrationStore,
    *,
    moved: bool,
) -> None:
    """Listen to the app's managed settings and keep their repairs up to date (#23).

    Called before the platforms are set up.
    """
    settings = data.settings = ManagedSettings(hass, data.device_id)
    migration = data.migration = PcMigration(hass, entry, data, store)
    entry.async_on_unload(migration.async_cancel)
    if moved:
        # Before the platforms add the entities: repeat the move if the entity registry
        # on disk did not have it yet; forget the record once it surely has it.
        await migration.async_complete_moved()

    @callback
    def update_settings_issues() -> None:
        async_update_settings_issues(
            hass,
            entry,
            owns_entities=data.owns_entities,
            info=data.info,
            state=settings.state,
        )

    @callback
    def resume_migration() -> None:
        if not data.owns_entities:
            entry.async_create_background_task(
                hass, migration.async_resume(), f"{DOMAIN} migration {data.device_id}"
            )

    entry.async_on_unload(data.async_add_listener(update_settings_issues))
    entry.async_on_unload(settings.async_add_listener(update_settings_issues))
    entry.async_on_unload(data.async_add_listener(resume_migration))
    entry.async_on_unload(settings.async_add_listener(resume_migration))
    entry.async_on_unload(await settings.async_subscribe())


@callback
def _async_log_unknown_features(data: PcData) -> Callable[[], None]:
    """Log, once per key, the entities of a newer app that this version skips."""
    logged: set[str] = set()

    @callback
    def log_unknown() -> None:
        if data.info is None:
            return
        for key in unknown_features(data.info.features):
            if key not in logged:
                logged.add(key)
                _LOGGER.info(
                    "The app on %s lists the unknown entity %s; skipped (update this "
                    "integration to get it)",
                    data.device_id,
                    key,
                )

    return data.async_add_listener(log_unknown)


@callback
def _async_update_device_versions(
    hass: HomeAssistant, device_id: str, info: AppInfo | None
) -> None:
    """Show the app version and architecture on the companion device (#46).

    A cleared or partial info message keeps what is shown: unknown is not "none".
    """
    if info is None:
        return
    dev_reg = dr.async_get(hass)
    if (device := dev_reg.async_get(device_id)) is None:
        return
    changes: dict[str, str] = {}
    if info.version is not None and device.sw_version != info.version:
        changes["sw_version"] = info.version
    if info.arch is not None and device.hw_version != info.arch:
        changes["hw_version"] = info.arch
    if changes:
        dev_reg.async_update_device(device_id, **changes)


@callback
def _is_device_created_or_updated(
    event_data: dr.EventDeviceRegistryUpdatedData,
) -> bool:
    return event_data["action"] in ("create", "update")


async def async_unload_entry(
    hass: HomeAssistant, entry: TeamsHaLinkConfigEntry
) -> None:
    """Unload a config entry."""
    if is_person_entry(entry):
        await hass.config_entries.async_unload_platforms_or_raise(
            entry, PERSON_PLATFORMS
        )
        return
    platforms = entry.runtime_data.platforms if entry.runtime_data else PC_PLATFORMS
    await hass.config_entries.async_unload_platforms_or_raise(entry, platforms)
    async_delete_issues(hass, entry.data[CONF_DEVICE_ID])


async def async_remove_entry(
    hass: HomeAssistant, entry: TeamsHaLinkConfigEntry
) -> None:
    """Forget a removed PC; MQTT discovery offers it again from its retained info."""
    if not is_person_entry(entry):
        async_remember_info(hass, entry.data[CONF_DEVICE_ID], None)
        async_delete_pc_removed_issue(hass, entry.data[CONF_DEVICE_ID])
        async_delete_settings_issues(hass, entry.data[CONF_DEVICE_ID])
        async_delete_migration_waiting_issue(hass, entry.data[CONF_DEVICE_ID])
        # An unfinished migration of this PC is forgotten with the entry.
        await (await async_get_migration_store(hass)).async_set(
            entry.data[CONF_DEVICE_ID], None
        )
        if entry.data.get(CONF_OWNS_ENTITIES):
            # Choice 4 of #23: ask the app to publish its MQTT discovery again, so the
            # PC does not end up without entities. The user allows it on the PC; if
            # not, it can be turned back on in the app's window (see README).
            hass.async_create_background_task(
                async_ask_discovery_on(hass, entry.data[CONF_DEVICE_ID]),
                f"{DOMAIN} discovery back on {entry.data[CONF_DEVICE_ID]}",
            )
