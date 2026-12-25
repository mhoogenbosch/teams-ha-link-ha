"""Sensors of the app, for a PC whose entities this integration owns (#23)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PcData, TeamsHaLinkConfigEntry
from .entities import (
    KIND_ENUM,
    KIND_NUMBER,
    KIND_TIMESTAMP,
    AppEntity,
    parse_audio_attributes,
    parse_bounded_number,
    parse_enum,
    parse_history,
    parse_timestamp,
)
from .entity import AppEntityBase, async_setup_app_entities

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeamsHaLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the app's sensors of one PC."""
    entry.async_on_unload(
        async_setup_app_entities(
            hass, entry, Platform.SENSOR, async_add_entities, AppSensor
        )
    )


class AppSensor(AppEntityBase, SensorEntity):
    """A number of minutes or meetings, the presence, the audio output or the log health.

    Also the idle minutes (app #5): the minutes since the last keyboard or mouse input.
    """

    # The day history of "Meeting minutes today" is up to a month of days: the recorder
    # would store a copy at every state change. The state and its statistics stay.
    _unrecorded_attributes = frozenset({"history"})

    def __init__(self, data: PcData, description: AppEntity) -> None:
        """Initialise the entity."""
        super().__init__(data, description)
        if description.device_class is not None:
            self._attr_device_class = SensorDeviceClass(description.device_class)
        if description.state_class is not None:
            self._attr_state_class = SensorStateClass(description.state_class)
        self._attr_native_unit_of_measurement = description.unit
        if description.options is not None:
            self._attr_options = list(description.options)

    @callback
    def handle_state(self, payload: bytes) -> None:
        """Parse the payload by kind; an unexpected one is unknown."""
        kind = self._description.kind
        value: str | int | datetime | None = None
        if kind == KIND_NUMBER:
            value = parse_bounded_number(payload, self._description.maximum)
        elif kind == KIND_ENUM:
            value = parse_enum(payload, self._description.options or ())
        elif kind == KIND_TIMESTAMP:
            value = parse_timestamp(payload)
        self._attr_native_value = value

    @callback
    def handle_attributes(self, payload: bytes) -> None:
        """Store the attributes the app sends; drop an unreadable payload.

        The day history of "Meeting minutes today", or the device name of "Audio output".
        """
        attributes: dict[str, Any] | None
        if self._description.key == "audio_output":
            attributes = parse_audio_attributes(payload)
        else:
            attributes = parse_history(payload)
        self._attr_extra_state_attributes = attributes or {}
