"""Repair issues: app outdated, and an `info` protocol this integration does not know."""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, ISSUE_OUTDATED, ISSUE_PROTOCOL, SUPPORTED_PROTOCOL
from .github import LatestRelease
from .models import AppInfo, is_outdated_by_minor


def outdated_issue_id(device_id: str) -> str:
    """Return the issue id for an outdated app on one PC."""
    return f"{ISSUE_OUTDATED}_{device_id}"


def protocol_issue_id(device_id: str) -> str:
    """Return the issue id for an unsupported protocol on one PC."""
    return f"{ISSUE_PROTOCOL}_{device_id}"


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
            translation_key=ISSUE_OUTDATED,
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
    """Remove all issues for one PC."""
    ir.async_delete_issue(hass, DOMAIN, protocol_issue_id(device_id))
    ir.async_delete_issue(hass, DOMAIN, outdated_issue_id(device_id))
