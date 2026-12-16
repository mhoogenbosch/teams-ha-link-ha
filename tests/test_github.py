"""Tests for picking the latest release and polling GitHub."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.teams_ha_link.github import (
    DATA_RELEASES,
    async_get_release_coordinator,
    pick_latest,
)
from homeassistant.core import HomeAssistant

from .conftest import RELEASES_URL, release


def test_pick_latest_skips_drafts_and_prereleases() -> None:
    latest = pick_latest(
        [
            release("v0.3.0", draft=True),
            release("v0.2.1", prerelease=True),
            release("v0.2.0"),
            release("v0.1.0"),
        ]
    )
    assert latest is not None
    assert latest.version == "0.2.0"
    assert latest.url.endswith("/v0.2.0")


def test_pick_latest_uses_highest_version_not_order() -> None:
    latest = pick_latest([release("v0.1.0"), release("v0.10.0"), release("v0.9.0")])
    assert latest is not None
    assert latest.version == "0.10.0"


def test_pick_latest_ignores_junk() -> None:
    assert pick_latest(None) is None
    assert pick_latest({"message": "rate limited"}) is None
    assert pick_latest([]) is None
    assert pick_latest(["x", {"tag_name": "nightly", "html_url": "u"}]) is None
    # Missing draft/prerelease flags are not trusted as stable.
    assert pick_latest([{"tag_name": "v1.0.0", "html_url": "u"}]) is None


# --- L3: GitHub data is untrusted too ----------------------------------------------------


@pytest.mark.parametrize(
    "tag", ["v9.9.9-evil", "v9.9.9 ", "v1.2.3.4", "release-1.2", "v" + "9" * 6 + ".0"]
)
def test_pick_latest_needs_a_plain_stable_tag(tag: str) -> None:
    assert pick_latest([release(tag), release("v0.1.0")]).version == "0.1.0"


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/mhoogenbosch/teams-ha-link/releases/tag/v6.6.6",
        "https://evil.example/mhoogenbosch/teams-ha-link/releases/tag/v1.0.0",
        "https://github.com/mhoogenbosch/teams-ha-link-evil/releases/tag/v1.0.0",
        "javascript:alert(1)",
        None,
    ],
)
def test_pick_latest_ignores_the_api_link(url: str | None) -> None:
    """N4: the link is built from the validated tag, never taken from the API."""
    item = release("v1.0.0")
    item["html_url"] = url
    latest = pick_latest([item])
    assert latest is not None
    assert (
        latest.url
        == "https://github.com/mhoogenbosch/teams-ha-link/releases/tag/v1.0.0"
    )


def test_pick_latest_ignores_a_lookalike_own_link() -> None:
    """N4: even a link inside the app's releases is not trusted (other tag, query)."""
    item = release("v1.0.0")
    item["html_url"] = (
        "https://github.com/mhoogenbosch/teams-ha-link/releases/download/x/evil.exe"
    )
    assert pick_latest([item]).url.endswith("/releases/tag/v1.0.0")


async def test_coordinator_survives_odd_json(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RELEASES_URL, text="[" * 5000 + "]" * 5000)
    coordinator = await async_get_release_coordinator(hass)
    assert coordinator.data is None


async def test_coordinator_fetches_and_throttles(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RELEASES_URL, json=[release("v0.2.0")])
    coordinator = await async_get_release_coordinator(hass)
    assert coordinator.data is not None
    assert coordinator.data.version == "0.2.0"
    assert aioclient_mock.call_count == 1
    assert hass.data[DATA_RELEASES] is coordinator

    # NIT: one page of 100, so a run of pre-releases cannot push the stable one out.
    assert aioclient_mock.mock_calls[0][1].query["per_page"] == "100"

    # A second PC within six hours reuses the data without asking GitHub again.
    assert await async_get_release_coordinator(hass) is coordinator
    assert aioclient_mock.call_count == 1


async def test_coordinator_handles_http_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(RELEASES_URL, status=403, json={"message": "rate limit"})
    coordinator = await async_get_release_coordinator(hass)
    assert coordinator.data is None
    assert not coordinator.last_update_success
    # Failure does not cause a retry storm: the next PC does not poll again.
    await async_get_release_coordinator(hass)
    assert aioclient_mock.call_count == 1


@pytest.mark.parametrize("tag", ["v\u0661.\u0662.\u0663", "v1.\uff12.0"])
def test_pick_latest_needs_ascii_digits(tag: str) -> None:
    """N3: unicode digits are not a version."""
    assert pick_latest([release(tag), release("v0.1.0")]).version == "0.1.0"
