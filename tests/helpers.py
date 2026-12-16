"""Helpers that mimic what the app's MQTT Discovery creates."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import DEVICE_ID, TITLE


def add_mqtt_device(
    hass: HomeAssistant,
    device_id: str = DEVICE_ID,
    keys: tuple[str, ...] = ("in_meeting", "video_on", "teams_mic_muted"),
) -> dr.DeviceEntry:
    """Register the app's device and binary sensors as MQTT Discovery would."""
    if entries := hass.config_entries.async_entries("mqtt"):
        mqtt_entry = entries[0]
    else:
        mqtt_entry = MockConfigEntry(domain="mqtt")
        mqtt_entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=mqtt_entry.entry_id,
        identifiers={("mqtt", f"teamshalink_{device_id}")},
        name=TITLE if device_id == DEVICE_ID else f"Teams HA Link ({device_id})",
        manufacturer="Teams HA Link",
        model="Windows tray app",
        sw_version="0.1.0",
    )
    ent_reg = er.async_get(hass)
    for key in keys:
        ent_reg.async_get_or_create(
            "binary_sensor",
            "mqtt",
            f"teamshalink_{device_id}_{key}",
            suggested_object_id=f"teamshalink_{device_id}_{key}",
            config_entry=mqtt_entry,
            device_id=device.id,
        )
    return device
