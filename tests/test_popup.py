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
    CAP_POPUP_KEEP_OPEN,
    CAP_POPUP_REFRESH,
    EVENT_POPUP_RESULT,
    IMAGE_BUDGET,
    MAX_CLICK_DELAY,
    MAX_PATH,
    MAX_PENDING_POPUPS,
    MAX_POPUP_PAYLOAD,
    MAX_UPDATE_PAYLOAD,
    REFRESH_BUDGET,
    REFRESH_MAX_FAILURES,
    REFRESH_MAX_SIDE,
    PopupButton,
    PopupTooLargeError,
    click_problem,
    feedback_payload,
    image_max_side,
    popup_payload,
    refresh_max_side,
    update_payload,
    valid_path,
)
from custom_components.teams_ha_link.services import (
    SHOW_POPUP_SCHEMA,
    UPDATE_POPUP_SCHEMA,
)
from custom_components.teams_ha_link.toast import shrink_image
from homeassistant.components import mqtt
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, selector
from homeassistant.util.dt import utcnow
from homeassistant.util.yaml import load_yaml_dict

from .conftest import DEVICE_ID, INFO_TOPIC, RELEASES_URL, info_payload, release

BASE = f"teamshalink/{DEVICE_ID}"
SHOW_TOPIC = f"{BASE}/popup/show"
UPDATE_TOPIC = f"{BASE}/popup/update"
RESULT_TOPIC = f"{BASE}/popup/result"
FEEDBACK_TOPIC = f"{BASE}/popup/feedback"
FEATURES = ["in_meeting", "toast", "toast_rich", "popup_image"]
REFRESH_FEATURES = [*FEATURES, CAP_POPUP_REFRESH]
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
        "refresh": False,
        "keep_open_time": 20,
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
        {"title": "Talk", "confirm": False, "keep_open": False},
        {"title": "Open", "confirm": True, "keep_open": False},
    ]
    for bad in (
        ["a", "b", "c", "d"],
        [{"id": "a"}],
        [{"title": "A", "id": "A B"}],
        [{"title": "A", "url": "/x"}],
        [{"title": "A", "confirm": "perhaps"}],
        [{"title": "A", "keep_open": "perhaps"}],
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


# --- A picture that refreshes (popup_refresh) -----------------------------------------


POPUP = "custom_components.teams_ha_link.popup"
LIVE = {"camera": "camera.front_door", "refresh": True}


@pytest.fixture
def fast() -> Any:
    with (
        patch(f"{POPUP}.REFRESH_INTERVAL", 0),
        patch(f"{POPUP}.REFRESH_REST", 0.001),
    ):
        yield


@pytest.fixture
def pictures() -> Any:
    """A camera that gives another picture every time."""
    count = 0

    async def picture(*_args: Any, **_kwargs: Any) -> bytes:
        nonlocal count
        count += 1
        return b"picture %d" % count

    mock = AsyncMock(side_effect=picture)
    with patch(SNAPSHOT, mock):
        yield mock


def _updates(mqtt_mock: MqttMockHAClient) -> list[Any]:
    return [
        call
        for call in mqtt_mock.async_publish.call_args_list
        if call.args[0] == UPDATE_TOPIC
    ]


async def _until(check: Any) -> None:
    async with asyncio.timeout(5):
        while not check():
            await asyncio.sleep(0.001)


def _refreshing() -> int:
    return sum(
        task.get_name() == f"{DOMAIN} popup refresh" for task in asyncio.all_tasks()
    )


async def _assert_stopped(mqtt_mock: MqttMockHAClient, pictures: AsyncMock) -> None:
    """No task is left, and nothing asks the camera or sends anything any more."""
    await _until(lambda: _refreshing() == 0)
    before = (len(_updates(mqtt_mock)), pictures.await_count)
    await asyncio.sleep(0.03)
    assert (len(_updates(mqtt_mock)), pictures.await_count) == before


async def test_refresh_sends_newer_pictures_until_the_answer(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, REFRESH_FEATURES)
    task = _call(hass, {"device_id": device, **LIVE, "width": 1200})
    (payload,) = await _wait_published(mqtt_mock, 1)
    # The request itself is the one an app without this feature knows too.
    assert set(payload) == {"id", "image", "timeout", "width"}
    await _until(lambda: len(_updates(mqtt_mock)) >= 3)
    for number, call in enumerate(_updates(mqtt_mock)[:3], start=2):
        assert json.loads(call.args[1]) == {
            "id": payload["id"],
            "image": base64.b64encode(b"picture %d" % number).decode(),
        }
        assert call.args[2:] == (0, False)  # QoS 0, never retained
    assert pictures.await_args_list[1].kwargs == {
        "max_side": REFRESH_MAX_SIDE,
        "budget": REFRESH_BUDGET,
    }
    _answer(hass, payload["id"], "clicked")
    assert (await task)["reason"] == "clicked"
    await _assert_stopped(mqtt_mock, pictures)


@pytest.mark.parametrize("end", ["answer", "deadline", "offline", "unload"])
async def test_refresh_stops_without_a_waiting_script(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
    end: str,
) -> None:
    """Also when nobody asked for the answer, no task stays behind."""
    device = await _setup(hass, pc_entry, aioclient_mock, REFRESH_FEATURES)
    await _call(hass, {"device_id": device, **LIVE, "timeout": 10}, response=False)
    (payload,) = _payloads(mqtt_mock)
    await _until(lambda: _updates(mqtt_mock))
    assert _refreshing() == 1
    if end == "answer":
        _answer(hass, payload["id"], "timeout")
    elif end == "deadline":
        async_fire_time_changed(
            hass, utcnow() + timedelta(seconds=10 + ANSWER_MARGIN + 1)
        )
    elif end == "offline":
        async_fire_mqtt_message(hass, f"{BASE}/availability", "offline")
    else:
        assert await hass.config_entries.async_unload(pc_entry.entry_id)
    await _assert_stopped(mqtt_mock, pictures)


async def test_a_newer_popup_stops_the_refresh_of_the_old_one(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
) -> None:
    """At once: the app's "replaced" may take a while, or never come."""
    device = await _setup(hass, pc_entry, aioclient_mock, REFRESH_FEATURES)
    await _call(hass, {"device_id": device, **LIVE}, response=False)
    await _until(lambda: _updates(mqtt_mock))
    await _call(hass, {"device_id": device, **LIVE}, response=False)
    _, second = _payloads(mqtt_mock)
    shown = next(
        i
        for i, call in enumerate(mqtt_mock.async_publish.call_args_list)
        if call.args[0] == SHOW_TOPIC and json.loads(call.args[1]) == second
    )

    def later() -> list[str]:
        return [
            json.loads(call.args[1])["id"]
            for call in mqtt_mock.async_publish.call_args_list[shown + 1 :]
            if call.args[0] == UPDATE_TOPIC
        ]

    await _until(lambda: len(later()) >= 3)
    assert set(later()) == {second["id"]}
    assert _refreshing() == 1
    # A popup without `refresh` stops it as well.
    await _call(
        hass, {"device_id": device, "camera": "camera.front_door"}, response=False
    )
    await _assert_stopped(mqtt_mock, pictures)


async def test_refresh_never_piles_up_and_skips_the_same_picture(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    fast: None,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, REFRESH_FEATURES)
    gate = asyncio.Event()
    calls = 0

    async def picture(*_args: Any, **_kwargs: Any) -> bytes:
        nonlocal calls
        calls += 1
        if calls == 2:
            await gate.wait()
        return b"new" if calls >= 6 else b"same"

    with patch(SNAPSHOT, side_effect=picture):
        await _call(hass, {"device_id": device, **LIVE}, response=False)
        await _until(lambda: calls == 2)
        await asyncio.sleep(0.03)
        # A slow camera: no second request next to it.
        assert calls == 2
        assert _updates(mqtt_mock) == []
        gate.set()
        await _until(lambda: calls >= 10)
        (update,) = _updates(mqtt_mock)
        assert json.loads(update.args[1])["image"] == base64.b64encode(b"new").decode()
        assert await hass.config_entries.async_unload(pc_entry.entry_id)


async def test_refresh_survives_some_failures_but_not_a_dead_camera(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    fast: None,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, REFRESH_FEATURES)
    failure = HomeAssistantError("no image")
    some = [failure] * (REFRESH_MAX_FAILURES - 1)
    mock = AsyncMock(
        side_effect=[b"1", *some, b"2", *some, b"3", *some, failure, b"never"]
    )
    with patch(SNAPSHOT, mock):
        task = _call(hass, {"device_id": device, **LIVE})
        (payload,) = await _wait_published(mqtt_mock, 1)
        await _until(lambda: len(_updates(mqtt_mock)) == 2)
        await _assert_stopped(mqtt_mock, mock)
    assert len(_updates(mqtt_mock)) == 2
    # The popup itself goes on and still has its answer.
    _answer(hass, payload["id"], "clicked")
    assert (await task)["reason"] == "clicked"


async def test_a_popup_that_cannot_be_sent_leaves_the_open_one_refreshing(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, REFRESH_FEATURES)
    await _call(hass, {"device_id": device, **LIVE}, response=False)
    (first,) = _payloads(mqtt_mock)
    publish = mqtt.async_publish

    async def only_updates(hass: HomeAssistant, topic: str, *args: Any) -> None:
        if topic == SHOW_TOPIC:
            raise HomeAssistantError("down")
        await publish(hass, topic, *args)

    with patch(f"{POPUP}.mqtt.async_publish", side_effect=only_updates):
        with pytest.raises(HomeAssistantError):
            await _call(hass, {"device_id": device, **LIVE}, response=False)
        assert _refreshing() == 1
        before = len(_updates(mqtt_mock))
        await _until(lambda: len(_updates(mqtt_mock)) > before + 1)
    assert json.loads(_updates(mqtt_mock)[-1].args[1])["id"] == first["id"]
    _answer(hass, first["id"], "timeout")
    await _assert_stopped(mqtt_mock, pictures)


async def test_a_newer_popup_during_a_slow_publish_keeps_one_refresh(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
) -> None:
    """The older publish finishes last: only the newest popup refreshes."""
    device = await _setup(hass, pc_entry, aioclient_mock, REFRESH_FEATURES)
    publish = mqtt.async_publish
    gate = asyncio.Event()
    shows: list[str] = []

    async def slow_first(
        hass: HomeAssistant, topic: str, payload: str, *args: Any
    ) -> None:
        if topic == SHOW_TOPIC:
            shows.append(json.loads(payload)["id"])
            if len(shows) == 1:
                await gate.wait()
        await publish(hass, topic, payload, *args)

    with patch(f"{POPUP}.mqtt.async_publish", side_effect=slow_first):
        first = _call(hass, {"device_id": device, **LIVE}, response=False)
        await _until(lambda: len(shows) == 1)
        await _call(hass, {"device_id": device, **LIVE}, response=False)
        gate.set()
        await first
        await _until(lambda: len(_updates(mqtt_mock)) >= 3)
        assert _refreshing() == 1
    assert {json.loads(c.args[1])["id"] for c in _updates(mqtt_mock)} == {shows[1]}
    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    await _assert_stopped(mqtt_mock, pictures)


async def test_refresh_does_not_start_when_the_popup_cannot_be_sent(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, REFRESH_FEATURES)
    with (
        patch(f"{POPUP}.mqtt.async_publish", side_effect=HomeAssistantError("down")),
        pytest.raises(HomeAssistantError),
    ):
        await _call(hass, {"device_id": device, **LIVE}, response=False)
    assert _refreshing() == 0


async def test_refresh_is_off_by_default_and_needs_an_app_that_knows_it(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, {"device_id": device, **LIVE}, response=False)
    assert err.value.translation_key == "popup_refresh_unsupported"
    pictures.assert_not_awaited()
    await _call(
        hass, {"device_id": device, "camera": "camera.front_door"}, response=False
    )
    assert len(_payloads(mqtt_mock)) == 1
    await _assert_stopped(mqtt_mock, pictures)
    assert _updates(mqtt_mock) == []


def test_refresh_pictures_are_small() -> None:
    assert refresh_max_side(400) == 800
    assert refresh_max_side(640) == refresh_max_side(1600) == REFRESH_MAX_SIDE
    payload = update_payload("a" * 64, b"x" * REFRESH_BUDGET)
    assert len(payload) < MAX_UPDATE_PAYLOAD


# --- A button that leaves the popup open (popup_keep_open) ---------------------------


KEEP_FEATURES = [*REFRESH_FEATURES, CAP_POPUP_ACTIONS, CAP_POPUP_KEEP_OPEN]
DOOR = {
    **LIVE,
    "timeout": 60,
    "buttons": [
        {"title": "Open door", "id": "open", "confirm": True, "keep_open": True},
        {"title": "Light", "id": "light", "keep_open": True},
        {"title": "Talk", "id": "talk"},
    ],
}


def _result(hass: HomeAssistant, *, retain: bool = False, **data: Any) -> None:
    async_fire_mqtt_message(hass, RESULT_TOPIC, json.dumps(data), retain=retain)


def _click(hass: HomeAssistant, popup_id: str, button: str, **extra: Any) -> None:
    """A click on a button that leaves the popup open."""
    _result(hass, id=popup_id, button=button, open=True, reason="clicked", **extra)


def _feedback(mqtt_mock: MqttMockHAClient) -> list[Any]:
    return [
        call.args[1:]
        for call in mqtt_mock.async_publish.call_args_list
        if call.args[0] == FEEDBACK_TOPIC
    ]


async def _update(hass: HomeAssistant, device: str, popup_id: str, **data: Any) -> None:
    await hass.services.async_call(
        DOMAIN,
        "update_popup",
        {"device_id": device, "popup_id": popup_id, "success": True, **data},
        blocking=True,
    )


async def _open_door(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient, device: str, count: int = 1
) -> str:
    """Show the popup and click the door; return the id of the popup."""
    task = _call(hass, {"device_id": device, **DOOR})
    popup_id = (await _wait_published(mqtt_mock, count))[-1]["id"]
    # The pictures were already coming before the click.
    await _until(lambda: _refreshing() == 1)
    _click(hass, popup_id, "open")
    assert await task == {"id": popup_id, "button": "open", "reason": "clicked"}
    return popup_id


def test_feedback_payload_and_schema() -> None:
    assert json.loads(feedback_payload("a", "open", True, None)) == {
        "id": "a",
        "button": "open",
        "ok": True,
    }
    assert "text" not in json.loads(feedback_payload("a", "open", False, " \n "))
    data = json.loads(feedback_payload("a", "open", False, "x\ny\ud800" + "é" * 99))
    assert data["ok"] is False
    assert data["text"].startswith("x y?é")
    assert len(data["text"]) == 40
    # At most 1 KiB in the app, also with the longest id and four bytes a character.
    longest = feedback_payload("a" * 64, "b" * 32, False, "\U0001f6aa" * 40)
    assert len(longest.encode()) <= 1024

    base = {"device_id": "d", "popup_id": "a"}
    assert UPDATE_POPUP_SCHEMA({**base, "success": "false"})["success"] is False
    for bad in (
        base,
        {**base, "success": "maybe"},
        {**base, "success": True, "button": "Open Door"},
        {**base, "success": True, "path": "/lovelace"},
    ):
        with pytest.raises(vol.Invalid):
            UPDATE_POPUP_SCHEMA(bad)
    show = {"device_id": "d", "camera": "camera.x"}
    for time in (9, 61, "long"):
        with pytest.raises(vol.Invalid):
            SHOW_POPUP_SCHEMA({**show, "keep_open_time": time})


async def test_a_kept_open_popup_answers_and_goes_on(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, KEEP_FEATURES)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    popup_id = await _open_door(hass, mqtt_mock, device)
    (payload,) = _payloads(mqtt_mock)
    assert payload["keep_open_time"] == 20
    assert payload["buttons"] == [
        {"id": "open", "title": "Open door", "confirm": True, "keep_open": True},
        {"id": "light", "title": "Light", "keep_open": True},
        {"id": "talk", "title": "Talk"},
    ]
    # The answer is there, and the pictures go on.
    count = len(_updates(mqtt_mock))
    await _until(lambda: len(_updates(mqtt_mock)) >= count + 3)

    # The same click once more runs nothing again.
    _click(hass, popup_id, "open")
    _result(hass, id=popup_id, button="open", reason="clicked")
    await hass.async_block_till_done()
    answer = {"device_id": device, "id": popup_id, "reason": "clicked"}
    assert [e.data for e in events] == [{**answer, "button": "open"}]
    assert _refreshing() == 1

    await _update(hass, device, popup_id, message="Opened")
    ((text, qos, retain),) = _feedback(mqtt_mock)
    assert json.loads(text) == {
        "id": popup_id,
        "button": "open",
        "ok": True,
        "text": "Opened",
    }
    assert (qos, retain) == (1, False)

    # Another button is one more event; its own feedback names it.
    _click(hass, popup_id, "light")
    await hass.async_block_till_done()
    assert events[1].data == {**answer, "button": "light"}
    await _update(hass, device, popup_id, success=False, button="light")
    assert json.loads(_feedback(mqtt_mock)[1][0]) == {
        "id": popup_id,
        "button": "light",
        "ok": False,
    }
    # A button that was not clicked has nothing to tell.
    await _update(hass, device, popup_id, button="talk")
    assert len(_feedback(mqtt_mock)) == 2

    # The last message ends the pictures, without another event.
    _result(hass, id=popup_id, reason="timeout")
    await _assert_stopped(mqtt_mock, pictures)
    await _update(hass, device, popup_id)
    assert (len(events), len(_feedback(mqtt_mock))) == (2, 2)


async def test_another_button_closes_a_kept_open_popup(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, KEEP_FEATURES)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    popup_id = await _open_door(hass, mqtt_mock, device)
    _result(hass, id=popup_id, button="talk", reason="clicked")
    await _assert_stopped(mqtt_mock, pictures)
    assert [e.data["button"] for e in events] == ["open", "talk"]


async def test_feedback_only_for_the_right_popup(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, KEEP_FEATURES)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    task = _call(hass, {"device_id": device, **DOOR})
    (payload,) = await _wait_published(mqtt_mock, 1)
    popup_id = payload["id"]
    await _update(hass, device, popup_id)  # nobody clicked
    # Retained, or from a button that does not stay open: no click.
    _click(hass, popup_id, "open", retain=True)
    _click(hass, popup_id, "talk")
    _result(hass, id=popup_id, open=True, reason="clicked")
    for _ in range(20):
        await asyncio.sleep(0)
    assert events == []
    assert not task.done()
    _click(hass, popup_id, "open")
    await task
    await _update(hass, device, "f" * 32)
    assert _feedback(mqtt_mock) == []
    with pytest.raises(ServiceValidationError) as err:
        await _update(hass, "nope", popup_id)
    assert err.value.translation_key == "unknown_pc"
    with (
        patch(f"{POPUP}.mqtt.is_connected", return_value=False),
        pytest.raises(HomeAssistantError) as failed,
    ):
        await _update(hass, device, popup_id)
    assert failed.value.translation_key == "mqtt_not_connected"
    async_fire_mqtt_message(hass, f"{BASE}/availability", "offline")
    await _update(hass, device, popup_id)
    assert _feedback(mqtt_mock) == []


@pytest.mark.parametrize("end", ["unload", "deadline", "offline", "newer"])
async def test_a_kept_open_popup_leaves_nothing_behind(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
    end: str,
) -> None:
    """However it ends: no task, no timer and no event that nobody asked for."""
    device = await _setup(hass, pc_entry, aioclient_mock, KEEP_FEATURES)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    popup_id = await _open_door(hass, mqtt_mock, device)
    assert _refreshing() == 1
    popups = pc_entry.runtime_data.popups
    if end == "unload":
        assert await hass.config_entries.async_unload(pc_entry.entry_id)
        assert popups.pending_count == 0
    elif end == "deadline":
        # Its own time counts from the click, not the timeout of 60 s.
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=20 + 19))
        assert popups.pending_count == 1
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=20 + 21))
        assert popups.pending_count == 0
    elif end == "offline":
        async_fire_mqtt_message(hass, f"{BASE}/availability", "offline")
    else:
        task = _call(hass, {"device_id": device, "camera": "camera.front_door"})
        second = (await _wait_published(mqtt_mock, 2))[1]["id"]
        await _until(lambda: _refreshing() == 0)
        _answer(hass, popup_id, "replaced")
        await _update(hass, device, popup_id)
        assert _feedback(mqtt_mock) == []
        _answer(hass, second, "timeout")
        await task
        assert events.pop().data["id"] == second
    await _assert_stopped(mqtt_mock, pictures)
    assert [e.data["button"] for e in events] == ["open"]


async def test_an_older_app_closes_the_popup_as_before(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    pictures: AsyncMock,
    fast: None,
) -> None:
    """App 0.6.1 refuses the new fields: they are left out, and the click still works."""
    device = await _setup(
        hass, pc_entry, aioclient_mock, [*REFRESH_FEATURES, CAP_POPUP_ACTIONS]
    )
    task = _call(hass, {"device_id": device, **DOOR, "keep_open_time": 30})
    (payload,) = await _wait_published(mqtt_mock, 1)
    assert set(payload) == {"id", "image", "timeout", "width", "buttons"}
    assert payload["buttons"][0] == {
        "id": "open",
        "title": "Open door",
        "confirm": True,
    }
    popup_id = payload["id"]
    _result(hass, id=popup_id, button="open", reason="clicked")
    assert (await task)["button"] == "open"
    await _assert_stopped(mqtt_mock, pictures)
    await _update(hass, device, popup_id)
    assert _feedback(mqtt_mock) == []


async def test_without_keep_open_nothing_new_is_sent(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, KEEP_FEATURES)
    data = {"device_id": device, "camera": "camera.front_door", "buttons": ["Talk"]}
    _call(hass, data, response=False)
    (payload,) = await _wait_published(mqtt_mock, 1)
    assert set(payload) == {"id", "image", "timeout", "width", "buttons"}
    assert payload["buttons"] == [{"id": "talk", "title": "Talk"}]


# --- A click that arrives late ------------------------------------------------------


@pytest.mark.parametrize(
    ("elapsed", "waited", "counts"),
    [
        (3000, 3.2, True),
        (0, 0.0, True),
        # A long popup: what the user waited is no delay.
        (110_000, 110.4, True),
        # The PC slept during the popup: both clocks ran on.
        (95_000, 95.1, True),
        # A slow request and a slow click count together.
        (3000, 12.9, True),
        (3000, 13.1, False),
        # The click was sent after the PC woke up, or the network came back.
        (4000, 56.0, False),
        # Two clocks that differ a little, and one that cannot be true.
        (3900, 3.0, True),
        (4100, 3.0, False),
        (10**400, 3.0, False),
        (-1, 3.0, False),
        ("3000", 3.0, False),
        (3000.0, 3.0, False),
        (True, 3.0, False),
        (None, 3.0, False),
        ([], 3.0, False),
    ],
)
def test_click_problem(elapsed: Any, waited: float, counts: bool) -> None:
    payload = json.dumps({"id": "a", "reason": "clicked", "elapsed_ms": elapsed})
    assert (click_problem(payload.encode(), waited, MAX_CLICK_DELAY) is None) is counts


def test_an_older_app_says_no_time() -> None:
    assert click_problem(b'{"id": "a", "reason": "clicked"}', 130.0, 10.0) is None


@pytest.fixture
def clock(hass: HomeAssistant) -> Any:
    """Lets the time of the event loop run ahead, without its timers."""
    real = hass.loop.time
    ahead = 0.0

    def forward(seconds: float) -> None:
        nonlocal ahead
        ahead += seconds

    class Loop:
        def __getattr__(self, name: str) -> Any:
            return getattr(hass.loop, name)

        def time(self) -> float:
            return real() + ahead

    popup_hass = type(
        "Hass", (), {"__getattr__": lambda _self, name: getattr(hass, name)}
    )()
    popup_hass.loop = Loop()

    def attach(popups: Any) -> Any:
        popups._hass = popup_hass
        return forward

    return attach


@pytest.mark.parametrize("button", ["talk", None])
async def test_a_late_click_does_nothing(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
    clock: Any,
    caplog: pytest.LogCaptureFixture,
    button: str | None,
) -> None:
    """Every button, and the picture: no `clicked`, no button, but an answer and a log."""
    device = await _setup(hass, pc_entry, aioclient_mock, KEEP_FEATURES)
    forward = clock(pc_entry.runtime_data.popups)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    data = {"device_id": device, **DOOR, "refresh": False}
    click = {"reason": "clicked"} | ({"button": button} if button else {})
    task = _call(hass, data)
    popup_id = (await _wait_published(mqtt_mock, 1))[0]["id"]
    forward(40)
    for _ in range(2):  # QoS 1 may deliver it twice
        _result(hass, id=popup_id, elapsed_ms=8000, **click)
    want = {"id": popup_id, "button": None, "reason": "too_late"}
    assert await task == want
    await hass.async_block_till_done()
    assert [e.data for e in events] == [{"device_id": device, **want}]
    assert "does not count: it was 32" in caplog.text
    assert _feedback(mqtt_mock) == []

    # The same popup with a click that came at once counts, however long it was open.
    task = _call(hass, data)
    popup_id = (await _wait_published(mqtt_mock, 2))[1]["id"]
    forward(58)
    _result(hass, id=popup_id, elapsed_ms=57_500, **click)
    assert await task == {"id": popup_id, "button": button, "reason": "clicked"}


@pytest.mark.parametrize(
    ("keep_open_time", "delay", "counts"),
    [(20, 9, True), (20, 11, False), (60, 11, False), (10, 3, True), (10, 4, False)],
)
async def test_a_late_click_on_the_door_says_failed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
    clock: Any,
    keep_open_time: int,
    delay: int,
    counts: bool,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, KEEP_FEATURES)
    forward = clock(pc_entry.runtime_data.popups)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    data = {**DOOR, "refresh": False, "keep_open_time": keep_open_time}
    task = _call(hass, {"device_id": device, **data})
    (payload,) = await _wait_published(mqtt_mock, 1)
    popup_id = payload["id"]
    forward(5 + delay)
    for _ in range(2):
        _click(hass, popup_id, "open", elapsed_ms=5000)
    answer = await task
    await hass.async_block_till_done()
    assert len(events) == 1
    if counts:
        assert answer == {"id": popup_id, "button": "open", "reason": "clicked"}
        assert _feedback(mqtt_mock) == []
        return
    assert answer == {"id": popup_id, "button": None, "reason": "too_late"}
    ((text, qos, retain),) = _feedback(mqtt_mock)
    assert json.loads(text) == {"id": popup_id, "button": "open", "ok": False}
    assert (qos, retain) == (1, False)
    # An automation that reports success anyway cannot make the popup say so.
    await _update(hass, device, popup_id, message="Opened")
    await _update(hass, device, popup_id, button="open")
    assert len(_feedback(mqtt_mock)) == 1
    if keep_open_time == 10:
        # The popup closes without another click: that is no second answer.
        _result(hass, id=popup_id, reason="timeout")
        await hass.async_block_till_done()
        assert [e.data["reason"] for e in events] == ["too_late"]
        assert pc_entry.runtime_data.popups.pending_count == 0
        return
    # The other buttons still work.
    _click(hass, popup_id, "light", elapsed_ms=(5 + delay) * 1000)
    await hass.async_block_till_done()
    assert [e.data["reason"] for e in events] == ["too_late", "clicked"]
    _result(hass, id=popup_id, reason="timeout")
    await hass.async_block_till_done()
    assert len(events) == 2
    assert pc_entry.runtime_data.popups.pending_count == 0


async def test_a_retained_late_click_is_no_answer(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    snapshot: AsyncMock,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, KEEP_FEATURES)
    events = async_capture_events(hass, EVENT_POPUP_RESULT)
    task = _call(hass, {"device_id": device, **DOOR, "refresh": False})
    popup_id = (await _wait_published(mqtt_mock, 1))[0]["id"]
    _click(hass, popup_id, "open", retain=True, elapsed_ms=-5)
    for _ in range(20):
        await asyncio.sleep(0)
    assert events == []
    assert not task.done()
    # A time that makes no sense is refused; without one (an older app) it counts.
    _click(hass, popup_id, "open", elapsed_ms=-5)
    assert (await task)["reason"] == "too_late"
    _click(hass, popup_id, "light")
    await hass.async_block_till_done()
    assert [e.data["button"] for e in events] == [None, "light"]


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
        "refresh",
        "keep_open_time",
    }
    button_fields = fields["buttons"]["selector"]["object"]["fields"]
    assert set(button_fields) == {"title", "id", "confirm", "path", "keep_open"}
    update = load_yaml_dict(str(root / "services.yaml"))["update_popup"]["fields"]
    assert set(update) == {str(key) for key in UPDATE_POPUP_SCHEMA.schema}
    for field in (*fields.values(), *update.values()):
        selector.validate_selector(field["selector"])
    assert fields["width"]["default"] == 640
    assert fields["width"]["selector"]["number"]["min"] == 240
    assert fields["width"]["selector"]["number"]["max"] == 1600
    assert fields["timeout"]["selector"]["number"]["max"] == 120
    icons = json.loads((root / "icons.json").read_text(encoding="utf-8"))
    assert icons["services"]["show_popup"]["service"]
    assert icons["services"]["update_popup"]["service"]

    keys = {
        "popup_image_unsupported",
        "popup_actions_unsupported",
        "popup_refresh_unsupported",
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
        for name, wanted in (("show_popup", fields), ("update_popup", update)):
            service = strings["services"][name]
            assert service["name"]
            assert service["description"]
            assert set(service["fields"]) == set(wanted)
            assert all(
                f["name"] and f["description"] for f in service["fields"].values()
            )
        assert keys <= set(strings["exceptions"])
        labels = strings["selector"]["popup_buttons"]["fields"]
        assert set(labels) == set(button_fields)
