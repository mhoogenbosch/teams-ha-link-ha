"""Base class and setup helper for the app entities this integration owns (#23).

An entity reads `teamshalink/<device_id>/<key>/state` (and `/attributes` where the app
publishes them) and `teamshalink/<device_id>/availability` through Home Assistant's own
MQTT integration. It is created only for a PC whose entities this integration owns (see
`PcData.owns_entities`) and only for the keys the app lists in its `info` message.
"""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.components import mqtt
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PcData
from .const import TOPIC_BASE
from .entities import ENTITIES_BY_KEY, AppEntity, parse_availability, unique_id
from .helpers import companion_device_identifier


class AppEntityBase(Entity):
    """An entity of the app, fed by its MQTT topics."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, data: PcData, description: AppEntity) -> None:
        """Initialise the entity."""
        self._data = data
        self._description = description
        self._online: bool | None = None
        key = description.key
        self._attr_unique_id = unique_id(data.device_id, key)
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={companion_device_identifier(data.device_id)}
        )
        if description.diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
        base = f"{TOPIC_BASE}/{data.device_id}"
        self._availability_topic = f"{base}/availability"
        self._state_topic = f"{base}/{key}/state"
        self._attributes_topic = f"{base}/{key}/attributes"

    @property
    def available(self) -> bool:
        """Available while the app says it is online."""
        return self._online is True

    async def async_added_to_hass(self) -> None:
        """Subscribe to the app's topics."""
        self.async_on_remove(
            await mqtt.async_subscribe(
                self.hass,
                self._availability_topic,
                self._availability_received,
                encoding=None,
            )
        )
        if self._description.kind != "command":
            self.async_on_remove(
                await mqtt.async_subscribe(
                    self.hass, self._state_topic, self._state_received, encoding=None
                )
            )
        if self._description.attributes:
            self.async_on_remove(
                await mqtt.async_subscribe(
                    self.hass,
                    self._attributes_topic,
                    self._attributes_received,
                    encoding=None,
                )
            )

    @callback
    def _availability_received(self, msg: mqtt.ReceiveMessage) -> None:
        # Anything else than online/offline is ignored: unknown is not "offline".
        online = parse_availability(_as_bytes(msg.payload))
        if online is None and msg.payload:
            return
        self._online = online
        self.async_write_ha_state()

    @callback
    def _state_received(self, msg: mqtt.ReceiveMessage) -> None:
        self.handle_state(_as_bytes(msg.payload))
        self.async_write_ha_state()

    @callback
    def _attributes_received(self, msg: mqtt.ReceiveMessage) -> None:
        self.handle_attributes(_as_bytes(msg.payload))
        self.async_write_ha_state()

    @callback
    def handle_state(self, payload: bytes) -> None:
        """Store a new state payload. Overridden by the platforms."""

    @callback
    def handle_attributes(self, payload: bytes) -> None:
        """Store a new attributes payload. Overridden where the app sends attributes."""


def _as_bytes(payload: str | bytes | bytearray) -> bytes:
    if isinstance(payload, str):
        return payload.encode("utf-8")
    return bytes(payload)


@callback
def async_setup_app_entities(
    data: PcData,
    platform: Platform,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factory: Callable[[PcData, AppEntity], Entity],
) -> CALLBACK_TYPE:
    """Add the app entities of one platform, now and whenever `info` lists new keys.

    An entity stays once created: a cleared or shorter `info` does not remove it
    (unknown is not "gone"). Returns the listener's remove callback.
    """
    added: set[str] = set()

    @callback
    def add_listed() -> None:
        if data.info is None:
            return
        new: list[Entity] = []
        for key in data.info.features:
            description = ENTITIES_BY_KEY.get(key)
            if description is None or description.platform != platform:
                continue
            if key in added:
                continue
            added.add(key)
            new.append(factory(data, description))
        if new:
            async_add_entities(new)

    add_listed()
    return data.async_add_listener(add_listed)
