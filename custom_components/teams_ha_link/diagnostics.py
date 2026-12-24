"""Diagnostics download.

PC names, device names, person names and device ids are personal (often a person's name
or an asset tag). They are redacted as values of name-like keys, and replaced wherever
they occur inside other strings and dict keys, such as entity ids and topics. The device
id is derived from the PC name, so it is replaced too. Secrets shorter than three
characters are only redacted as name values, not inside other text. The info message is dumped from its
validated fields only, never from the received JSON.
"""

from __future__ import annotations

from collections.abc import Callable
import re
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.core import HomeAssistant, split_entity_id
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from . import TeamsHaLinkConfigEntry, is_person_entry
from .const import CONF_DEVICE_ID, CONF_DEVICES, CONF_PERSON, DOMAIN
from .helpers import companion_device_identifier, find_mqtt_device
from .issues import pc_removed_issue_id

# `device_name`: the sound device's name of "Audio output" (app #4), which can hold a
# person's name (for example a Bluetooth headset called after its owner).
TO_REDACT = {
    "name",
    "friendly_name",
    "title",
    "name_by_user",
    "original_name",
    "device_name",
}
_PC_NAME_RE = re.compile(r"^Teams HA Link \((.+)\)$")
DEVICE_ID_PLACEHOLDER = "**device_id**"
PERSON_PLACEHOLDER = "**person**"


def _name_secrets(name: str | None) -> list[tuple[str, str]]:
    """Return the secrets in a PC or device name, whatever its format.

    The whole name always counts; for "Teams HA Link (X)" the X counts on its own too.
    """
    if not name:
        return []
    secrets = [(name, REDACTED)]
    if match := _PC_NAME_RE.match(name):
        secrets.append((match[1], REDACTED))
    return secrets


# Shorter secrets are skipped: replacing one or two letters everywhere would shred the
# dump without protecting anything. Name-like keys are still redacted whole.
MIN_SECRET_LENGTH = 3


def _scrub(value: Any, secrets: list[tuple[str, str]]) -> Any:
    """Replace every secret substring (case-insensitive) in all strings and dict keys.

    One combined regex, longest secret first, replaced in a single pass: a name that
    contains another secret is replaced whole, and a placeholder that was just put in
    is never scrubbed again.
    """
    replacements: dict[str, str] = {}
    for secret, replacement in sorted(
        secrets, key=lambda item: len(item[0]), reverse=True
    ):
        if len(secret) >= MIN_SECRET_LENGTH:
            replacements.setdefault(secret.casefold(), replacement)
    if not replacements:
        return value
    pattern = re.compile(
        "|".join(re.escape(secret) for secret in replacements), re.IGNORECASE
    )

    def replace(match: re.Match[str]) -> str:
        return replacements.get(match[0].casefold(), REDACTED)

    return _scrub_with(value, lambda text: pattern.sub(replace, text))


def _scrub_with(value: Any, scrub: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        result: dict[Any, Any] = {}
        for key, item in value.items():
            new_key = scrub(key) if isinstance(key, str) else key
            if new_key in result:
                # Two keys that differ only in a secret: keep both.
                suffix = 2
                while f"{new_key}_{suffix}" in result:
                    suffix += 1
                new_key = f"{new_key}_{suffix}"
            result[new_key] = _scrub_with(item, scrub)
        return result
    if isinstance(value, (list, tuple)):
        return [_scrub_with(item, scrub) for item in value]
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
        return _person_diagnostics(hass, entry)

    data = entry.runtime_data
    assert data is not None
    device_id: str = entry.data[CONF_DEVICE_ID]
    info = data.info
    secrets = [
        *_name_secrets(info.name if info else None),
        *_name_secrets(entry.title),
        (device_id, DEVICE_ID_PLACEHOLDER),
    ]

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
        secrets += _name_secrets(device.name) + _name_secrets(device.name_by_user)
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
        # The PC cleared its info message: the "PC removed" repair is open (issue #7).
        "pc_removed_repair": ir.async_get(hass).async_get_issue(
            DOMAIN, pc_removed_issue_id(device_id)
        )
        is not None,
        "devices": devices,
        "entities": entities,
    }
    return _scrub(async_redact_data(result, TO_REDACT), secrets)


def _person_diagnostics(
    hass: HomeAssistant, entry: TeamsHaLinkConfigEntry
) -> dict[str, Any]:
    """Diagnostics of a person aggregate, with the person and their PCs scrubbed."""
    person: str = entry.data.get(CONF_PERSON, "")
    devices: list[str] = list(entry.options.get(CONF_DEVICES, []))
    secrets: list[tuple[str, str]] = [*_name_secrets(entry.title)]
    if person:
        secrets.append((split_entity_id(person)[1], PERSON_PLACEHOLDER))
        if state := hass.states.get(person):
            secrets += _name_secrets(state.name)
    placeholders = []
    for index, device_id in enumerate(devices, start=1):
        placeholder = f"**device_id_{index}**"
        placeholders.append(placeholder)
        secrets.append((device_id, placeholder))
        for pc_entry in hass.config_entries.async_entries(DOMAIN):
            if pc_entry.data.get(CONF_DEVICE_ID) == device_id:
                secrets += _name_secrets(pc_entry.title)

    ent_reg = er.async_get(hass)
    entities = [
        _entity_dump(hass, e)
        for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
    ]
    result = {
        "entry": {"title": entry.title, "devices": placeholders},
        "entities": entities,
    }
    return _scrub(async_redact_data(result, TO_REDACT), secrets)
