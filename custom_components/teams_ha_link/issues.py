"""Repair issues of this integration.

App outdated, unknown `info` protocol, a PC that removed the app (it cleared its retained
info message), the managed-settings repairs of #23: migrate now, remote settings off,
discovery back on, and a migration that waits on loaded MQTT entities (#29).
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later

from .const import (
    APP_ISSUES_URL,
    CONF_DEVICE_ID,
    DOMAIN,
    ISSUE_DISCOVERY_BACK_ON,
    ISSUE_LOG_FORMAT,
    ISSUE_MIGRATE,
    ISSUE_MIGRATION_WAITING,
    ISSUE_OUTDATED,
    ISSUE_OUTDATED_INSTALL,
    ISSUE_PC_REMOVED,
    ISSUE_PROTOCOL,
    ISSUE_REMOTE_DISABLED,
    MIGRATION_OFFERED,
    PC_REMOVED_DELAY,
    SUPPORTED_PROTOCOL,
)
from .entities import LOG_HEALTH_OPTIONS, unknown_features
from .github import LatestRelease
from .install import CAP_UPDATE_INSTALL
from .managed import SettingsState, supports_managed_discovery
from .models import AppInfo, is_outdated_by_minor


def outdated_issue_id(device_id: str) -> str:
    """Return the issue id for an outdated app on one PC."""
    return f"{ISSUE_OUTDATED}_{device_id}"


def protocol_issue_id(device_id: str) -> str:
    """Return the issue id for an unsupported protocol on one PC."""
    return f"{ISSUE_PROTOCOL}_{device_id}"


def pc_removed_issue_id(device_id: str) -> str:
    """Return the issue id for a PC whose info message was cleared."""
    return f"{ISSUE_PC_REMOVED}_{device_id}"


def info_shows_pc_is_back(device_id: str, info: AppInfo | None) -> bool:
    """Return True only for real info from this PC: its own device id and a protocol.

    A bare `{}` or a payload without a device id parses, but proves nothing.
    """
    return (
        info is not None and info.device_id == device_id and info.protocol is not None
    )


@callback
def async_create_pc_removed_issue(
    hass: HomeAssistant, device_id: str, title: str, entry_id: str
) -> None:
    """Offer to remove the entry of a PC that cleared its info message (issue #7).

    The app clears it on Remove app data (or when it moves to another device id). The
    issue is persistent: after a restart the broker has no retained info to say so again,
    and an absent message alone never raises it. Nothing is removed without the user.
    """
    ir.async_create_issue(
        hass,
        DOMAIN,
        pc_removed_issue_id(device_id),
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_PC_REMOVED,
        translation_placeholders={"title": title},
        data={"entry_id": entry_id},
    )


class PcRemovedIssueTimer:
    """Raise the "PC removed" repair only after PC_REMOVED_DELAY s without real info.

    A change of only the discovery prefix in the app clears the info and publishes it
    again right after; that must not flash a repair.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Prepare a timer for one PC entry."""
        self._hass = hass
        self._entry = entry
        self._cancel: CALLBACK_TYPE | None = None

    @callback
    def async_schedule(self) -> None:
        """Start the delay, unless it is already running."""
        if self._cancel is None:
            self._cancel = async_call_later(self._hass, PC_REMOVED_DELAY, self._fire)

    @callback
    def async_cancel(self) -> None:
        """Stop the delay: real info arrived, or the entry unloads."""
        if self._cancel is not None:
            self._cancel()
            self._cancel = None

    @callback
    def _fire(self, _now: datetime) -> None:
        self._cancel = None
        async_create_pc_removed_issue(
            self._hass,
            self._entry.data[CONF_DEVICE_ID],
            self._entry.title,
            self._entry.entry_id,
        )


@callback
def async_delete_pc_removed_issue(hass: HomeAssistant, device_id: str) -> None:
    """Stop offering removal: the PC sent its info again, or its entry is gone."""
    ir.async_delete_issue(hass, DOMAIN, pc_removed_issue_id(device_id))


@callback
def async_delete_orphaned_pc_removed_issues(hass: HomeAssistant) -> None:
    """Delete "PC removed" repairs whose config entry no longer exists.

    The issue is persistent, so one can outlive its entry if the entry was removed
    without our remove hook running.
    """
    registry = ir.async_get(hass)
    prefix = f"{ISSUE_PC_REMOVED}_"
    for (domain, issue_id), issue in list(registry.issues.items()):
        if domain != DOMAIN or not issue_id.startswith(prefix):
            continue
        entry_id = (issue.data or {}).get("entry_id")
        if (
            not isinstance(entry_id, str)
            or hass.config_entries.async_get_entry(entry_id) is None
        ):
            ir.async_delete_issue(hass, DOMAIN, issue_id)


def migration_waiting_issue_id(device_id: str) -> str:
    """Return the issue id for a migration that waits on loaded MQTT entities."""
    return f"{ISSUE_MIGRATION_WAITING}_{device_id}"


# At most this many entity_ids in the repair; the rest is counted.
MIGRATION_WAITING_LISTED = 5


@callback
def async_create_migration_waiting_issue(
    hass: HomeAssistant, entry: ConfigEntry, loaded: list[str]
) -> None:
    """Say that the migration of a PC waits on MQTT entities that are still loaded (#29).

    Not persistent: the wait is measured in memory, so after a restart the repair comes
    back only if the migration still waits that long. Not fixable: the way out is in the
    app or on the broker, and the migration continues by itself.
    """
    listed = [f"- `{entity_id}`" for entity_id in sorted(loaded)]
    if len(listed) > MIGRATION_WAITING_LISTED:
        rest = len(listed) - MIGRATION_WAITING_LISTED
        listed = [*listed[:MIGRATION_WAITING_LISTED], f"- … (+{rest})"]
    ir.async_create_issue(
        hass,
        DOMAIN,
        migration_waiting_issue_id(entry.data[CONF_DEVICE_ID]),
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_MIGRATION_WAITING,
        translation_placeholders={
            "title": entry.title,
            "device_id": entry.data[CONF_DEVICE_ID],
            "entities": "\n".join(listed) if listed else "-",
        },
    )


@callback
def async_delete_migration_waiting_issue(hass: HomeAssistant, device_id: str) -> None:
    """Stop saying the migration waits: it went on, finished, or the entry unloaded."""
    ir.async_delete_issue(hass, DOMAIN, migration_waiting_issue_id(device_id))


@callback
def async_update_issues(
    hass: HomeAssistant,
    device_id: str,
    title: str,
    info: AppInfo | None,
    latest: LatestRelease | None,
) -> None:
    """Create or delete the issues for one PC so they match the current facts."""
    if info is not None and not info.protocol_supported:
        ir.async_create_issue(
            hass,
            DOMAIN,
            protocol_issue_id(device_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_PROTOCOL,
            translation_placeholders={
                "title": title,
                "protocol": str(info.protocol) if info.protocol is not None else "?",
                "supported": str(SUPPORTED_PROTOCOL),
            },
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, protocol_issue_id(device_id))

    if (
        info is not None
        and latest is not None
        and is_outdated_by_minor(info.version, latest.version)
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            outdated_issue_id(device_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            learn_more_url=latest.url,
            # The app updates itself since 0.2.2; one that offers `update_install` can be
            # asked from here (the Install button of its update entity).
            translation_key=(
                ISSUE_OUTDATED_INSTALL
                if CAP_UPDATE_INSTALL in info.features
                else ISSUE_OUTDATED
            ),
            translation_placeholders={
                "title": title,
                "installed": info.version or "?",
                "latest": latest.version,
            },
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, outdated_issue_id(device_id))


@callback
def async_delete_issues(hass: HomeAssistant, device_id: str) -> None:
    """Remove the issues that follow the live info of one PC (on unload).

    The "PC removed" issue stays: it is still true while the entry is unloaded, and it is
    removed with the entry or when the PC sends its info again.
    """
    ir.async_delete_issue(hass, DOMAIN, protocol_issue_id(device_id))
    ir.async_delete_issue(hass, DOMAIN, outdated_issue_id(device_id))
    ir.async_delete_issue(hass, DOMAIN, log_format_issue_id(device_id))


def log_format_issue_id(device_id: str) -> str:
    """Return the issue id for a Teams log the app cannot read."""
    return f"{ISSUE_LOG_FORMAT}_{device_id}"


@callback
def async_update_log_format_issue(
    hass: HomeAssistant, device_id: str, title: str, health: str | None
) -> None:
    """Follow the app's `teams_log_health` (#14).

    The app reports `unknown_format` only after it held for five minutes. Any other known
    state ends the repair; an unreadable value changes nothing (unknown is not "ok").
    """
    if health not in LOG_HEALTH_OPTIONS:
        return
    if health != "unknown_format":
        ir.async_delete_issue(hass, DOMAIN, log_format_issue_id(device_id))
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        log_format_issue_id(device_id),
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        learn_more_url=APP_ISSUES_URL,
        translation_key=ISSUE_LOG_FORMAT,
        translation_placeholders={"title": title},
    )


@callback
def async_delete_settings_issues(hass: HomeAssistant, device_id: str) -> None:
    """Remove the managed-settings repairs of a PC (when its entry is removed).

    Not on unload: deleting an issue forgets that the user ignored it, and a reload
    would then show it again.
    """
    for key in SETTINGS_ISSUES:
        ir.async_delete_issue(hass, DOMAIN, f"{key}_{device_id}")


SETTINGS_ISSUES: tuple[str, ...] = (
    ISSUE_MIGRATE,
    ISSUE_REMOTE_DISABLED,
    ISSUE_DISCOVERY_BACK_ON,
)


@callback
def async_update_settings_issues(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    owns_entities: bool,
    info: AppInfo | None,
    state: SettingsState | None,
) -> None:
    """Show at most one managed-settings repair for a PC (#23).

    Unknown is not "no": without info or settings state the current repairs stay.
    - Not migrated, app with the capabilities, discovery on: "Migrate now" (only once the
      migration exists, `MIGRATION_OFFERED`), or "remote settings off" when the user
      turned remote management off in the app.
    - Migrated, but the app publishes its discovery again: "Discovery back on". The
      integration respects that and never turns it off again by itself.
    """
    if info is None or state is None:
        return
    device_id: str = entry.data[CONF_DEVICE_ID]
    wanted: str | None = None
    if owns_entities:
        if state.ha_discovery:
            wanted = ISSUE_DISCOVERY_BACK_ON
    elif (
        MIGRATION_OFFERED
        and supports_managed_discovery(info.features)
        # A newer app's unknown entities would be lost: update this integration first.
        and not unknown_features(info.features)
        and state.ha_discovery
    ):
        wanted = ISSUE_MIGRATE if state.remote_allowed else ISSUE_REMOTE_DISABLED
    for key in SETTINGS_ISSUES:
        issue_id = f"{key}_{device_id}"
        if key != wanted:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            continue
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=key != ISSUE_REMOTE_DISABLED,
            severity=ir.IssueSeverity.WARNING,
            translation_key=key,
            translation_placeholders={"title": entry.title},
            data={"entry_id": entry.entry_id},
        )
