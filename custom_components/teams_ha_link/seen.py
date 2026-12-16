"""In-memory cache of the last `info` message seen per PC.

The manual "pick a PC" step cannot rely on the broker resending retained messages. Home
Assistant's MQTT discovery already subscribes to `teamshalink/+/info`, and in issue #2 a
second subscription to the same topic did not bring the retained messages back. That was
observed on a live install, not measured in isolation, so the exact cause (broker or HA's
MQTT client sharing the subscription) is not pinned down. Either way the info is
remembered where it does arrive: in the discovery step and in each PC entry's own
subscription.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .models import AppInfo

DATA_SEEN: HassKey[dict[str, AppInfo]] = HassKey(f"{DOMAIN}_seen")

# Upper bound, so a flood of fake `info` topics cannot grow memory without limit.
MAX_SEEN = 32


@callback
def async_remember_info(
    hass: HomeAssistant, device_id: str, info: AppInfo | None
) -> None:
    """Remember the latest info of a PC; None (a cleared message) forgets it.

    Keeps at most MAX_SEEN PCs; the one not heard from for the longest is dropped.
    """
    seen = hass.data.setdefault(DATA_SEEN, {})
    seen.pop(device_id, None)
    if info is None:
        return
    seen[device_id] = info  # (re)inserted last: dicts keep insertion order
    while len(seen) > MAX_SEEN:
        del seen[next(iter(seen))]


@callback
def async_seen_infos(hass: HomeAssistant) -> dict[str, AppInfo]:
    """Return a copy of all remembered infos by device id."""
    return dict(hass.data.get(DATA_SEEN, {}))
