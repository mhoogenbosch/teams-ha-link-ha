"""Tests for the bundled blueprints and their installer."""

from __future__ import annotations

from pathlib import Path

import pytest

from custom_components.teams_ha_link import blueprints
from homeassistant.components.blueprint import models, schemas
from homeassistant.core import HomeAssistant
from homeassistant.util.yaml import load_yaml_dict

BUNDLED = sorted(blueprints.BUNDLED_DIR.glob("*.yaml"))


def test_blueprints_are_bundled() -> None:
    assert {p.name for p in BUNDLED} == {
        "do_not_disturb_lamp.yaml",
        "lower_media_volume_during_meetings.yaml",
    }


@pytest.mark.parametrize("path", BUNDLED, ids=lambda p: p.name)
def test_blueprint_is_valid(path: Path) -> None:
    blueprint = models.Blueprint(
        load_yaml_dict(path),
        expected_domain="automation",
        schema=schemas.BLUEPRINT_SCHEMA,
    )
    assert blueprint.domain == "automation"
    assert "meeting_sensor" in blueprint.inputs


async def test_installer_copies_once(hass: HomeAssistant, tmp_path: Path) -> None:
    hass.config.config_dir = str(tmp_path)
    target = tmp_path / "blueprints" / "automation" / "teams_ha_link"

    await blueprints.async_install_blueprints(hass)
    copied = sorted(p.name for p in target.glob("*.yaml"))
    assert copied == [p.name for p in BUNDLED]

    # A user edit is kept, and a deleted blueprint is not brought back.
    (target / BUNDLED[0].name).write_text("# mine\n")
    (target / BUNDLED[1].name).unlink()
    hass.data.pop(blueprints.DATA_BLUEPRINTS_DONE)
    await blueprints.async_install_blueprints(hass)
    assert (target / BUNDLED[0].name).read_text() == "# mine\n"
    assert not (target / BUNDLED[1].name).exists()
