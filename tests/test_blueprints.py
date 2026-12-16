"""Tests for the blueprints in the repository."""

from __future__ import annotations

from pathlib import Path
import shutil

import pytest
from pytest_homeassistant_custom_component.common import async_mock_service

from homeassistant.components import automation
from homeassistant.components.blueprint import models, schemas
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import load_yaml_dict

BLUEPRINT_DIR = (
    Path(__file__).parent.parent / "blueprints" / "automation" / "teams_ha_link"
)
BLUEPRINTS = sorted(BLUEPRINT_DIR.glob("*.yaml"))


def test_blueprints_exist() -> None:
    assert {p.name for p in BLUEPRINTS} == {
        "do_not_disturb_lamp.yaml",
        "lower_media_volume_during_meetings.yaml",
    }


@pytest.mark.parametrize("path", BLUEPRINTS, ids=lambda p: p.name)
def test_blueprint_is_valid(path: Path) -> None:
    blueprint = models.Blueprint(
        load_yaml_dict(path),
        expected_domain="automation",
        schema=schemas.BLUEPRINT_SCHEMA,
    )
    assert blueprint.domain == "automation"
    assert "meeting_sensor" in blueprint.inputs
    source_url = blueprint.metadata["source_url"]
    assert source_url.endswith(
        f"/blob/main/blueprints/automation/teams_ha_link/{path.name}"
    )


# --- M3: the "off" side only runs on a real on -> off change --------------------------

MEETING = "binary_sensor.office_pc_in_meeting"


async def _setup_blueprint(
    hass: HomeAssistant, tmp_path: Path, name: str, inputs: dict
) -> None:
    target = tmp_path / "blueprints" / "automation" / "teams_ha_link"
    target.mkdir(parents=True)
    shutil.copy(BLUEPRINT_DIR / name, target / name)
    hass.config.config_dir = str(tmp_path)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "use_blueprint": {"path": f"teams_ha_link/{name}", "input": inputs}
            }
        },
    )
    await hass.async_block_till_done()


async def test_lamp_ignores_unavailable_to_off(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    turn_on = async_mock_service(hass, "light", "turn_on")
    turn_off = async_mock_service(hass, "light", "turn_off")
    hass.states.async_set(MEETING, STATE_OFF)
    await _setup_blueprint(
        hass,
        tmp_path,
        "do_not_disturb_lamp.yaml",
        {"meeting_sensor": MEETING, "lamp": {"entity_id": "light.desk"}},
    )

    hass.states.async_set(MEETING, STATE_ON)
    await hass.async_block_till_done()
    assert len(turn_on) == 1

    # PC goes offline mid-meeting and comes back "off": the lamp is left alone.
    hass.states.async_set(MEETING, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    hass.states.async_set(MEETING, STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set(MEETING, STATE_UNKNOWN)
    await hass.async_block_till_done()
    hass.states.async_set(MEETING, STATE_OFF)
    await hass.async_block_till_done()
    assert turn_off == []

    # A real end of a meeting turns it off.
    hass.states.async_set(MEETING, STATE_ON)
    await hass.async_block_till_done()
    hass.states.async_set(MEETING, STATE_OFF)
    await hass.async_block_till_done()
    assert len(turn_off) == 1


async def test_volume_ignores_unavailable_to_off(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    volume_set = async_mock_service(hass, "media_player", "volume_set")
    hass.states.async_set(MEETING, STATE_OFF)
    hass.states.async_set("media_player.kitchen", "playing", {"volume_level": 0.1})
    await _setup_blueprint(
        hass,
        tmp_path,
        "lower_media_volume_during_meetings.yaml",
        {
            "meeting_sensor": MEETING,
            "media_players": ["media_player.kitchen"],
            "meeting_volume": 10,
            "normal_volume": 30,
        },
    )

    # The player sits at the meeting volume, but nothing ended: do not raise it.
    hass.states.async_set(MEETING, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    hass.states.async_set(MEETING, STATE_OFF)
    await hass.async_block_till_done()
    assert volume_set == []

    hass.states.async_set(MEETING, STATE_ON)
    await hass.async_block_till_done()
    hass.states.async_set(MEETING, STATE_OFF)
    await hass.async_block_till_done()
    assert [c.data["volume_level"] for c in volume_set] == [0.3]
