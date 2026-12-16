"""Diagnostics download.

The PC name and the device name are personal (often a person's name or an asset tag), so
they are redacted: as values of name-like keys, and wherever they occur inside other
strings such as entity ids and topics. The device id is derived from the PC name, so it is
replaced too.
"""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import TeamsHaLinkConfigEntry, is_person_entry
from .const import CONF_DEVICE_ID, CONF_DEVICES, CONF_PERSON
from .helpers import companion_device_identifier, find_mqtt_device

TO_REDACT = {"name", "friendly_name", "title", "name_by_user", "original_name"}
_PC_NAME_RE = re.compile(r"^Teams HA Link \((.+)\)$")
DEVICE_ID_PLACEHOLDER = "**device_id**"


def _scrub(value: Any, secrets: list[tuple[str, str]]) -> Any:
    """Replace every secret substring (case-insensitive) in all strings of `value`."""
    if isinstance(value, str):
        for secret, replacement in secrets:
            value = re.sub(re.escape(secret), replacement, value, flags=re.IGNORECASE)
        return value
    if isinstance(value, dict):
        return {k: _scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v, secrets) for v in value]
    return value


def _entity_dump(hass: HomeAssistant, entity: er.RegistryEntry) -> dict[str, Any]:
    state = hass.states.get(entity.entity_id)
    return {
        "entity_id": entity.entity_id,
        "platform": entity.platform,
        "unique_id": entity.unique_id,
        "disabled_by": entity.disabled_by,
        "state": state.state if state else None,
        "attributes": dict(state.attributes) if state else None,
        "last_changed": state.last_changed.isoformat() if state else None,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TeamsHaLinkConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    if is_person_entry(entry):
        ent_reg = er.async_get(hass)
        entities = [
            _entity_dump(hass, e)
            for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        ]
        return async_redact_data(
            {
                "entry": {
                    "title": entry.title,
                    "person": entry.data.get(CONF_PERSON),
                    "devices": entry.options.get(CONF_DEVICES, []),
                },
                "entities": entities,
            },
            TO_REDACT,
        )

    data = entry.runtime_data
    assert data is not None
    device_id: str = entry.data[CONF_DEVICE_ID]
    info = data.info
    secrets: list[tuple[str, str]] = []
    for name in (info.name if info else None, entry.title):
        if name and (match := _PC_NAME_RE.match(name)):
            secrets.append((match[1], REDACTED))
    secrets.append((device_id, DEVICE_ID_PLACEHOLDER))

    ent_reg = er.async_get(hass)
    devices: dict[str, Any] = {}
    entities: list[dict[str, Any]] = []
    for label, device in (
        ("mqtt", find_mqtt_device(hass, device_id)),
        (
            "companion",
            dr.async_get(hass).async_get_device_by_identifier(
                companion_device_identifier(device_id), entry.entry_id
            ),
        ),
    ):
        if device is None:
            devices[label] = None
            continue
        devices[label] = {
            "name": device.name,
            "name_by_user": device.name_by_user,
            "manufacturer": device.manufacturer,
            "model": device.model,
            "sw_version": device.sw_version,
            "hw_version": device.hw_version,
        }
        entities.extend(
            _entity_dump(hass, e)
            for e in er.async_entries_for_device(
                ent_reg, device.id, include_disabled_entities=True
            )
        )

    release = data.releases.data
    result = {
        "entry": {"title": entry.title, "device_id": device_id},
        "info": info.as_dict() if info else None,
        "protocol_supported": info.protocol_supported if info else None,
        "latest_release": (
            {"version": release.version, "url": release.url} if release else None
        ),
        "releases_last_update_success": data.releases.last_update_success,
        "devices": devices,
        "entities": entities,
    }
    redacted = async_redact_data(result, TO_REDACT)
    # Longest first, so a PC name that contains the device id is replaced as a whole.
    secrets.sort(key=lambda item: len(item[0]), reverse=True)
    return _scrub(redacted, secrets)
