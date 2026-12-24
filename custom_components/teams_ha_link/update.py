"""Update entity: the app version on a PC against the latest GitHub release."""

from __future__ import annotations

from typing import Any

from homeassistant.components import mqtt
from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import PcData, TeamsHaLinkConfigEntry
from .const import DOMAIN
from .github import ReleaseCoordinator
from .helpers import companion_device_identifier
from .install import CAP_UPDATE_INSTALL, SUCCESS

PARALLEL_UPDATES = 0

ATTR_INSTALL_RESULT = "install_result"

# Final answers with their own message; any other word from a newer app gets the
# general one.
_KNOWN_STATUSES = frozenset(
    {
        "up_to_date",
        "failed",
        "disabled",
        "busy",
        "rate_limited",
        "not_available",
        "version_refused",
        "no_answer",
    }
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeamsHaLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the update entity for one PC."""
    data = entry.runtime_data
    assert data is not None
    async_add_entities([AppUpdateEntity(data, entry.title)])


class AppUpdateEntity(CoordinatorEntity[ReleaseCoordinator], UpdateEntity):
    """Installed Teams HA Link version against the latest release.

    With an app that announces `update_install` (#94) it can also ask the app to look for
    the update now. The app never installs because of that: it waits for a quiet moment
    or asks the user on the PC, as its own Updates setting says.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "app"
    _attr_title = "Teams HA Link"

    def __init__(self, data: PcData, title: str) -> None:
        """Initialise the entity."""
        super().__init__(data.releases)
        self._data = data
        self._title = title
        self._attr_unique_id = f"{DOMAIN}_{data.device_id}_app_update"
        # The companion device is created in async_setup_entry; identifiers suffice.
        self._attr_device_info = DeviceInfo(
            identifiers={companion_device_identifier(data.device_id)}
        )
        self._attr_supported_features = self._features()

    def _features(self) -> UpdateEntityFeature:
        """Install only when the app announces it; the app reports no progress."""
        info = self._data.info
        if info is not None and CAP_UPDATE_INSTALL in info.features:
            return UpdateEntityFeature.INSTALL
        return UpdateEntityFeature(0)

    async def async_added_to_hass(self) -> None:
        """Also follow changes of the info payload and of install answers."""
        await super().async_added_to_hass()
        self.async_on_remove(self._data.async_add_listener(self._info_changed))
        if self._data.installs is not None:
            self.async_on_remove(
                self._data.installs.async_add_listener(self.async_write_ha_state)
            )

    @callback
    def _info_changed(self) -> None:
        self._attr_supported_features = self._features()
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

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """What the app last answered to an install request, once there was one."""
        installs = self._data.installs
        if installs is None or installs.status is None:
            return None
        return {ATTR_INSTALL_RESULT: installs.status}

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Ask the app to look for the update now (#94).

        Returns once the app has the update waiting for a quiet moment or has put the
        question on the PC; raises a translated error for every other answer, and when
        the app is offline, lacks the capability or does not answer.
        """
        placeholders = {"pc": self._title}
        installs = self._data.installs
        if installs is None or UpdateEntityFeature.INSTALL not in self._features():
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="update_install_unsupported",
                translation_placeholders=placeholders,
            )
        if self._data.toasts is not None and self._data.toasts.online is False:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pc_offline",
                translation_placeholders=placeholders,
            )
        if not mqtt.is_connected(self.hass):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="mqtt_not_connected"
            )
        result = await installs.async_request()
        if result.result in SUCCESS:
            return
        status = result.status
        if status in _KNOWN_STATUSES:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=f"update_install_{status}",
                translation_placeholders=placeholders,
            )
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="update_install_other",
            translation_placeholders={**placeholders, "status": status},
        )
