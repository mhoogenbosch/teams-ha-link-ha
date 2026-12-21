"""Find the app's devices and entities in Home Assistant's registries.

Since Home Assistant 2026.10 a device belongs to exactly one config entry. The device that
MQTT Discovery creates for the app (identifier `teamshalink_<device_id>`) belongs to the
MQTT integration, so this integration keeps a small companion device of its own per PC
(identifier `(teams_ha_link, <device_id>)`), linked to the MQTT device with
`via_device_id`. Device triggers and conditions live on the companion device, because Home
Assistant only offers them on a device owned by the integration that provides them.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import DEVICE_IDENTIFIER_PREFIX, DOMAIN, MQTT_DOMAIN
from .entities import unique_id


def mqtt_device_identifier(device_id: str) -> tuple[str, str]:
    """Return the identifier that MQTT Discovery gives the app's device."""
    return (MQTT_DOMAIN, f"{DEVICE_IDENTIFIER_PREFIX}{device_id}")


def companion_device_identifier(device_id: str) -> tuple[str, str]:
    """Return the identifier of this integration's companion device for a PC."""
    return (DOMAIN, device_id)


def find_mqtt_device(hass: HomeAssistant, device_id: str) -> dr.DeviceEntry | None:
    """Return the app's MQTT Discovery device, or None if it does not exist yet."""
    for device in dr.async_get(hass).async_get_devices(
        identifiers={mqtt_device_identifier(device_id)}
    ):
        entry = hass.config_entries.async_get_entry(device.config_entry_id)
        if entry is not None and entry.domain == MQTT_DOMAIN:
            return device
    return None


def app_device_id_for_ha_device(hass: HomeAssistant, ha_device_id: str) -> str | None:
    """Return the app's device id for a companion device id, or None."""
    device = dr.async_get(hass).async_get(ha_device_id)
    if device is None:
        return None
    for domain, identifier in device.identifiers:
        if domain == DOMAIN:
            return identifier
    return None


def mqtt_unique_id(device_id: str, key: str) -> str:
    """Return the unique_id the app gives one of its MQTT Discovery entities."""
    return f"{DEVICE_IDENTIFIER_PREFIX}{device_id}_{key}"


def app_entity_id(
    hass: HomeAssistant, platform_domain: str, device_id: str, key: str
) -> str | None:
    """Return the current entity_id of one of the app's entities, or None.

    This integration's own entity first (a migrated PC, #23), else the MQTT Discovery
    entity. Looked up by unique_id, so it keeps working after the user renames it.
    """
    ent_reg = er.async_get(hass)
    return ent_reg.async_get_entity_id(
        platform_domain, DOMAIN, unique_id(device_id, key)
    ) or ent_reg.async_get_entity_id(
        platform_domain, MQTT_DOMAIN, mqtt_unique_id(device_id, key)
    )
