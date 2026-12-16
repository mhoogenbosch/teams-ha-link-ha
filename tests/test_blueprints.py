"""Tests for the blueprints in the repository."""

from __future__ import annotations

from pathlib import Path

import pytest

from homeassistant.components.blueprint import models, schemas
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
