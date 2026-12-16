"""Update entity: the app version on a PC against the latest GitHub release."""

from __future__ import annotations

from homeassistant.components.update import UpdateEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import PcData, TeamsHaLinkConfigEntry
from .const import DOMAIN
from .github import ReleaseCoordinator
from .helpers import companion_device_identifier

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeamsHaLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the update entity for one PC."""
    data = entry.runtime_data
    assert data is not None
    async_add_entities([AppUpdateEntity(data)])


class AppUpdateEntity(CoordinatorEntity[ReleaseCoordinator], UpdateEntity):
    """Installed Teams HA Link version against the latest release.

    Read-only: the app has no updater that Home Assistant could start.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "app"
    _attr_title = "Teams HA Link"

    def __init__(self, data: PcData) -> None:
        """Initialise the entity."""
        super().__init__(data.releases)
        self._data = data
        self._attr_unique_id = f"{DOMAIN}_{data.device_id}_app_update"
        # The companion device is created in async_setup_entry; identifiers suffice.
        self._attr_device_info = DeviceInfo(
            identifiers={companion_device_identifier(data.device_id)}
        )

    async def async_added_to_hass(self) -> None:
        """Also follow changes of the info payload."""
        await super().async_added_to_hass()
        self.async_on_remove(self._data.async_add_listener(self._info_changed))

    @callback
    def _info_changed(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Available once the app has told us its version."""
        return self._data.info is not None and self._data.info.version is not None

    @property
    def installed_version(self) -> str | None:
        """Version reported by the app."""
        return self._data.info.version if self._data.info else None

    @property
    def latest_version(self) -> str | None:
        """Latest stable release on GitHub, or None if unknown."""
        release = self.coordinator.data
        return release.version if release else None

    @property
    def release_url(self) -> str | None:
        """Link to the latest release."""
        release = self.coordinator.data
        return release.url if release else None
