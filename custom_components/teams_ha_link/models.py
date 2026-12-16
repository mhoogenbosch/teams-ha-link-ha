"""Parsing of the app's retained `info` payload and version helpers.

Everything here is pure Python, so it is easy to test. MQTT payloads are untrusted: every
field is type-checked and anything unexpected becomes `None` instead of raising.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

from .const import MAX_INFO_PAYLOAD, SUPPORTED_PROTOCOL, TOPIC_BASE

_DEVICE_ID_RE = re.compile(r"[a-z0-9_]{1,64}")
_FEATURE_RE = re.compile(r"[a-z0-9_]{1,64}")
_ARCH_RE = re.compile(r"[A-Za-z0-9_]{1,32}")  # such as x64, arm64
_MAX_FEATURES = 64
_MAX_PROTOCOL = 1000
# A version as the app publishes it. Matched in full (re.fullmatch), so nothing can
# follow it: values end up in markdown (repairs, the discovery dialog), where the
# translations also put them in a code span. The suffix is dot-separated alphanumeric
# parts (semver pre-release/build style) of at most 32 characters.
_VERSION_RE = re.compile(
    r"([0-9]{1,5})\.([0-9]{1,5})(?:\.([0-9]{1,5}))?"
    r"(?P<suffix>[-+][0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?"
)
_MAX_VERSION_SUFFIX = 33  # the sign plus 32 characters
_NAME_EXTRA_CHARS = frozenset(" -_.()")
_MAX_NAME = 64


@dataclass(frozen=True, slots=True)
class AppInfo:
    """The app's `teamshalink/<device_id>/info` payload, validated field by field."""

    protocol: int | None
    version: str | None
    arch: str | None
    device_id: str | None
    name: str | None
    features: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """Return the validated fields only: flat, small and safe to serialise.

        Never the received JSON itself: that may hold huge integers or deep nesting
        that break JSON serialisation elsewhere in Home Assistant.
        """
        return {
            "protocol": self.protocol,
            "version": self.version,
            "arch": self.arch,
            "device_id": self.device_id,
            "name": self.name,
            "features": list(self.features),
        }

    @property
    def protocol_supported(self) -> bool:
        """Return True if this integration understands the payload layout."""
        return self.protocol == SUPPORTED_PROTOCOL


def _str_or_none(value: Any, max_len: int = 128) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= max_len:
        return value
    return None


def _match_or_none(pattern: re.Pattern[str], value: Any) -> str | None:
    if isinstance(value, str) and pattern.fullmatch(value):
        return value
    return None


def clean_version(value: Any) -> str | None:
    """Return the version if it is a plain version number, otherwise None."""
    if isinstance(value, str) and _match_version(value) is not None:
        return value
    return None


def _match_version(value: str) -> re.Match[str] | None:
    match = _VERSION_RE.fullmatch(value)
    if match is None or len(match["suffix"] or "") > _MAX_VERSION_SUFFIX:
        return None
    return match


def clean_name(value: Any) -> str | None:
    """Keep only letters, digits, spaces and `-_.()`, at most 64 characters.

    The name is shown in markdown (the discovery dialog, repairs), so link and image
    syntax, HTML and line breaks must not survive.
    """
    if not isinstance(value, str):
        return None
    kept = "".join(
        c for c in value if c.isalpha() or c.isdecimal() or c in _NAME_EXTRA_CHARS
    )
    cleaned = " ".join(kept.split())[:_MAX_NAME].strip()
    return cleaned or None


def parse_info(payload: str | bytes | bytearray) -> AppInfo | None:
    """Parse an `info` payload. Return None if it is empty, too large or not a JSON object."""
    if isinstance(payload, (bytes, bytearray)):
        if len(payload) > MAX_INFO_PAYLOAD:
            return None
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not payload or len(payload) > MAX_INFO_PAYLOAD:
        return None
    try:
        data = json.loads(payload)
    except ValueError, RecursionError:
        return None
    return info_from_dict(data)


def info_from_dict(data: Any) -> AppInfo | None:
    """Build an AppInfo from an already decoded `info` object, or None if it is not one."""
    if not isinstance(data, dict):
        return None
    protocol = data.get("protocol")
    if (
        not isinstance(protocol, int)
        or isinstance(protocol, bool)
        or not 0 < protocol < _MAX_PROTOCOL
    ):
        protocol = None
    features = data.get("features")
    feature_list: tuple[str, ...] = ()
    if isinstance(features, list):
        feature_list = tuple(
            f for f in features if isinstance(f, str) and _FEATURE_RE.fullmatch(f)
        )[:_MAX_FEATURES]
    device_id = _str_or_none(data.get("device_id"), 64)
    if device_id is not None and not _DEVICE_ID_RE.fullmatch(device_id):
        device_id = None
    return AppInfo(
        protocol=protocol,
        version=clean_version(data.get("version")),
        arch=_match_or_none(_ARCH_RE, data.get("arch")),
        device_id=device_id,
        name=clean_name(data.get("name")),
        features=feature_list,
    )


def device_id_from_topic(topic: str) -> str | None:
    """Return `<device_id>` from `teamshalink/<device_id>/info`, or None."""
    parts = topic.split("/")
    if len(parts) != 3 or parts[0] != TOPIC_BASE or parts[2] != "info":
        return None
    if not _DEVICE_ID_RE.fullmatch(parts[1]):
        return None
    return parts[1]


def parse_version(version: str | None) -> tuple[int, int, int] | None:
    """Return (major, minor, patch) for `1.2.3`, `1.2` or `1.2.3-beta.1`, or None."""
    if not version:
        return None
    match = _match_version(version)
    if match is None:
        return None
    return (int(match[1]), int(match[2]), int(match[3] or 0))


def is_outdated_by_minor(installed: str | None, latest: str | None) -> bool:
    """Return True if `installed` is behind `latest` by at least one minor version.

    Patch differences do not count. Unparsable versions never count as outdated.
    """
    inst = parse_version(installed)
    last = parse_version(latest)
    if inst is None or last is None:
        return False
    return inst[:2] < last[:2]
