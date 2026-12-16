"""In-memory cache of the last `info` message seen per PC.

The manual "pick a PC" step cannot rely on the broker resending retained messages: Home
Assistant's MQTT discovery already subscribes to `teamshalink/+/info`, and a second
subscription to the same topic does not make the broker send the retained messages again
(issue #2). So the info is remembered where it does arrive: in the discovery step and in
each PC entry's own subscription.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .models import AppInfo

DATA_SEEN: HassKey[dict[str, AppInfo]] = HassKey(f"{DOMAIN}_seen")


@callback
def async_remember_info(
    hass: HomeAssistant, device_id: str, info: AppInfo | None
) -> None:
    """Remember the latest info of a PC; None (a cleared message) forgets it."""
    seen = hass.data.setdefault(DATA_SEEN, {})
    if info is None:
        seen.pop(device_id, None)
    else:
        seen[device_id] = info


@callback
def async_seen_infos(hass: HomeAssistant) -> dict[str, AppInfo]:
    """Return a copy of all remembered infos by device id."""
    return dict(hass.data.get(DATA_SEEN, {}))
