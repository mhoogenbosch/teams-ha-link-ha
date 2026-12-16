"""Copy the bundled automation blueprints into the user's blueprint folder.

Each blueprint is copied once. A file that already exists is never overwritten, and a
blueprint the user deleted is not copied again (the names already offered are remembered).
"""

from __future__ import annotations

import logging
from pathlib import Path
import shutil

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

BUNDLED_DIR = Path(__file__).parent / "blueprints" / "automation"
STORAGE_KEY = f"{DOMAIN}.blueprints"
STORAGE_VERSION = 1
DATA_BLUEPRINTS_DONE: HassKey[bool] = HassKey(f"{DOMAIN}_blueprints_done")


def _copy_new(target_dir: Path, already_offered: set[str]) -> list[str]:
    """Copy blueprints that were never offered before. Return the names now offered."""
    offered: list[str] = []
    for source in sorted(BUNDLED_DIR.glob("*.yaml")):
        if source.name in already_offered:
            continue
        offered.append(source.name)
        target = target_dir / source.name
        if target.exists():
            continue
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    return offered


async def async_install_blueprints(hass: HomeAssistant) -> None:
    """Offer the bundled blueprints once per Home Assistant run."""
    if hass.data.get(DATA_BLUEPRINTS_DONE):
        return
    hass.data[DATA_BLUEPRINTS_DONE] = True

    store: Store[dict[str, list[str]]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
    stored = await store.async_load() or {}
    already = set(stored.get("offered", []))
    target_dir = Path(hass.config.path("blueprints", "automation", DOMAIN))
    try:
        new = await hass.async_add_executor_job(_copy_new, target_dir, already)
    except OSError as err:
        _LOGGER.warning("Could not copy the bundled blueprints: %s", err)
        return
    if new:
        await store.async_save({"offered": sorted(already | set(new))})
