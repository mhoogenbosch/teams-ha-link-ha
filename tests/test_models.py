"""Tests for info parsing and version comparison."""

from __future__ import annotations

import pytest

from custom_components.teams_ha_link.models import (
    device_id_from_topic,
    is_outdated_by_minor,
    parse_info,
    parse_version,
)

from .conftest import DEVICE_ID, TITLE, info_payload


def test_parse_info_protocol_1() -> None:
    info = parse_info(info_payload())
    assert info is not None
    assert info.protocol == 1
    assert info.protocol_supported
    assert info.version == "0.1.0"
    assert info.arch == "x64"
    assert info.device_id == DEVICE_ID
    assert info.name == TITLE
    assert "in_meeting" in info.features


def test_parse_info_bytes() -> None:
    info = parse_info(info_payload().encode())
    assert info is not None
    assert info.version == "0.1.0"


@pytest.mark.parametrize(
    "payload",
    ["", "not json", "[]", "42", "x" * 5000, b"\xff\xfe", b"{" + b" " * 5000 + b"}"],
)
def test_parse_info_rejects_garbage(payload: str | bytes) -> None:
    assert parse_info(payload) is None


@pytest.mark.parametrize(
    ("protocol", "expected"),
    [(1, 1), (2, 2), ("1", None), (True, None), (None, None), (1.0, None)],
)
def test_parse_info_protocol_types(protocol: object, expected: int | None) -> None:
    info = parse_info(info_payload(protocol=protocol))
    assert info is not None
    assert info.protocol == expected
    assert info.protocol_supported is (expected == 1)


def test_parse_info_missing_protocol() -> None:
    info = parse_info('{"version": "0.1.0"}')
    assert info is not None
    assert info.protocol is None
    assert not info.protocol_supported


def test_parse_info_bad_fields_become_none() -> None:
    info = parse_info(
        info_payload(version=12, device_id="Bad-Id!", name="", features=[1, "ok"])
    )
    assert info is not None
    assert info.version is None
    assert info.device_id is None
    assert info.name is None
    assert info.features == ("ok",)


@pytest.mark.parametrize(
    ("topic", "expected"),
    [
        ("teamshalink/my_pc/info", "my_pc"),
        ("teamshalink/MY_PC/info", None),
        ("teamshalink/my_pc/availability", None),
        ("other/my_pc/info", None),
        ("teamshalink/a/b/info", None),
    ],
)
def test_device_id_from_topic(topic: str, expected: str | None) -> None:
    assert device_id_from_topic(topic) == expected


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.1.0", (0, 1, 0)),
        ("v1.2.3", (1, 2, 3)),
        ("1.2", (1, 2, 0)),
        ("1.2.3-beta.1", (1, 2, 3)),
        ("abc", None),
        (None, None),
        ("", None),
    ],
)
def test_parse_version(version: str | None, expected: tuple | None) -> None:
    assert parse_version(version) == expected


@pytest.mark.parametrize(
    ("installed", "latest", "outdated"),
    [
        ("0.1.0", "0.1.5", False),  # patch only
        ("0.1.0", "0.2.0", True),  # one minor
        ("0.1.9", "0.3.0", True),
        ("0.9.0", "1.0.0", True),  # major
        ("1.0.0", "0.9.0", False),  # newer than latest
        ("0.2.0", "0.2.0", False),
        ("dev", "0.2.0", False),  # unparsable never counts
        ("0.1.0", None, False),
        (None, "0.2.0", False),
    ],
)
def test_is_outdated_by_minor(
    installed: str | None, latest: str | None, outdated: bool
) -> None:
    assert is_outdated_by_minor(installed, latest) is outdated
