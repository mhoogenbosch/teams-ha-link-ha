"""The app's "System microphone muted" switch, for an owned PC (#23)."""

from __future__ import annotations

from typing import Any

from homeassistant.components import mqtt
from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PcData, TeamsHaLinkConfigEntry
from .const import TOPIC_BASE
from .entities import PAYLOAD_OFF, PAYLOAD_ON, AppEntity, parse_on_off
from .entity import AppEntityBase, async_setup_app_entities

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeamsHaLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the app's switch of one PC."""
    data = entry.runtime_data
    assert data is not None
    entry.async_on_unload(
        async_setup_app_entities(data, Platform.SWITCH, async_add_entities, AppSwitch)
    )


class AppSwitch(AppEntityBase, SwitchEntity):
    """Mutes the PC's default microphone. The state comes back from the app."""

    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(self, data: PcData, description: AppEntity) -> None:
        """Initialise the entity."""
        super().__init__(data, description)
        # The command topic the app already accepts (`ON`/`OFF`, not retained).
        self._command_topic = f"{TOPIC_BASE}/{data.device_id}/{description.key}/set"

    @callback
    def handle_state(self, payload: bytes) -> None:
        """`ON`/`OFF`; anything else is unknown."""
        self._attr_is_on = parse_on_off(payload)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Ask the app to mute; the state follows from the app."""
        await mqtt.async_publish(self.hass, self._command_topic, PAYLOAD_ON, 0, False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Ask the app to unmute; the state follows from the app."""
        await mqtt.async_publish(self.hass, self._command_topic, PAYLOAD_OFF, 0, False)
