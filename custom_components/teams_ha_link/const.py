"""Constants for the Teams HA Link integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "teams_ha_link"

# MQTT namespace of the app (see the app's docs/SPEC.md, section 4).
TOPIC_BASE: Final = "teamshalink"
INFO_TOPIC_WILDCARD: Final = f"{TOPIC_BASE}/+/info"

# Highest version of the `info` payload layout this integration understands.
SUPPORTED_PROTOCOL: Final = 1

# The app's MQTT Discovery device identifier is `teamshalink_<device_id>`, registered by
# Home Assistant's MQTT integration under the `mqtt` domain.
MQTT_DOMAIN: Final = "mqtt"
DEVICE_IDENTIFIER_PREFIX: Final = "teamshalink_"

# Facts of this integration's companion device (one per PC).
MANUFACTURER: Final = "Teams HA Link"
COMPANION_MODEL: Final = "Home Assistant companion"
# The model of the PC's only device once this integration owns its entities (#23).
APP_MODEL: Final = "Windows tray app"

# Config entry data.
CONF_DEVICE_ID: Final = "device_id"
CONF_ENTRY_TYPE: Final = "entry_type"
CONF_PERSON: Final = "person"
CONF_DEVICES: Final = "devices"
# Set by the migration (#23) once the app's MQTT discovery is off: from then on this
# integration creates the PC's entities itself.
CONF_OWNS_ENTITIES: Final = "owns_entities"
ENTRY_TYPE_PC: Final = "pc"
ENTRY_TYPE_PERSON: Final = "person"

# Largest `info` payload we parse. The app's payload is a few hundred bytes.
MAX_INFO_PAYLOAD: Final = 4096

# More discovery flows than this at once is not a real household: refuse the rest.
MAX_DISCOVERY_FLOWS: Final = 16

# How long the manual "pick a PC" step listens for retained `info` messages.
SCAN_SECONDS: Final = 2.0

# Latest release of the app, from the public GitHub API (unauthenticated).
APP_REPO: Final = "mhoogenbosch/teams-ha-link"
RELEASES_URL: Final = f"https://api.github.com/repos/{APP_REPO}/releases?per_page=100"
APP_ISSUES_URL: Final = f"https://github.com/{APP_REPO}/issues"
RELEASES_PAGE_URL: Final = f"https://github.com/{APP_REPO}/releases"
RELEASE_POLL_INTERVAL: Final = timedelta(hours=6)

# Issue ids (suffixed with the device id).
ISSUE_OUTDATED: Final = "app_outdated"
# The same issue for an app that offers Install from Home Assistant (`update_install`).
ISSUE_OUTDATED_INSTALL: Final = "app_outdated_install"
ISSUE_PROTOCOL: Final = "unsupported_protocol"
ISSUE_PC_REMOVED: Final = "pc_removed"
# Managed settings (#23 part B). "Migrate now": the user asks the app to turn its MQTT
# discovery off. "Remote settings off": the user turned remote management off in the app.
# "Discovery back on": a migrated PC whose app publishes its discovery again.
ISSUE_MIGRATE: Final = "migrate_entities"
ISSUE_REMOTE_DISABLED: Final = "remote_settings_disabled"
ISSUE_DISCOVERY_BACK_ON: Final = "discovery_back_on"
# A migration that waits too long on MQTT entities that are still loaded (#29).
ISSUE_MIGRATION_WAITING: Final = "migration_waiting"
# On since the migration itself exists (#23 part C). Was off in part B: turning the app's
# discovery off without the migration would have left the PC without entities.
MIGRATION_OFFERED: Final = True
# The app can no longer read the Teams log, usually after a Teams update (#14).
ISSUE_LOG_FORMAT: Final = "teams_log_unknown_format"
# Seconds without real info after a clear before the "PC removed" repair appears. A
# change of only the discovery prefix in the app clears and then republishes the info.
PC_REMOVED_DELAY: Final = 45

# Keys of the app's MQTT Discovery entities used by triggers, conditions and the aggregate.
KEY_LOG_HEALTH: Final = "teams_log_health"
KEY_IN_MEETING: Final = "in_meeting"
KEY_VIDEO_ON: Final = "video_on"
KEY_TEAMS_MIC_MUTED: Final = "teams_mic_muted"
