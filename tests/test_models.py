"""Tests for info parsing and version comparison."""

from __future__ import annotations

import pytest

from custom_components.teams_ha_link.models import (
    device_id_from_topic,
    is_outdated_by_minor,
    parse_info,
    parse_version,
)
from homeassistant.helpers.json import json_bytes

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
    [
        (1, 1),
        (2, 2),
        (999, 999),
        (1000, None),
        (10**30, None),
        (0, None),
        (-1, None),
        ("1", None),
        (True, None),
        (None, None),
        (1.0, None),
    ],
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
        ("v1.2.3", None),
        ("1.2", (1, 2, 0)),
        ("1.2.3-beta.1", (1, 2, 3)),
        ("abc", None),
        ("1.2.3 [x](https://evil.example)", None),
        ("1.2.3\n", None),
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


# --- H1: hostile JSON never survives parsing ---------------------------------------------


def test_parse_info_keeps_only_validated_fields() -> None:
    payload = info_payload(evil=int("9" * 3000), nested={"a": {"b": [1, 2, {"c": 3}]}})
    info = parse_info(payload)
    assert info is not None
    as_dict = info.as_dict()
    assert set(as_dict) == {
        "protocol",
        "version",
        "arch",
        "device_id",
        "name",
        "features",
    }
    # Serialisable by Home Assistant's own JSON encoder (orjson).
    assert json_bytes(as_dict)


def test_parse_info_survives_deep_nesting() -> None:
    # Too deep for the decoder, or not an object: rejected, never an exception.
    assert parse_info("[" * 3000 + "]" * 3000) is None
    # Deep nesting inside an otherwise valid object is simply dropped.
    info = parse_info('{"protocol": 1, "x": ' + "[" * 2000 + "]" * 2000 + "}")
    assert info is not None
    assert json_bytes(info.as_dict())


def test_features_are_filtered() -> None:
    info = parse_info(
        info_payload(features=["in_meeting", "Bad Feature", {"x": 1}] + ["f"] * 100)
    )
    assert info is not None
    assert info.features[0] == "in_meeting"
    assert "Bad Feature" not in info.features
    assert len(info.features) == 64


# --- H2: no markdown injection through version or name ----------------------------------


@pytest.mark.parametrize(
    "version",
    [
        "0.1.0](https://evil.example/phish)",
        "0.1.0 ![x](http://192.168.1.1/csrf.png)",
        "0.1.0\n\n# Click here",
        "v0.1.0",
        "0.1.0<script>",
        "1" * 10 + ".0",
        "0.1.0-" + "a" * 40,
    ],
)
def test_hostile_versions_are_rejected(version: str) -> None:
    info = parse_info(info_payload(version=version))
    assert info is not None
    assert info.version is None


@pytest.mark.parametrize("version", ["0.1.0", "1.2", "0.2.0-beta.1", "1.0.0+build.5"])
def test_plain_versions_are_kept(version: str) -> None:
    info = parse_info(info_payload(version=version))
    assert info is not None
    assert info.version == version


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Teams HA Link (MY-PC)", "Teams HA Link (MY-PC)"),
        ("Teams HA Link (Büro-Rechner_2.0)", "Teams HA Link (Büro-Rechner_2.0)"),
        ("[Update now](https://evil.example)", "Update now(httpsevil.example)"),
        ("![x](http://192.168.1.1/x.png)", "x(http192.168.1.1x.png)"),
        ("<img src=x onerror=alert(1)>", "img srcx onerroralert(1)"),
        ("PC\n\n# Heading *bold*", "PC Heading bold"),
        ("A" * 200, "A" * 64),
        ("[]<>!*#", None),
    ],
)
def test_names_are_reduced_to_a_safe_set(name: str, expected: str | None) -> None:
    info = parse_info(info_payload(name=name))
    assert info is not None
    assert info.name == expected


# --- N2: the version suffix is dot-separated alphanumeric parts --------------------------


@pytest.mark.parametrize(
    "version",
    ["0.1.0-", "0.1.0-.x", "0.1.0-a.", "0.1.0-a..b", "0.1.0-a_b", "0.1.0+-x"],
)
def test_version_suffix_needs_alphanumeric_parts(version: str) -> None:
    assert parse_info(info_payload(version=version)).version is None
    assert parse_version(version) is None


def test_mqtt_placeholders_are_code_spans_in_descriptions() -> None:
    """N2: values from MQTT in markdown text are put in backticks."""
    import json  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415
    import re  # noqa: PLC0415

    folder = (
        Path(__file__).parents[1]
        / "custom_components"
        / "teams_ha_link"
        / "translations"
    )
    mqtt = "name|version|installed|latest|protocol|title"

    def walk(node: object, key: str = "") -> list[tuple[str, str]]:
        if isinstance(node, dict):
            return [pair for k, v in node.items() for pair in walk(v, k)]
        return [(key, node)] if isinstance(node, str) else []

    checked = 0
    for path in folder.glob("*.json"):
        for key, text in walk(json.loads(path.read_text(encoding="utf-8"))):
            if key not in ("description", "unsupported_protocol"):
                continue
            for match in re.finditer(rf"\{{({mqtt})\}}", text):
                checked += 1
                start, end = match.span()
                assert text[start - 1 : start] == "`" and text[end : end + 1] == "`", (
                    f"{path.name}: {match[0]} not in backticks"
                )
    assert checked >= 16


# --- N3: only ASCII digits ----------------------------------------------------------------


@pytest.mark.parametrize(
    "version", ["\u0661.\u0662.\u0663", "1.\uff12.0", "0.1.\uff10", "\U0001d7cf.0"]
)
def test_versions_need_ascii_digits(version: str) -> None:
    assert parse_info(info_payload(version=version)).version is None
    assert parse_version(version) is None


# --- N6: arch is a plain identifier --------------------------------------------------------


@pytest.mark.parametrize(
    ("arch", "expected"),
    [
        ("x64", "x64"),
        ("arm64", "arm64"),
        ("x86_64", "x86_64"),
        ("x64](https://evil.example)", None),
        ("x64 ", None),
        ("arm-64", None),
        ("١٢", None),
        ("a" * 33, None),
        ("", None),
        (64, None),
    ],
)
def test_arch_is_a_plain_identifier(arch: object, expected: str | None) -> None:
    assert parse_info(info_payload(arch=arch)).arch == expected
