"""The app's entities as this integration creates them itself (#23).

One row per feature key the app lists in its `info` message. Names, icons and state
translations live in `translations/*.json` and `icons.json` under the same key. Device
class, state class and unit match the app's MQTT Discovery configs exactly, so a migrated
entity keeps one continuous series of long-term statistics.

Everything read from MQTT is untrusted: the parsers below accept only the exact payloads
the app publishes, and anything else becomes `None` (unknown), never an exception.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import re
from typing import Any, Final

from homeassistant.const import Platform
from homeassistant.util import dt as dt_util

# Largest state payload we read. The app's longest is an RFC 3339 timestamp.
MAX_STATE_PAYLOAD: Final = 64
# Largest attributes payload: 14 days of {"date", "minutes", "meetings"}.
MAX_ATTRIBUTES_PAYLOAD: Final = 4096
MAX_HISTORY_DAYS: Final = 31
# Above this a count or a number of minutes is nonsense (and not exact as a float).
MAX_NUMBER: Final = 2**53

# The app publishes "None" for a value it does not know yet.
PAYLOAD_NONE: Final = "None"
PAYLOAD_ON: Final = "ON"
PAYLOAD_OFF: Final = "OFF"
AVAILABILITY_ONLINE: Final = "online"
AVAILABILITY_OFFLINE: Final = "offline"

PRESENCE_OPTIONS: Final = (
    "available",
    "busy",
    "do_not_disturb",
    "away",
    "be_right_back",
    "in_a_meeting",
    "in_a_call",
    "presenting",
    "offline",
    "unknown",
)
LOG_HEALTH_OPTIONS: Final = ("ok", "stale", "unknown_format", "not_found")
# Where the sound of calls goes (app #4): the kind of the PC's default communications
# playback device.
AUDIO_OUTPUT_OPTIONS: Final = ("headset", "speakers", "other", "unknown")
# The app cleans the device name and cuts it to 64 characters.
MAX_DEVICE_NAME: Final = 64
ATTR_DEVICE_NAME: Final = "device_name"
# Minutes since the last keyboard, mouse, touch or pen input (app #5). The app computes
# them from the 32-bit Windows tick count, which wraps after about 49.7 days, and reads the
# last minute before the wrap as 0 (app `core/idle.rs`): it never sends more than 71581.
MAX_IDLE_MINUTES: Final = (2**32 - 1 - 60_000) // 60_000
# Active displays of a PC (app #6). Far above any real desk; more is nonsense.
MAX_DISPLAYS: Final = 64

_DIGITS_RE = re.compile(r"[0-9]{1,16}")
# What the app's sanitizer never leaves in a device name (app `core/audiooutput.rs`):
# control characters and invisible format characters (bidi, zero-width, BOM, tags), white
# space other than a plain space (the app makes every run of white space, also a no-break
# space or a line or paragraph separator, one plain space), and lone surrogates (a Rust
# string cannot hold one; only a JSON escape such as "\ud800" can bring one in here).
_UNSAFE_TEXT_RE = re.compile(
    "[\x00-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e"
    "\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb\U000e0000-\U000e007f"
    "\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
    "\ud800-\udfff]"
)
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

KIND_ON_OFF: Final = "on_off"
KIND_NUMBER: Final = "number"
KIND_ENUM: Final = "enum"
KIND_TIMESTAMP: Final = "timestamp"
KIND_COMMAND: Final = "command"


@dataclass(frozen=True, slots=True)
class AppEntity:
    """One entity of the app, keyed by its feature key."""

    key: str
    platform: Platform
    kind: str
    device_class: str | None = None
    state_class: str | None = None
    unit: str | None = None
    diagnostic: bool = False
    options: tuple[str, ...] | None = None
    # The app also publishes `teamshalink/<id>/<key>/attributes`.
    attributes: bool = False
    # Largest number the app sends for this entity; above it the state is unknown.
    maximum: int | None = None
    # The user can turn this entity off in the app (app #5): while the app's `info` does
    # not list the key, the entity is unavailable instead of showing an old value.
    optional: bool = False


def _binary(
    key: str, device_class: str | None = None, *, optional: bool = False
) -> AppEntity:
    return AppEntity(
        key, Platform.BINARY_SENSOR, KIND_ON_OFF, device_class, optional=optional
    )


def _minutes(
    key: str,
    state_class: str | None,
    *,
    attributes: bool = False,
    maximum: int | None = None,
    optional: bool = False,
) -> AppEntity:
    return AppEntity(
        key,
        Platform.SENSOR,
        KIND_NUMBER,
        device_class="duration",
        state_class=state_class,
        unit="min",
        attributes=attributes,
        maximum=maximum,
        optional=optional,
    )


def _count(
    key: str, state_class: str | None, *, maximum: int | None = None
) -> AppEntity:
    return AppEntity(
        key, Platform.SENSOR, KIND_NUMBER, state_class=state_class, maximum=maximum
    )


_TI = "total_increasing"
_MEASUREMENT = "measurement"

APP_ENTITIES: Final[tuple[AppEntity, ...]] = (
    _binary("teams_running", "running"),
    _binary("in_meeting"),
    _binary("teams_mic_muted"),
    _binary("video_on"),
    _binary("mic_in_use"),
    _binary("camera_in_use"),
    _binary("session_locked"),
    # You share your screen in Teams (app #3). No device class fits; the user can turn
    # the detection off in the app.
    _binary("screen_sharing", optional=True),
    # Mains power, and an external display on a cable (app #6).
    _binary("on_ac_power", "plug"),
    _binary("docked"),
    AppEntity(
        "presence",
        Platform.SENSOR,
        KIND_ENUM,
        device_class="enum",
        options=PRESENCE_OPTIONS,
    ),
    _minutes("meeting_minutes_today", _TI, attributes=True),
    _minutes("meeting_minutes_week", _TI),
    _minutes("meeting_minutes_yesterday", None),
    _minutes("meeting_minutes_last_week", None),
    _minutes("meeting_minutes_total", _TI),
    _count("meetings_today", _TI),
    _count("meetings_week", _TI),
    _count("meetings_last_week", None),
    _count("meetings_total", _TI),
    _minutes("current_meeting_minutes", _MEASUREMENT),
    _minutes("minutes_since_last_meeting", _MEASUREMENT),
    AppEntity(
        "audio_output",
        Platform.SENSOR,
        KIND_ENUM,
        device_class="enum",
        options=AUDIO_OUTPUT_OPTIONS,
        attributes=True,
    ),
    _minutes("idle_minutes", _MEASUREMENT, maximum=MAX_IDLE_MINUTES, optional=True),
    # Active displays (app #6).
    _count("display_count", _MEASUREMENT, maximum=MAX_DISPLAYS),
    AppEntity(
        "teams_log_health",
        Platform.SENSOR,
        KIND_ENUM,
        device_class="enum",
        diagnostic=True,
        options=LOG_HEALTH_OPTIONS,
    ),
    AppEntity(
        "teams_log_last_valid",
        Platform.SENSOR,
        KIND_TIMESTAMP,
        device_class="timestamp",
        diagnostic=True,
    ),
    AppEntity("system_mic_muted", Platform.SWITCH, KIND_ON_OFF, device_class="switch"),
    AppEntity("toast", Platform.NOTIFY, KIND_COMMAND),
)

ENTITIES_BY_KEY: Final[dict[str, AppEntity]] = {e.key: e for e in APP_ENTITIES}

# Protocol 2 capabilities the app lists in `features` after the entity keys. They are no
# entities, so they are not "unknown" either.
CAPABILITIES: Final = frozenset(
    {
        "stats_hourly",
        "toast_rich",
        "managed_settings",
        "ha_discovery_setting",
        "meeting",
        "popup_image",
        "popup_actions",
        "popup_refresh",
        "popup_keep_open",
        "update_install",
    }
)

# Platforms of the app's entities, set up for a PC whose entities this integration owns.
APP_PLATFORMS: Final[tuple[Platform, ...]] = (
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.NOTIFY,
)


def unique_id(device_id: str, key: str) -> str:
    """Return the unique_id of one of this integration's app entities."""
    return f"teams_ha_link_{device_id}_{key}"


def unknown_features(features: tuple[str, ...]) -> list[str]:
    """Return the feature keys that are neither a known entity nor a capability."""
    return [f for f in features if f not in ENTITIES_BY_KEY and f not in CAPABILITIES]


def _text(payload: bytes, limit: int = MAX_STATE_PAYLOAD) -> str | None:
    """Decode a small UTF-8 payload, or None if empty, too large or not text."""
    if not payload or len(payload) > limit:
        return None
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError:
        return None


def parse_on_off(payload: bytes) -> bool | None:
    """Return True for `ON`, False for `OFF`, None for anything else."""
    text = _text(payload)
    if text == PAYLOAD_ON:
        return True
    if text == PAYLOAD_OFF:
        return False
    return None


def parse_number(payload: bytes) -> int | None:
    """Return a non-negative whole number, or None (also for the app's `None`)."""
    text = _text(payload)
    if text is None or not _DIGITS_RE.fullmatch(text):
        return None
    value = int(text)
    return value if value <= MAX_NUMBER else None


def parse_bounded_number(payload: bytes, maximum: int | None) -> int | None:
    """Return a whole number from 0 up to `maximum` (if given), or None.

    Like `parse_number`, so the app's `None`, a sign, a decimal point, padding or
    anything but plain digits is None; a number above `maximum` too.
    """
    value = parse_number(payload)
    if value is None or (maximum is not None and value > maximum):
        return None
    return value


def parse_enum(payload: bytes, options: tuple[str, ...]) -> str | None:
    """Return the value if it is one of `options`, otherwise None.

    A value a newer app added is unknown here rather than an error in Home Assistant.
    """
    text = _text(payload)
    return text if text in options else None


def parse_timestamp(payload: bytes) -> datetime | None:
    """Return an aware datetime from an RFC 3339 payload, or None."""
    text = _text(payload)
    if text is None or text == PAYLOAD_NONE:
        return None
    try:
        value = dt_util.parse_datetime(text)
    except ValueError:
        return None
    if value is None or value.tzinfo is None:
        return None
    return value


def parse_availability(payload: bytes) -> bool | None:
    """Return True for `online`, False for `offline`, None for anything else."""
    text = _text(payload)
    if text == AVAILABILITY_ONLINE:
        return True
    if text == AVAILABILITY_OFFLINE:
        return False
    return None


def parse_history(payload: bytes) -> dict[str, Any] | None:
    """Return `{"history": [...]}` from the attributes payload, or None.

    Only the fields this integration knows, with exact types: `date` (YYYY-MM-DD),
    `minutes` and `meetings` (non-negative whole numbers), at most MAX_HISTORY_DAYS
    entries. Other keys, at the top or per day, are ignored, so a newer app that adds a
    field does not make the whole history disappear.
    """
    text = _text(payload, MAX_ATTRIBUTES_PAYLOAD)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError, RecursionError:
        return None
    if not isinstance(data, dict):
        return None
    history = data.get("history")
    if not isinstance(history, list) or len(history) > MAX_HISTORY_DAYS:
        return None
    clean = [_history_day(item) for item in history]
    if any(day is None for day in clean):
        return None
    return {"history": clean}


def parse_audio_attributes(payload: bytes) -> dict[str, Any] | None:
    """Return `{"device_name": str | None}` from `audio_output/attributes`, or None.

    The app sends `{"device_name": "<name>"}`, or `null` when the name is unknown or the
    user did not turn sending it on (off by default). A name that is not a string, empty,
    longer than MAX_DEVICE_NAME, padded, or holds control or invisible format characters,
    white space other than single plain spaces, or lone surrogates becomes `None`: the
    app's sanitizer never sends such a name. Other keys are ignored.
    """
    text = _text(payload, MAX_ATTRIBUTES_PAYLOAD)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError, RecursionError:
        return None
    if not isinstance(data, dict):
        return None
    name = data.get(ATTR_DEVICE_NAME)
    if not (
        isinstance(name, str)
        and 0 < len(name) <= MAX_DEVICE_NAME
        and name.strip() == name
        and "  " not in name
        and not _UNSAFE_TEXT_RE.search(name)
    ):
        name = None
    return {ATTR_DEVICE_NAME: name}


def _history_day(item: Any) -> dict[str, Any] | None:
    """Return one day of the history with exact types, or None."""
    if not isinstance(item, dict):
        return None
    date, minutes, meetings = (
        item.get("date"),
        item.get("minutes"),
        item.get("meetings"),
    )
    if not (isinstance(date, str) and _DATE_RE.fullmatch(date)):
        return None
    for number in (minutes, meetings):
        if (
            not isinstance(number, int)
            or isinstance(number, bool)
            or not 0 <= number <= MAX_NUMBER
        ):
            return None
    return {"date": date, "minutes": minutes, "meetings": meetings}


def toast_payload(message: str, title: str | None, limit: int) -> str:
    """Return the JSON for the app's `toast/send` topic, at most `limit` bytes.

    The app accepts `{"title"?, "message"}` and cuts the title to 120 and the message to
    1000 characters itself. Here the text is only shortened further when the encoded JSON
    would be larger than the app's payload limit (many multi-byte characters). A lone
    surrogate, which cannot be encoded as UTF-8, becomes `?`.
    """
    title = _encodable(title[:120]) if title else None
    message = _encodable(message[:1000])
    while True:
        data: dict[str, str] = {"message": message}
        if title:
            data["title"] = title
        payload = json.dumps(data, ensure_ascii=False)
        if len(payload.encode("utf-8")) <= limit or not message:
            return payload
        message = message[: len(message) * 9 // 10]


def _encodable(text: str) -> str:
    """Replace what UTF-8 cannot encode (lone surrogates) with `?`."""
    return text.encode("utf-8", "replace").decode("utf-8")
