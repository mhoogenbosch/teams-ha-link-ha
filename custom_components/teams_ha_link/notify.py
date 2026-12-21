"""The app's toast notification, for an owned PC (#23)."""

from __future__ import annotations

from typing import Final

from homeassistant.components import mqtt
from homeassistant.components.notify import NotifyEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PcData, TeamsHaLinkConfigEntry
from .const import TOPIC_BASE
from .entities import AppEntity, toast_payload
from .entity import AppEntityBase, async_setup_app_entities

PARALLEL_UPDATES = 0

# The app refuses larger payloads on its command topics (MAX_PAYLOAD in commands.rs).
MAX_TOAST_PAYLOAD: Final = 2048


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeamsHaLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the app's notify entity of one PC."""
    data = entry.runtime_data
    assert data is not None
    entry.async_on_unload(
        async_setup_app_entities(data, Platform.NOTIFY, async_add_entities, AppNotify)
    )


class AppNotify(AppEntityBase, NotifyEntity):
    """Shows a plain toast on the PC. Text only: a toast never runs anything."""

    def __init__(self, data: PcData, description: AppEntity) -> None:
        """Initialise the entity."""
        super().__init__(data, description)
        self._command_topic = f"{TOPIC_BASE}/{data.device_id}/toast/send"

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Send the toast as `{"title"?, "message"}` (not retained)."""
        await mqtt.async_publish(
            self.hass,
            self._command_topic,
            toast_payload(message, title, MAX_TOAST_PAYLOAD),
            0,
            False,
        )
