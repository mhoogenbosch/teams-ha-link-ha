"""Binary sensors: the person aggregate, and the app's own sensors of an owned PC (#23)."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import STATE_OFF, STATE_ON, Platform
from homeassistant.core import Event, HomeAssistant, callback, split_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from . import PcData, TeamsHaLinkConfigEntry, is_person_entry
from .const import CONF_DEVICES, CONF_PERSON, KEY_IN_MEETING
from .entities import AppEntity, parse_on_off
from .entity import AppEntityBase, async_setup_app_entities
from .helpers import mqtt_entity_id, mqtt_unique_id

PARALLEL_UPDATES = 0


def aggregate_in_meeting(states: Iterable[str | None]) -> bool | None:
    """Combine the "In meeting" states of several PCs.

    On if any PC is in a meeting. Unknown only if no PC gives an answer (all unknown,
    unavailable or missing): unknown is not "no". Otherwise off.
    """
    any_known = False
    for state in states:
        if state == STATE_ON:
            return True
        if state == STATE_OFF:
            any_known = True
    return False if any_known else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeamsHaLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the aggregate of a person, or the app's binary sensors of a PC."""
    if is_person_entry(entry):
        async_add_entities([InMeetingOnAnyDevice(hass, entry)])
        return
    data = entry.runtime_data
    assert data is not None
    entry.async_on_unload(
        async_setup_app_entities(
            data, Platform.BINARY_SENSOR, async_add_entities, AppBinarySensor
        )
    )


class AppBinarySensor(AppEntityBase, BinarySensorEntity):
    """One of the app's on/off sensors, such as "In meeting"."""

    def __init__(self, data: PcData, description: AppEntity) -> None:
        """Initialise the entity."""
        super().__init__(data, description)
        if description.device_class is not None:
            self._attr_device_class = BinarySensorDeviceClass(description.device_class)

    @callback
    def handle_state(self, payload: bytes) -> None:
        """`ON`/`OFF`; anything else (also the app's `None`) is unknown."""
        self._attr_is_on = parse_on_off(payload)


class InMeetingOnAnyDevice(BinarySensorEntity):
    """On while the person is in a meeting on any of their PCs."""

    _attr_has_entity_name = True
    _attr_translation_key = "in_meeting_on_any_device"
    _attr_should_poll = False

    def __init__(self, hass: HomeAssistant, entry: TeamsHaLinkConfigEntry) -> None:
        """Initialise the entity."""
        person: str = entry.data[CONF_PERSON]
        person_slug = split_entity_id(person)[1]
        self._devices: list[str] = list(entry.options.get(CONF_DEVICES, []))
        self._tracked: list[str] = []
        self._unsub_states: list[Callable[[], None]] = []
        self._person = person
        self._person_slug = person_slug
        self._attr_translation_placeholders = {"person": self._person_name(hass)}
        self._attr_unique_id = f"{entry.entry_id}_in_meeting_on_any_device"
        self.entity_id = f"binary_sensor.{person_slug}_in_meeting_on_any_device"

    def _person_name(self, hass: HomeAssistant) -> str:
        """Return the person's friendly name, or the slug until the person loads."""
        state = hass.states.get(self._person)
        return state.name if state else self._person_slug

    def _resolve_entity_ids(self) -> list[str]:
        """Find the current entity_id of each PC's "In meeting" sensor.

        Falls back to the id MQTT Discovery suggests, so a PC that is not discovered
        yet starts counting as soon as its sensor appears.
        """
        return [
            mqtt_entity_id(self.hass, "binary_sensor", device_id, KEY_IN_MEETING)
            or f"binary_sensor.{mqtt_unique_id(device_id, KEY_IN_MEETING)}"
            for device_id in self._devices
        ]

    async def async_added_to_hass(self) -> None:
        """Start following the PCs' sensors and the entity registry."""
        self._async_track()

        @callback
        def registry_updated(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
            if self._resolve_entity_ids() != self._tracked:
                self._async_track()
                self.async_write_ha_state()

        self.async_on_remove(
            self.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED,
                registry_updated,
                event_filter=_is_app_entity_event,
            )
        )
        self.async_on_remove(self._async_untrack)

        self.async_on_remove(
            async_track_state_change_event(
                self.hass, self._person, self._async_person_changed
            )
        )
        self._async_update_name()

    @callback
    def _async_person_changed(self, event: Event) -> None:
        self._async_update_name()

    @callback
    def _async_update_name(self) -> None:
        # The person can load after us or be renamed: keep the name in step.
        name = self._person_name(self.hass)
        if name != self._attr_translation_placeholders.get("person"):
            self._attr_translation_placeholders = {"person": name}
            # Entity.name is a cached property that does not depend on the
            # placeholders: drop the cached value so the new name is used.
            self.__dict__.pop("name", None)
            self.async_write_ha_state()

    @callback
    def _async_untrack(self) -> None:
        for unsub in self._unsub_states:
            unsub()
        self._unsub_states = []

    @callback
    def _async_track(self) -> None:
        self._async_untrack()
        self._tracked = self._resolve_entity_ids()
        self._unsub_states.append(
            async_track_state_change_event(
                self.hass, self._tracked, self._async_state_changed
            )
        )

    @callback
    def _async_state_changed(self, event: Event) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool | None:
        """Return the combined state."""
        states = []
        for entity_id in self._tracked:
            state = self.hass.states.get(entity_id)
            states.append(state.state if state else None)
        return aggregate_in_meeting(states)


@callback
def _is_app_entity_event(event_data: er.EventEntityRegistryUpdatedData) -> bool:
    """Only react to registry changes of binary sensors (renames keep the domain)."""
    return event_data["entity_id"].startswith("binary_sensor.")
