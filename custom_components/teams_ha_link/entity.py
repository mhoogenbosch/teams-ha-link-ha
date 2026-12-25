"""Base class and setup helper for the app entities this integration owns (#23).

An entity reads `teamshalink/<device_id>/<key>/state` (and `/attributes` where the app
publishes them) and `teamshalink/<device_id>/availability` through Home Assistant's own
MQTT integration. It is created only for a PC whose entities this integration owns (see
`PcData.owns_entities`), for the keys the app lists in its `info` message and for the
keys already in the entity registry (so they exist after a restart without `info`).

Like Home Assistant's own MQTT entities, an entity is unavailable while Home Assistant
is not connected to the broker, whatever the app last said.
"""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PcData
from .const import DOMAIN, TOPIC_BASE
from .entities import (
    ENTITIES_BY_KEY,
    KIND_COMMAND,
    AppEntity,
    parse_availability,
    unique_id,
)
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
        """Available while Home Assistant has the broker and the app says it is online.

        An entity the user can turn off in the app (app #5) is also unavailable while the
        app's `info` is known and does not list it. Without `info` it stays as it is:
        unknown is not "turned off".
        """
        info = self._data.info
        if (
            self._description.optional
            and info is not None
            and self._description.key not in info.features
        ):
            return False
        return self._online is True and mqtt.is_connected(self.hass)

    async def async_added_to_hass(self) -> None:
        """Subscribe to the app's topics and to Home Assistant's broker connection."""
        self.async_on_remove(
            mqtt.async_subscribe_connection_status(self.hass, self._connection_changed)
        )
        self.async_on_remove(
            await mqtt.async_subscribe(
                self.hass,
                self._availability_topic,
                self._availability_received,
                encoding=None,
            )
        )
        if self._description.kind != KIND_COMMAND:
            self.async_on_remove(
                await mqtt.async_subscribe(
                    self.hass, self._state_topic, self._state_received, encoding=None
                )
            )
        if self._description.optional:
            self.async_on_remove(self._data.async_add_listener(self._info_changed))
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
    def _connection_changed(self, connected: bool) -> None:
        self.async_write_ha_state()

    @callback
    def _info_changed(self) -> None:
        self.async_write_ha_state()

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
    hass: HomeAssistant,
    entry: ConfigEntry[PcData | None],
    platform: Platform,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factory: Callable[[PcData, AppEntity], Entity],
) -> CALLBACK_TYPE:
    """Add the app entities of one platform, now and whenever `info` lists new keys.

    At setup also every key this entry already has in the entity registry: after a
    restart the retained `info` may be missing (the broker lost it), and the entities
    must still be there. An entity stays once created: a cleared or shorter `info` does
    not remove it (unknown is not "gone"). Returns the listener's remove callback.
    """
    data = entry.runtime_data
    assert data is not None
    added: set[str] = set()
    prefix = unique_id(data.device_id, "")
    registered = [
        e.unique_id.removeprefix(prefix)
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.platform == DOMAIN
        and e.domain == platform
        and e.unique_id.startswith(prefix)
    ]

    @callback
    def add(keys: list[str] | tuple[str, ...]) -> None:
        new: list[Entity] = []
        for key in keys:
            description = ENTITIES_BY_KEY.get(key)
            if description is None or description.platform != platform:
                continue
            if key in added:
                continue
            added.add(key)
            new.append(factory(data, description))
        if new:
            async_add_entities(new)

    @callback
    def add_listed() -> None:
        if data.info is not None:
            add(data.info.features)

    add(registered)
    add_listed()
    return data.async_add_listener(add_listed)
