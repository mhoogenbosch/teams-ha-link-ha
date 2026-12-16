"""Latest app release from the public GitHub API.

One coordinator is shared by all PCs: it polls at most every six hours, unauthenticated
(GitHub allows 60 requests an hour per IP address without a token). It lives in
hass.data for the whole Home Assistant run, so reloading or re-adding a PC neither loses
the last result nor resets the six-hour brake. With no PC listening it does not poll:
the coordinator stops its timer when its last listener goes.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import logging
import re
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import (
    DOMAIN,
    RELEASE_HTML_PREFIX,
    RELEASE_POLL_INTERVAL,
    RELEASES_PAGE_URL,
    RELEASES_URL,
)

_LOGGER = logging.getLogger(__name__)

DATA_RELEASES: HassKey[ReleaseCoordinator] = HassKey(f"{DOMAIN}_releases")

# A stable release tag: "v1.2.3" or "1.2", nothing before or after (re.fullmatch), and
# bounded digit runs so int() stays cheap. "v9.9.9-evil" is not a stable 9.9.9.
_STABLE_TAG_RE = re.compile(r"[vV]?([0-9]{1,5})\.([0-9]{1,5})(?:\.([0-9]{1,5}))?")


@dataclass(frozen=True, slots=True)
class LatestRelease:
    """The newest published, non-prerelease app release."""

    version: str
    url: str


def pick_latest(releases: Any) -> LatestRelease | None:
    """Pick the highest stable release from a GitHub `releases` list.

    Drafts and prereleases never count as latest, and neither do tags that are not a
    plain version number. A release link that does not point to the app's own release
    pages is replaced by the plain releases page.
    """
    if not isinstance(releases, list):
        return None
    best: tuple[tuple[int, int, int], LatestRelease] | None = None
    for release in releases:
        if not isinstance(release, dict):
            continue
        if release.get("draft") is not False or release.get("prerelease") is not False:
            continue
        tag = release.get("tag_name")
        if not isinstance(tag, str) or (match := _STABLE_TAG_RE.fullmatch(tag)) is None:
            continue
        parsed = (int(match[1]), int(match[2]), int(match[3] or 0))
        url = release.get("html_url")
        if not isinstance(url, str) or not url.startswith(RELEASE_HTML_PREFIX):
            url = RELEASES_PAGE_URL
        version = tag[1:] if tag[:1] in ("v", "V") else tag
        if best is None or parsed > best[0]:
            best = (parsed, LatestRelease(version=version, url=url))
    return best[1] if best else None


class ReleaseCoordinator(DataUpdateCoordinator[LatestRelease | None]):
    """Polls GitHub for the latest app release."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=None,
            name=f"{DOMAIN} releases",
            update_interval=RELEASE_POLL_INTERVAL,
        )
        self._refresh_lock = asyncio.Lock()
        self._last_attempt: datetime | None = None

    async def _async_update_data(self) -> LatestRelease | None:
        self._last_attempt = dt_util.utcnow()
        session = async_get_clientsession(self.hass)
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        try:
            async with session.get(
                RELEASES_URL,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    raise UpdateFailed(f"GitHub returned HTTP {resp.status}")
                data = await resp.json(content_type=None)
            return pick_latest(data)
        except (aiohttp.ClientError, TimeoutError, ValueError, RecursionError) as err:
            raise UpdateFailed(f"Could not fetch releases: {err}") from err

    async def async_refresh_if_due(self) -> None:
        """Refresh unless GitHub was already asked within the poll interval."""
        async with self._refresh_lock:
            last = self._last_attempt
            if last is None or dt_util.utcnow() - last >= RELEASE_POLL_INTERVAL:
                await self.async_refresh()


async def async_get_release_coordinator(hass: HomeAssistant) -> ReleaseCoordinator:
    """Return the shared coordinator, refreshing it when it has not polled recently.

    A failed refresh is fine: the update entity then shows no latest version and no
    outdated issue is raised.
    """
    coordinator = hass.data.get(DATA_RELEASES)
    if coordinator is None:
        coordinator = hass.data[DATA_RELEASES] = ReleaseCoordinator(hass)
    await coordinator.async_refresh_if_due()
    return coordinator
