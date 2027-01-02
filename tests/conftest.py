"""Shared fixtures."""

from __future__ import annotations

from collections.abc import Callable, Generator
import json
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.teams_ha_link import click
from custom_components.teams_ha_link.const import (
    CONF_DEVICE_ID,
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_PC,
)

DEVICE_ID = "my_pc"
PC_NAME = "MY-PC"
TITLE = f"Teams HA Link ({PC_NAME})"
INFO_TOPIC = f"teamshalink/{DEVICE_ID}/info"
RELEASES_URL = "https://api.github.com/repos/mhoogenbosch/teams-ha-link/releases"


def info_payload(**overrides: Any) -> str:
    """Return an info payload like the app publishes (protocol 1)."""
    data: dict[str, Any] = {
        "protocol": 1,
        "version": "0.1.0",
        "arch": "x64",
        "device_id": DEVICE_ID,
        "name": TITLE,
        "features": ["teams_running", "in_meeting", "video_on", "teams_mic_muted"],
    }
    data.update(overrides)
    return json.dumps(data)


def release(tag: str, *, draft: bool = False, prerelease: bool = False) -> dict:
    """Return one GitHub release object."""
    return {
        "tag_name": tag,
        "html_url": f"https://github.com/mhoogenbosch/teams-ha-link/releases/tag/{tag}",
        "draft": draft,
        "prerelease": prerelease,
    }


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable custom integrations in every test."""


@pytest.fixture(autouse=True)
def no_mqtt_misc_loop() -> Generator[None]:
    """Skip the MQTT client's one-second housekeeping timer.

    With the mocked paho client it only lingers after a test ends; it does nothing.
    """
    with patch(
        "homeassistant.components.mqtt.client.MQTT._async_start_misc_periodic",
        return_value=None,
    ):
        yield


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    """Let the clock that times a click run ahead, without the timers."""
    real = click.now
    ahead = 0.0

    def forward(seconds: float) -> None:
        nonlocal ahead
        ahead += seconds

    monkeypatch.setattr(click, "now", lambda: real() + ahead)
    return forward


@pytest.fixture
def pc_entry() -> MockConfigEntry:
    """Return a PC config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=TITLE,
        unique_id=DEVICE_ID,
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PC, CONF_DEVICE_ID: DEVICE_ID},
    )
