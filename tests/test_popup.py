"""The action teams_ha_link.show_popup: a window with a large camera picture (#101)."""

from __future__ import annotations

import asyncio
import base64
from datetime import timedelta
import io
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from PIL import Image
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_mqtt_message,
    async_fire_time_changed,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MqttMockHAClient
import voluptuous as vol

from custom_components.teams_ha_link.const import DOMAIN
from custom_components.teams_ha_link.popup import (
    ANSWER_MARGIN,
    CAP_POPUP_ACTIONS,
    EVENT_POPUP_RESULT,
    IMAGE_BUDGET,
    MAX_PATH,
    MAX_PENDING_POPUPS,
    MAX_POPUP_PAYLOAD,
    PopupButton,
    PopupTooLargeError,
    image_max_side,
    popup_payload,
    valid_path,
)
from custom_components.teams_ha_link.services import SHOW_POPUP_SCHEMA
from custom_components.teams_ha_link.toast import shrink_image
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, selector
from homeassistant.util.dt import utcnow
from homeassistant.util.yaml import load_yaml_dict

from .conftest import DEVICE_ID, INFO_TOPIC, RELEASES_URL, info_payload, release

BASE = f"teamshalink/{DEVICE_ID}"
SHOW_TOPIC = f"{BASE}/popup/show"
RESULT_TOPIC = f"{BASE}/popup/result"
FEATURES = ["in_meeting", "toast", "toast_rich", "popup_image"]
SNAPSHOT = "custom_components.teams_ha_link.services.async_camera_snapshot"


def _jpeg(width: int, height: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(out, format="JPEG")
    return out.getvalue()


# --- Pure helpers -------------------------------------------------------------------


def test_payload_shape() -> None:
    data = json.loads(
        popup_payload(
            "abc", title="Front door", image=b"\xff\xd8jpeg", timeout=20, width=800
        )
    )
    assert data == {
        "id": "abc",
        "title": "Front door",
        "image": base64.b64encode(b"\xff\xd8jpeg").decode(),
        "timeout": 20,
        "width": 800,
    }
    plain = json.loads(popup_payload("x", title=None, image=b"j", timeout=5, width=640))
    assert set(plain) == {"id", "image", "timeout", "width"}


def test_payload_title_on_one_line_cut_and_encodable() -> None:
    data = json.loads(
        popup_payload(
            "x", title="a\nb\ud800" + "t" * 500, image=b"j", timeout=15, width=640
        )
    )
    assert data["title"].startswith("a b?")
    assert len(data["title"]) == 120


def test_payload_size_cap() -> None:
    with pytest.raises(PopupTooLargeError):
        popup_payload(
            "x", title=None, image=b"0" * MAX_POPUP_PAYLOAD, timeout=15, width=640
        )


def test_image_budget_fits_the_app() -> None:
    """The base64 of the largest picture stays within the app's 1 MiB and 1.5 MiB."""
    assert IMAGE_BUDGET * 4 // 3 <= 1024 * 1024
    payload = popup_payload(
        "x" * 64, title="t" * 120, image=b"0" * IMAGE_BUDGET, timeout=120, width=1600
    )
    assert len(payload.encode()) <= MAX_POPUP_PAYLOAD


@pytest.mark.parametrize(
    ("width", "side"), [(240, 480), (640, 1280), (960, 1920), (1600, 1920)]
)
def test_image_max_side(width: int, side: int) -> None:
    assert image_max_side(width) == side


def test_shrink_for_a_popup_keeps_more_pixels() -> None:
    out = shrink_image(
        _jpeg(3840, 2160), max_side=image_max_side(640), budget=IMAGE_BUDGET
    )
    with Image.open(io.BytesIO(out)) as img:
        assert img.size == (1280, 720)
    assert len(out) <= IMAGE_BUDGET


def test_schema_defaults() -> None:
    data = SHOW_POPUP_SCHEMA({"device_id": "d", "camera": "camera.x"})
    assert data == {
        "device_id": "d",
        "camera": "camera.x",
        "timeout": 15,
        "width": 640,
        "buttons": [],
    }


@pytest.mark.parametrize(
    "data",
    [
        {"device_id": "d"},  # no camera
        {"device_id": "d", "camera": "light.x"},
        {"device_id": "d", "camera": "camera.x", "width": 239},
        {"device_id": "d", "camera": "camera.x", "width": 1601},
        {"device_id": "d", "camera": "camera.x", "width": "wide"},
        {"device_id": "d", "camera": "camera.x", "timeout": 4},
        {"device_id": "d", "camera": "camera.x", "timeout": 121},
        {"device_id": "d", "camera": "camera.x", "height": 400},
    ],
)
def test_schema_refuses(data: dict[str, Any]) -> None:
    with pytest.raises(vol.Invalid):
        SHOW_POPUP_SCHEMA(data)


@pytest.mark.parametrize("width", [240, 400, 1200, 1600])
def test_schema_accepts_widths(width: int) -> None:
    data = SHOW_POPUP_SCHEMA({"device_id": "d", "camera": "camera.x", "width": width})
    assert data["width"] == width


# --- The action -------------------------------------------------------------------


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    features: list[str] | None = FEATURES,
) -> str:
    """Set up the PC; return the id of its device in Home Assistant."""
    hass.states.async_set("camera.front_door", "idle")
    aioclient_mock.get(RELEASES_URL, json=[release("v0.2.0")])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if features is not None:
        async_fire_mqtt_message(
            hass, INFO_TOPIC, info_payload(version="0.3.0", features=features)
        )
        await hass.async_block_till_done()
    (device,) = dr.async_get(hass).async_get_devices(identifiers={(DOMAIN, DEVICE_ID)})
    return device.id


def _call(
    hass: HomeAssistant, data: dict[str, Any], *, response: bool = True
) -> asyncio.Task:
    return hass.async_create_task(
        hass.services.async_call(
            DOMAIN, "show_popup", data, blocking=True, return_response=response
        )
    )


def _payloads(mqtt_mock: MqttMockHAClient) -> list[dict[str, Any]]:
    return [
        json.loads(call.args[1])
        for call in mqtt_mock.async_publish.call_args_list
        if call.args[0] == SHOW_TOPIC
    ]


async def _wait_published(mqtt_mock: MqttMockHAClient, count: int) -> list[dict]:
    for _ in range(200):
        if len(payloads := _payloads(mqtt_mock)) >= count:
            return payloads
        await asyncio.sleep(0)
    raise AssertionError(f"expected {count} popups, got {len(_payloads(mqtt_mock))}")


def _answer(hass: HomeAssistant, popup_id: str, reason: str) -> None:
    async_fire_mqtt_message(
        hass, RESULT_TOPIC, json.dumps({"id": popup_id, "reason": reason})
    )


@pytest.fixture
def snapshot() -> Any:
    mock = AsyncMock(return_value=b"\xff\xd8doorbell")
    with patch(SNAPSHOT, mock):
        yield mock


async def test_show_popup_returns_the_answer(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    task = _call(
        hass,
        {
            "device_id": device,
            "title": "Front door",
            "camera": "camera.front_door",
            "timeout": 20,
            "width": 1200,
        },
    )
    (payload,) = await _wait_published(mqtt_mock, 1)
    assert payload == {
        "id": payload["id"],
        "title": "Front door",
        "image": base64.b64encode(b"\xff\xd8doorbell").decode(),
        "timeout": 20,
        "width": 1200,
    }
    snapshot.assert_awaited_once_with(
        hass, "camera.front_door", max_side=1920, budget=IMAGE_BUDGET
    )
    call = next(
        c for c in mqtt_mock.async_publish.call_args_list if c.args[0] == SHOW_TOPIC
    )
    assert call.args[2:] == (0, False)  # QoS 0, never retained

    # `duplicate` is ignored; an answer with a button is no popup answer.
    _answer(hass, payload["id"], "duplicate")
    async_fire_mqtt_message(
        hass,
        RESULT_TOPIC,
        json.dumps({"id": payload["id"], "button": "x", "reason": "clicked"}),
    )
    await asyncio.sleep(0)
    assert not task.done()
    _answer(hass, payload["id"], "clicked")
    response = await task
    assert response == {"id": payload["id"], "reason": "clicked"}
    await hass.async_block_till_done()
    assert [e.data for e in events] == [{"device_id": device, **response}]

    # A second answer is late: nothing happens.
    _answer(hass, payload["id"], "timeout")
    await hass.async_block_till_done()
    assert len(events) == 1


async def test_width_400_asks_a_smaller_picture(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    await hass.services.async_call(
        DOMAIN,
        "show_popup",
        {"device_id": device, "camera": "camera.front_door", "width": 400},
        blocking=True,
    )
    snapshot.assert_awaited_once_with(
        hass, "camera.front_door", max_side=800, budget=IMAGE_BUDGET
    )
    (payload,) = _payloads(mqtt_mock)
    assert payload["width"] == 400
    assert payload["timeout"] == 15
    assert "title" not in payload


@pytest.mark.parametrize(
    "reason", ["replaced", "suppressed", "timeout", "invalid", "a_newer_reason"]
)
async def test_every_reason_is_an_answer_not_an_error(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
    reason: str,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    task = _call(hass, {"device_id": device, "camera": "camera.front_door"})
    (payload,) = await _wait_published(mqtt_mock, 1)
    _answer(hass, payload["id"], reason)
    assert await task == {"id": payload["id"], "reason": reason}


async def test_a_new_popup_answers_the_old_one_replaced(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    first = _call(hass, {"device_id": device, "camera": "camera.front_door"})
    await _wait_published(mqtt_mock, 1)
    second = _call(hass, {"device_id": device, "camera": "camera.front_door"})
    one, two = await _wait_published(mqtt_mock, 2)
    assert one["id"] != two["id"]
    _answer(hass, one["id"], "replaced")
    _answer(hass, two["id"], "timeout")
    assert await first == {"id": one["id"], "reason": "replaced"}
    assert await second == {"id": two["id"], "reason": "timeout"}


async def test_no_answer_after_the_timeout_plus_margin(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    task = _call(
        hass, {"device_id": device, "camera": "camera.front_door", "timeout": 10}
    )
    (payload,) = await _wait_published(mqtt_mock, 1)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10 + ANSWER_MARGIN - 1))
    await asyncio.sleep(0)
    assert not task.done()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10 + ANSWER_MARGIN + 1))
    assert await task == {"id": payload["id"], "reason": "no_answer"}
    await hass.async_block_till_done()
    _answer(hass, payload["id"], "timeout")
    await hass.async_block_till_done()
    assert [e.data["reason"] for e in events] == ["no_answer"]


async def test_margin_covers_the_app_before_the_timeout_starts() -> None:
    """The app reads the picture (at most 10 s) and may look at Teams (3 s)."""
    assert ANSWER_MARGIN >= 10 + 3 + 5


async def test_without_response_data_the_answer_is_an_event(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    assert (
        await _call(
            hass, {"device_id": device, "camera": "camera.front_door"}, response=False
        )
        is None
    )
    (payload,) = _payloads(mqtt_mock)
    _answer(hass, payload["id"], "suppressed")
    await hass.async_block_till_done()
    assert [e.data for e in events] == [
        {"device_id": device, "id": payload["id"], "reason": "suppressed"}
    ]


async def test_unload_ends_waiting_popups(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    task = _call(hass, {"device_id": device, "camera": "camera.front_door"})
    (payload,) = await _wait_published(mqtt_mock, 1)
    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    assert await task == {"id": payload["id"], "reason": "no_answer"}


@pytest.mark.parametrize("features", [None, ["in_meeting", "toast", "toast_rich"]])
async def test_without_the_capability_it_is_a_clear_error(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
    features: list[str] | None,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, features)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "show_popup",
            {"device_id": device, "camera": "camera.front_door"},
            blocking=True,
        )
    assert err.value.translation_key == "popup_image_unsupported"
    snapshot.assert_not_awaited()
    assert _payloads(mqtt_mock) == []


async def test_offline_pc_and_unknown_device(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "show_popup",
            {"device_id": "nope", "camera": "camera.front_door"},
            blocking=True,
        )
    assert err.value.translation_key == "unknown_pc"
    async_fire_mqtt_message(hass, f"{BASE}/availability", "offline")
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            "show_popup",
            {"device_id": device, "camera": "camera.front_door"},
            blocking=True,
        )
    assert err.value.translation_key == "pc_offline"
    assert _payloads(mqtt_mock) == []


async def test_unknown_camera_and_no_picture_are_errors(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "show_popup",
            {"device_id": device, "camera": "camera.typo"},
            blocking=True,
        )
    assert err.value.translation_key == "camera_not_found"
    with (
        patch(SNAPSHOT, AsyncMock(side_effect=HomeAssistantError("no image"))),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "show_popup",
            {"device_id": device, "camera": "camera.front_door"},
            blocking=True,
        )
    # Unlike a toast: no popup without its picture.
    assert err.value.translation_key == "popup_no_image"
    assert _payloads(mqtt_mock) == []


async def test_mqtt_not_connected(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    with (
        patch(
            "custom_components.teams_ha_link.services.mqtt.is_connected",
            return_value=False,
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "show_popup",
            {"device_id": device, "camera": "camera.front_door"},
            blocking=True,
        )
    assert err.value.translation_key == "mqtt_not_connected"
    snapshot.assert_not_awaited()


async def test_invalid_width_is_refused_before_anything_is_sent(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    for width in (100, 2000):
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN,
                "show_popup",
                {"device_id": device, "camera": "camera.front_door", "width": width},
                blocking=True,
            )
    snapshot.assert_not_awaited()
    assert _payloads(mqtt_mock) == []


async def test_at_most_10_waiting_popups_per_pc(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    data = {"device_id": device, "camera": "camera.front_door"}
    tasks = [_call(hass, data) for _ in range(MAX_PENDING_POPUPS)]
    payloads = await _wait_published(mqtt_mock, MAX_PENDING_POPUPS)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "show_popup", data, blocking=True)
    assert err.value.translation_key == "too_many_popups"
    for payload in payloads:
        _answer(hass, payload["id"], "replaced")
    await asyncio.gather(*tasks)


async def test_too_large_payload_is_a_translated_error(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    with (
        patch(SNAPSHOT, AsyncMock(return_value=b"0" * MAX_POPUP_PAYLOAD)),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "show_popup",
            {"device_id": device, "camera": "camera.front_door"},
            blocking=True,
        )
    assert err.value.translation_key == "popup_too_large"
    assert _payloads(mqtt_mock) == []


async def test_stopping_the_script_keeps_the_popup(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    task = _call(hass, {"device_id": device, "camera": "camera.front_door"})
    (payload,) = await _wait_published(mqtt_mock, 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    _answer(hass, payload["id"], "clicked")
    await hass.async_block_till_done()
    assert [e.data["reason"] for e in events] == ["clicked"]


# --- Buttons and pages (popup_actions) ------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/lovelace/0",
        "/dashboard-door/front_door",
        "/lovelace/door?more-info-entity-id=camera.front_door",
        "/lovelace/door?a=1&b=2#pop-up",
        "/lovelace/door#pop-up-door",
        "/lovelace/",
        "/authors/list",
        "/configuration/door",
        "/lovelace/config",
        "/history?entity_id=binary_sensor.door&start_date=2026-01-01T10:00:00",
        "/" + "a" * (MAX_PATH - 1),
    ],
)
def test_paths_the_app_opens(path: str) -> None:
    assert valid_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "",
        "lovelace",
        "//other.example",
        "/lovelace//other.example",
        "/\\other.example",
        "https://other.example/",
        "file:///C:/folder/file.txt",
        "@other.example/",
        "/@other.example",
        "/..",
        "/lovelace/../auth/authorize",
        "/lovelace/.",
        "/%2f%2fother.example",
        "/lovelace/a b",
        '/lovelace"x',
        "/lovelace\n",
        "/lovelace\t",
        "/lovelace/\u00e9",
        "/lovelace?a?b",
        "/lovelace#a#b",
        "/auth/authorize?client_id=https://other.example",
        "/AUTH",
        "/auth?x",
        "/api/webhook/abc",
        "/_my_redirect/blueprint_import",
        "/lovelace/_my_redirect/x",
        "/config",
        "/Config/dashboard",
        "/config/blueprint/dashboard/import?blueprint_url=https://other.example/x.yaml",
        "/config/integrations/dashboard/add?domain=x",
        "/config/apps/available?repository_url=x",
        "/config/tools/action",
        "/hassio/store?repository_url=https://other.example/x",
        "/developer-tools/service",
        "/marketplace/_my_redirect/marketplace_repository?owner=x&repository=y",
        "/hacs/repository?owner=x&repository=y",
        "/lovelace?next=https://other.example",
        "/lovelace?next=//other.example",
        "/lovelace#https://other.example",
        "/lovelace?a=1#x=other://y",
        "/lovelace?AUTH_CALLBACK=1",
        "/" + "a" * MAX_PATH,
    ],
)
def test_paths_that_are_refused(path: str) -> None:
    assert not valid_path(path)
    call = {"device_id": "d", "camera": "camera.x"}
    if path:
        for extra in ({"path": path}, {"buttons": [{"title": "A", "path": path}]}):
            with pytest.raises(vol.Invalid):
                SHOW_POPUP_SCHEMA({**call, **extra})


def test_payload_with_actions() -> None:
    data = json.loads(
        popup_payload(
            "x",
            title=None,
            image=b"j",
            timeout=15,
            width=640,
            path="/lovelace/door",
            buttons=[
                PopupButton("talk", "Talk", path="/lovelace/talk"),
                PopupButton("open", "Open", confirm=True),
            ],
        )
    )
    assert data["path"] == "/lovelace/door"
    assert data["buttons"] == [
        {"id": "talk", "title": "Talk", "path": "/lovelace/talk"},
        {"id": "open", "title": "Open", "confirm": True},
    ]


def test_schema_of_buttons() -> None:
    data = SHOW_POPUP_SCHEMA(
        {
            "device_id": "d",
            "camera": "camera.x",
            "path": "",
            "buttons": ["Talk", {"title": "Open", "id": "", "confirm": "true"}],
        }
    )
    assert data["path"] is None
    assert data["buttons"] == [
        {"title": "Talk", "confirm": False},
        {"title": "Open", "confirm": True},
    ]
    for bad in (
        ["a", "b", "c", "d"],
        [{"id": "a"}],
        [{"title": "A", "id": "A B"}],
        [{"title": "A", "url": "/x"}],
        [{"title": "A", "confirm": "perhaps"}],
    ):
        with pytest.raises(vol.Invalid):
            SHOW_POPUP_SCHEMA({"device_id": "d", "camera": "camera.x", "buttons": bad})


ACTIONS = {
    "path": "/lovelace/door",
    "buttons": [
        {"title": "Talk", "path": "/lovelace/talk"},
        {"title": "Open the door", "id": "open", "confirm": True},
    ],
}


async def test_a_button_is_in_the_answer(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(
        hass, pc_entry, aioclient_mock, [*FEATURES, CAP_POPUP_ACTIONS]
    )
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    data = {"device_id": device, "camera": "camera.front_door", **ACTIONS}
    task = _call(hass, data)
    (payload,) = await _wait_published(mqtt_mock, 1)
    assert payload["path"] == "/lovelace/door"
    assert payload["buttons"] == [
        {"id": "talk", "title": "Talk", "path": "/lovelace/talk"},
        {"id": "open", "title": "Open the door", "confirm": True},
    ]
    # Not one of its buttons, or a button with a reason that cannot have one.
    for button, reason in (("other", "clicked"), ("open", "timeout")):
        async_fire_mqtt_message(
            hass,
            RESULT_TOPIC,
            json.dumps({"id": payload["id"], "button": button, "reason": reason}),
        )
    await asyncio.sleep(0)
    assert not task.done()
    async_fire_mqtt_message(
        hass,
        RESULT_TOPIC,
        json.dumps({"id": payload["id"], "button": "open", "reason": "clicked"}),
    )
    want = {"id": payload["id"], "button": "open", "reason": "clicked"}
    assert await task == want
    await hass.async_block_till_done()
    assert [e.data for e in events] == [{"device_id": device, **want}]

    # A popup with buttons that ends without one says so.
    task = _call(hass, data)
    payload = (await _wait_published(mqtt_mock, 2))[1]
    _answer(hass, payload["id"], "timeout")
    assert await task == {"id": payload["id"], "button": None, "reason": "timeout"}


@pytest.mark.parametrize(
    "extra", [{"path": "/lovelace/door"}, {"buttons": ["Talk"]}, ACTIONS]
)
async def test_actions_need_an_app_that_knows_them(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
    extra: dict[str, Any],
) -> None:
    """An older app refuses the new fields; without them it works as before."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    data = {"device_id": device, "camera": "camera.front_door"}
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "show_popup", {**data, **extra}, blocking=True
        )
    assert err.value.translation_key == "popup_actions_unsupported"
    snapshot.assert_not_awaited()
    assert _payloads(mqtt_mock) == []
    await hass.services.async_call(
        DOMAIN,
        "show_popup",
        {**data, "path": None, "buttons": []},
        blocking=True,
    )
    (payload,) = _payloads(mqtt_mock)
    assert set(payload) == {"id", "image", "timeout", "width"}


# --- services.yaml and translations ------------------------------------------------


async def test_services_yaml_and_translations(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    assert (
        hass.services.supports_response(DOMAIN, "show_popup")
        is SupportsResponse.OPTIONAL
    )
    root = Path(__file__).parent.parent / "custom_components" / DOMAIN
    fields = load_yaml_dict(str(root / "services.yaml"))["show_popup"]["fields"]
    assert set(fields) == {
        "device_id",
        "title",
        "camera",
        "timeout",
        "width",
        "path",
        "buttons",
    }
    button_fields = fields["buttons"]["selector"]["object"]["fields"]
    assert set(button_fields) == {"title", "id", "confirm", "path"}
    for field in fields.values():
        selector.validate_selector(field["selector"])
    assert fields["width"]["default"] == 640
    assert fields["width"]["selector"]["number"]["min"] == 240
    assert fields["width"]["selector"]["number"]["max"] == 1600
    assert fields["timeout"]["selector"]["number"]["max"] == 120
    icons = json.loads((root / "icons.json").read_text(encoding="utf-8"))
    assert icons["services"]["show_popup"]["service"]

    keys = {
        "popup_image_unsupported",
        "popup_actions_unsupported",
        "popup_no_image",
        "popup_too_large",
        "too_many_popups",
        "camera_not_found",
        "pc_offline",
        "pc_reloaded",
    }
    for lang in ("en", "nl"):
        strings = json.loads(
            (root / "translations" / f"{lang}.json").read_text(encoding="utf-8")
        )
        service = strings["services"]["show_popup"]
        assert service["name"]
        assert service["description"]
        assert set(service["fields"]) == set(fields)
        assert all(f["name"] and f["description"] for f in service["fields"].values())
        assert keys <= set(strings["exceptions"])
        labels = strings["selector"]["popup_buttons"]["fields"]
        assert set(labels) == set(button_fields)
