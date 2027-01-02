"""The action teams_ha_link.send_toast: a toast with a camera image and buttons (#12)."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from datetime import timedelta
import io
import json
import logging
from pathlib import Path
import random
import struct
import sys
import threading
import time
import types
from typing import Any
from unittest.mock import AsyncMock, patch
import zlib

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

from custom_components.teams_ha_link.const import (
    CONF_DEVICE_ID,
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_PC,
)
from custom_components.teams_ha_link.services import SEND_TOAST_SCHEMA, toast_buttons
from custom_components.teams_ha_link.toast import (
    ANSWER_MARGIN,
    ANSWER_MARGIN_IMAGE,
    EVENT_TOAST_RESULT,
    IMAGE_BUDGET,
    IMAGE_MAX_SIDE,
    MAX_PENDING_TOASTS,
    MAX_RICH_PAYLOAD,
    ToastButton,
    ToastTooLargeError,
    async_camera_snapshot,
    parse_result,
    rich_payload,
    shrink_image,
)
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er, selector
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow
from homeassistant.util.yaml import load_yaml_dict

from .conftest import DEVICE_ID, INFO_TOPIC, RELEASES_URL, info_payload, release

BASE = f"teamshalink/{DEVICE_ID}"
RICH_TOPIC = f"{BASE}/toast/rich"
RESULT_TOPIC = f"{BASE}/toast/result"
FEATURES = ["in_meeting", "toast", "toast_rich"]


# --- Pure helpers -------------------------------------------------------------------


def _jpeg(width: int, height: int, *, noise: bool = False, mode: str = "RGB") -> bytes:
    img = Image.new(
        mode, (width, height), "red" if mode != "RGBA" else (255, 0, 0, 128)
    )
    if noise:
        rng = random.Random(12)
        img = Image.frombytes(mode, (width, height), rng.randbytes(width * height * 3))
    out = io.BytesIO()
    img.save(out, format="PNG" if noise or mode == "RGBA" else "JPEG")
    return out.getvalue()


def test_payload_shape() -> None:
    buttons = [ToastButton("open", "Open door"), ToastButton("ignore", "Ignore")]
    data = json.loads(
        rich_payload(
            "abc",
            "Someone rang",
            title="Doorbell",
            buttons=buttons,
            timeout=30,
            image=b"\xff\xd8jpeg",
        )
    )
    assert data == {
        "id": "abc",
        "message": "Someone rang",
        "title": "Doorbell",
        "image": base64.b64encode(b"\xff\xd8jpeg").decode(),
        "buttons": [
            {"id": "open", "title": "Open door"},
            {"id": "ignore", "title": "Ignore"},
        ],
        "timeout": 30,
    }
    # Only what is there: no title, image or buttons keys when absent.
    plain = json.loads(
        rich_payload("x", "m", title=None, buttons=[], timeout=5, image=None)
    )
    assert plain == {"id": "x", "message": "m", "timeout": 5}


def test_payload_cuts_text_and_replaces_lone_surrogates() -> None:
    data = json.loads(
        rich_payload(
            "x", "a\ud800" * 900, title="t" * 500, buttons=[], timeout=30, image=None
        )
    )
    assert len(data["message"]) == 1000
    assert "\ud800" not in data["message"]
    assert len(data["title"]) == 120


def test_payload_size_cap() -> None:
    with pytest.raises(ToastTooLargeError):
        rich_payload(
            "x", "m", title=None, buttons=[], timeout=30, image=b"0" * MAX_RICH_PAYLOAD
        )


def test_shrink_image_scales_down_to_a_jpeg() -> None:
    out = shrink_image(_jpeg(3840, 2160))
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "JPEG"
        assert max(img.size) == IMAGE_MAX_SIDE
        assert img.size == (768, 432)
    assert len(out) <= IMAGE_BUDGET


def test_shrink_image_keeps_a_small_picture_small() -> None:
    out = shrink_image(_jpeg(320, 240))
    with Image.open(io.BytesIO(out)) as img:
        assert img.size == (320, 240)


def test_shrink_image_converts_transparency() -> None:
    out = shrink_image(_jpeg(800, 800, mode="RGBA"))
    with Image.open(io.BytesIO(out)) as img:
        assert img.mode == "RGB"


def test_shrink_image_stays_within_budget_for_noise() -> None:
    """Noise does not compress: lower quality and then a smaller size keep it in budget."""
    raw = _jpeg(1600, 1600, noise=True)
    out = shrink_image(raw)
    assert len(out) <= IMAGE_BUDGET
    payload = rich_payload("x", "m", title=None, buttons=[], timeout=30, image=out)
    assert len(payload) < MAX_RICH_PAYLOAD * 3 // 4


def test_shrink_image_refuses_what_is_no_image() -> None:
    with pytest.raises(OSError):  # PIL.UnidentifiedImageError
        shrink_image(b"<html>not a picture</html>")


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b'{"id":"a","button":"open","reason":"clicked"}', ("a", "open", "clicked")),
        (b'{"id":"a","button":null,"reason":"timeout"}', ("a", None, "timeout")),
        (b'{"id":"a","reason":"dismissed"}', ("a", None, "dismissed")),
        (
            b'{"id":"a","button":null,"reason":"some_new_reason"}',
            ("a", None, "some_new_reason"),
        ),
        (b"", None),
        (b"not json", None),
        (b"[1]", None),
        (b'{"button":null,"reason":"timeout"}', None),
        (b'{"id":5,"button":null,"reason":"timeout"}', None),
        (b'{"id":"a","button":null,"reason":"Timeout!"}', None),
        (b'{"id":"a","button":"Open","reason":"clicked"}', None),
        (b'{"id":"a","button":3,"reason":"clicked"}', None),
        (b'{"id":"a","reason":"timeout","x":"' + b"y" * 2000 + b'"}', None),
    ],
)
def test_parse_result(payload: bytes, expected: Any) -> None:
    assert parse_result(payload) == expected


def test_button_ids_are_made_from_titles() -> None:
    raw = SEND_TOAST_SCHEMA(
        {
            "device_id": "x",
            "message": "m",
            "buttons": [
                "Open door",
                {"title": "Ignore", "id": "open_door_2"},
                "Open door",
            ],
        }
    )["buttons"]
    assert toast_buttons(raw) == [
        ToastButton("open_door", "Open door"),
        ToastButton("open_door_2", "Ignore"),
        ToastButton("open_door_3", "Open door"),
    ]
    assert toast_buttons([{"title": "!!!"}, {"title": "Doe 🚪 open"}]) == [
        ToastButton("button_1", "!!!"),
        ToastButton("doe_open", "Doe 🚪 open"),
    ]


def test_duplicate_button_ids_are_refused() -> None:
    with pytest.raises(ServiceValidationError) as err:
        toast_buttons([{"title": "A", "id": "a"}, {"title": "B", "id": "a"}])
    assert err.value.translation_key == "duplicate_button_id"


@pytest.mark.parametrize(
    "data",
    [
        {"buttons": ["a", "b", "c", "d"]},
        {"buttons": [{"title": "  "}]},
        {"buttons": [{"title": "A", "id": "Open"}]},
        {"buttons": [{"title": "A", "id": "a" * 33}]},
        {"buttons": [{"title": "A", "url": "http://x"}]},
        {"timeout": 4},
        {"timeout": 301},
        {"camera": "light.kitchen"},
    ],
)
def test_schema_refuses(data: dict[str, Any]) -> None:
    with pytest.raises(vol.Invalid):
        SEND_TOAST_SCHEMA({"device_id": "x", "message": "m", **data})


def test_schema_defaults() -> None:
    data = SEND_TOAST_SCHEMA({"device_id": "x", "message": "m"})
    assert data["buttons"] == []
    assert data["timeout"] == 30


@pytest.mark.parametrize("camera", [None, ""])
def test_schema_no_camera(camera: str | None) -> None:
    """A template that renders `none` or nothing means: no picture."""
    data = SEND_TOAST_SCHEMA({"device_id": "x", "message": "m", "camera": camera})
    assert data["camera"] is None


# --- The action -----------------------------------------------------------------------


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    features: list[str] | None = FEATURES,
) -> str:
    """Set up the PC; return the id of its device in Home Assistant."""
    # The cameras the tests use exist; camera.typo does not.
    for camera in ("camera.front_door", "camera.x"):
        hass.states.async_set(camera, "idle")
    aioclient_mock.get(RELEASES_URL, json=[release("v0.2.0")])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if features is not None:
        async_fire_mqtt_message(
            hass, INFO_TOPIC, info_payload(version="0.2.0", features=features)
        )
        await hass.async_block_till_done()
    (device,) = dr.async_get(hass).async_get_devices(identifiers={(DOMAIN, DEVICE_ID)})
    return device.id


def _call(
    hass: HomeAssistant, data: dict[str, Any], *, response: bool = True
) -> asyncio.Task:
    return hass.async_create_task(
        hass.services.async_call(
            DOMAIN, "send_toast", data, blocking=True, return_response=response
        )
    )


def _rich_payloads(mqtt_mock: MqttMockHAClient) -> list[dict[str, Any]]:
    return [
        json.loads(call.args[1])
        for call in mqtt_mock.async_publish.call_args_list
        if call.args[0] == RICH_TOPIC
    ]


async def _wait_published(mqtt_mock: MqttMockHAClient, count: int) -> list[dict]:
    for _ in range(200):
        if len(payloads := _rich_payloads(mqtt_mock)) >= count:
            return payloads
        await asyncio.sleep(0)
    raise AssertionError(
        f"expected {count} toasts, got {len(_rich_payloads(mqtt_mock))}"
    )


def _answer(
    hass: HomeAssistant,
    toast_id: str,
    button: str | None,
    reason: str,
    *,
    retain: bool = False,
    **extra: Any,
) -> None:
    async_fire_mqtt_message(
        hass,
        RESULT_TOPIC,
        json.dumps({"id": toast_id, "button": button, "reason": reason, **extra}),
        retain=retain,
    )


async def test_send_toast_returns_the_clicked_button(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    events = async_capture_events(hass, EVENT_TOAST_RESULT)
    task = _call(
        hass,
        {
            "device_id": device,
            "title": "Doorbell",
            "message": "Someone is at the door",
            "buttons": ["Open door", "Ignore"],
            "timeout": 20,
        },
    )
    (payload,) = await _wait_published(mqtt_mock, 1)
    assert payload == {
        "id": payload["id"],
        "title": "Doorbell",
        "message": "Someone is at the door",
        "buttons": [
            {"id": "open_door", "title": "Open door"},
            {"id": "ignore", "title": "Ignore"},
        ],
        "timeout": 20,
    }
    assert len(payload["id"]) == 32
    call = next(
        c for c in mqtt_mock.async_publish.call_args_list if c.args[0] == RICH_TOPIC
    )
    assert call.args[2:] == (0, False)  # QoS 0, never retained

    # `duplicate` is ignored: the waiting toast answers for itself.
    _answer(hass, payload["id"], None, "duplicate")
    await asyncio.sleep(0)
    assert not task.done()
    _answer(hass, payload["id"], "open_door", "clicked")
    response = await task
    assert response == {"id": payload["id"], "button": "open_door", "reason": "clicked"}
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data == {"device_id": device, **response}

    # A second answer for the same id is late: nothing happens.
    _answer(hass, payload["id"], "ignore", "clicked")
    await hass.async_block_till_done()
    assert len(events) == 1


async def test_concurrent_toasts_each_get_their_own_answer(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    first = _call(hass, {"device_id": device, "message": "one", "buttons": ["A"]})
    second = _call(hass, {"device_id": device, "message": "two", "buttons": ["B"]})
    third = _call(hass, {"device_id": device, "message": "three"})
    payloads = await _wait_published(mqtt_mock, 3)
    ids = {p["message"]: p["id"] for p in payloads}
    assert len(set(ids.values())) == 3

    # Answers in another order than sent; a foreign button and an unknown id are ignored.
    _answer(hass, ids["one"], "b", "clicked")
    _answer(hass, "someone_else", None, "dismissed")
    _answer(hass, ids["three"], None, "dismissed")
    _answer(hass, ids["two"], "b", "clicked")
    assert await second == {"id": ids["two"], "button": "b", "reason": "clicked"}
    assert await third == {"id": ids["three"], "button": None, "reason": "dismissed"}
    assert not first.done()
    _answer(hass, ids["one"], None, "suppressed")
    assert await first == {"id": ids["one"], "button": None, "reason": "suppressed"}


async def test_suppressed_while_sharing_is_an_answer_not_an_error(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """App #3: a toast the app holds back while the screen is shared (dropped, or no
    longer current when sharing ends) is answered `suppressed`: the action returns that
    as its response, it does not raise, and the event carries it too."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    events = async_capture_events(hass, EVENT_TOAST_RESULT)
    call = _call(
        hass, {"device_id": device, "message": "Doorbell", "buttons": ["Open"]}
    )
    (payload,) = await _wait_published(mqtt_mock, 1)
    _answer(hass, payload["id"], None, "suppressed")
    assert await call == {"id": payload["id"], "button": None, "reason": "suppressed"}
    await hass.async_block_till_done()
    assert [e.data["reason"] for e in events] == ["suppressed"]


async def test_no_answer_after_the_timeout(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """The app drops a toast over its pre-limit without any answer: never hang."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    events = async_capture_events(hass, EVENT_TOAST_RESULT)
    task = _call(hass, {"device_id": device, "message": "m", "timeout": 10})
    (payload,) = await _wait_published(mqtt_mock, 1)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10 + ANSWER_MARGIN - 1))
    await asyncio.sleep(0)
    assert not task.done()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10 + ANSWER_MARGIN + 1))
    assert await task == {"id": payload["id"], "button": None, "reason": "no_answer"}
    await hass.async_block_till_done()
    assert [e.data["reason"] for e in events] == ["no_answer"]

    # A late answer is dropped.
    _answer(hass, payload["id"], None, "timeout")
    await hass.async_block_till_done()
    assert len(events) == 1


async def test_without_response_data_the_answer_is_an_event(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    events = async_capture_events(hass, EVENT_TOAST_RESULT)
    assert (
        await hass.services.async_call(
            DOMAIN,
            "send_toast",
            {
                "device_id": device,
                "message": "m",
                "buttons": [{"title": "Ok", "id": "ok"}],
            },
            blocking=True,
        )
        is None
    )
    (payload,) = _rich_payloads(mqtt_mock)
    _answer(hass, payload["id"], "ok", "clicked")
    await hass.async_block_till_done()
    assert [e.data for e in events] == [
        {"device_id": device, "id": payload["id"], "button": "ok", "reason": "clicked"}
    ]


async def test_unload_ends_waiting_toasts(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    task = _call(hass, {"device_id": device, "message": "m"})
    (payload,) = await _wait_published(mqtt_mock, 1)
    toasts = pc_entry.runtime_data.toasts
    assert toasts.pending_count == 1
    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    assert await task == {"id": payload["id"], "button": None, "reason": "no_answer"}
    assert toasts.pending_count == 0

    # The subscription is gone, and so is the deadline: nothing fires later.
    events = async_capture_events(hass, EVENT_TOAST_RESULT)
    _answer(hass, payload["id"], None, "timeout")
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=400))
    await hass.async_block_till_done()
    assert events == []

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "send_toast", {"device_id": device, "message": "m"}, blocking=True
        )
    assert err.value.translation_key == "pc_not_loaded"
    assert not isinstance(err.value, ServiceValidationError)


@pytest.mark.parametrize(
    ("features", "availability", "key", "validation"),
    [
        (["in_meeting", "toast"], "online", "toast_rich_unsupported", True),
        (None, "online", "toast_rich_unsupported", True),
        # Offline is a state of the PC, not a mistake in the call.
        (FEATURES, "offline", "pc_offline", False),
    ],
)
async def test_gating(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    features: list[str] | None,
    availability: str,
    key: str,
    validation: bool,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock, features)
    async_fire_mqtt_message(hass, f"{BASE}/availability", availability)
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "send_toast", {"device_id": device, "message": "m"}, blocking=True
        )
    assert err.value.translation_key == key
    assert isinstance(err.value, ServiceValidationError) is validation
    assert _rich_payloads(mqtt_mock) == []


async def test_online_again_after_offline(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    async_fire_mqtt_message(hass, f"{BASE}/availability", "offline")
    async_fire_mqtt_message(hass, f"{BASE}/availability", "garbage")
    await hass.async_block_till_done()
    assert pc_entry.runtime_data.toasts.online is False
    async_fire_mqtt_message(hass, f"{BASE}/availability", "online")
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN, "send_toast", {"device_id": device, "message": "m"}, blocking=True
    )
    assert len(_rich_payloads(mqtt_mock)) == 1


async def test_unknown_device_and_empty_message(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    foreign = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", "x")}
    )
    for device_id in ("nope", foreign.id):
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                DOMAIN,
                "send_toast",
                {"device_id": device_id, "message": "m"},
                blocking=True,
            )
        assert err.value.translation_key == "unknown_pc"
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "send_toast", {"device_id": device, "message": "  "}, blocking=True
        )
    assert err.value.translation_key == "empty_toast_message"
    assert _rich_payloads(mqtt_mock) == []


async def test_other_pc_entry_is_not_used(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """The toast goes to the picked PC's topic only."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    second = MockConfigEntry(
        domain=DOMAIN,
        title="Teams HA Link (other)",
        unique_id="other_pc",
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PC, CONF_DEVICE_ID: "other_pc"},
    )
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN, "send_toast", {"device_id": device, "message": "m"}, blocking=True
    )
    topics = [c.args[0] for c in mqtt_mock.async_publish.call_args_list]
    assert RICH_TOPIC in topics
    assert "teamshalink/other_pc/toast/rich" not in topics


async def test_camera_picture_is_sent_as_bytes(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    snapshot = AsyncMock(return_value=b"\xff\xd8small jpeg")
    with patch(
        "custom_components.teams_ha_link.services.async_camera_snapshot", snapshot
    ):
        await hass.services.async_call(
            DOMAIN,
            "send_toast",
            {"device_id": device, "message": "m", "camera": "camera.front_door"},
            blocking=True,
        )
    snapshot.assert_awaited_once_with(hass, "camera.front_door")
    (payload,) = _rich_payloads(mqtt_mock)
    assert base64.b64decode(payload["image"]) == b"\xff\xd8small jpeg"


async def test_camera_failure_sends_without_picture(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    with (
        caplog.at_level(logging.WARNING),
        patch(
            "custom_components.teams_ha_link.services.async_camera_snapshot",
            AsyncMock(side_effect=HomeAssistantError("Unable to get image")),
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            "send_toast",
            {"device_id": device, "message": "m", "camera": "camera.front_door"},
            blocking=True,
        )
    (payload,) = _rich_payloads(mqtt_mock)
    assert "image" not in payload
    assert "No image from camera.front_door" in caplog.text


async def test_camera_snapshot_uses_the_camera_integration(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real helper: camera.async_get_image, then shrunk in the executor.

    The camera integration needs PyTurboJPEG and numpy, which the test environments do
    not have, so a stand-in module with the same function is used.
    """
    calls: list[str] = []
    picture = _jpeg(1920, 1080)

    async def async_get_image(hass_: HomeAssistant, entity_id: str) -> Any:
        calls.append(entity_id)
        if entity_id == "camera.broken":
            raise HomeAssistantError("Unable to get image")
        content = b"garbage" if entity_id == "camera.garbage" else picture
        return types.SimpleNamespace(content_type="image/jpeg", content=content)

    stand_in = types.ModuleType("homeassistant.components.camera")
    stand_in.async_get_image = async_get_image
    monkeypatch.setitem(sys.modules, "homeassistant.components.camera", stand_in)
    monkeypatch.setattr(
        sys.modules["homeassistant.components"], "camera", stand_in, raising=False
    )

    out = await async_camera_snapshot(hass, "camera.front_door")
    with Image.open(io.BytesIO(out)) as img:
        assert img.size == (768, 432)
    with pytest.raises(HomeAssistantError):
        await async_camera_snapshot(hass, "camera.broken")
    with pytest.raises(HomeAssistantError):
        await async_camera_snapshot(hass, "camera.garbage")
    assert calls == ["camera.front_door", "camera.broken", "camera.garbage"]


async def test_mqtt_not_connected(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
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
            DOMAIN, "send_toast", {"device_id": device, "message": "m"}, blocking=True
        )
    assert err.value.translation_key == "mqtt_not_connected"
    assert _rich_payloads(mqtt_mock) == []


# --- services.yaml and translations ------------------------------------------------


async def test_services_yaml_and_translations(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    await _setup(hass, pc_entry, aioclient_mock)
    assert (
        hass.services.supports_response(DOMAIN, "send_toast")
        is SupportsResponse.OPTIONAL
    )
    root = Path(__file__).parent.parent / "custom_components" / DOMAIN
    fields = load_yaml_dict(str(root / "services.yaml"))["send_toast"]["fields"]
    assert set(fields) == {
        "device_id",
        "message",
        "title",
        "camera",
        "buttons",
        "timeout",
    }
    for field in fields.values():
        selector.validate_selector(field["selector"])

    keys = {
        "unknown_pc",
        "pc_not_loaded",
        "toast_rich_unsupported",
        "pc_offline",
        "mqtt_not_connected",
        "duplicate_button_id",
        "empty_toast_message",
        "toast_too_large",
        "pc_reloaded",
    }
    for lang in ("en", "nl"):
        strings = json.loads(
            (root / "translations" / f"{lang}.json").read_text(encoding="utf-8")
        )
        service = strings["services"]["send_toast"]
        assert service["name"]
        assert service["description"]
        assert set(service["fields"]) == set(fields)
        assert all(f["name"] and f["description"] for f in service["fields"].values())
        assert set(strings["selector"]["buttons"]["fields"]) == {"title", "id"}
        assert keys <= set(strings["exceptions"])


# --- Review fixes (#33) ---------------------------------------------------------------


def _png_header_only(width: int, height: int) -> bytes:
    """A PNG that claims a size but holds no pixels: only its header can be read."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def test_shrink_image_refuses_a_huge_picture_before_decoding() -> None:
    """7000 x 7000 is 49 MP: refused from the header alone, nothing is allocated."""
    with pytest.raises(ValueError, match="too large"):
        shrink_image(_png_header_only(7000, 7000))


def test_shrink_image_passes_on_errors_of_a_broken_file() -> None:
    raw = _jpeg(640, 480)
    with pytest.raises(OSError):
        shrink_image(raw[: len(raw) // 2])


def test_shrink_image_applies_exif_orientation() -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees clockwise to show
    out = io.BytesIO()
    Image.new("RGB", (200, 100), "blue").save(out, format="JPEG", exif=exif)
    with Image.open(io.BytesIO(shrink_image(out.getvalue()))) as img:
        assert img.size == (100, 200)


def test_shrink_image_puts_transparency_on_white() -> None:
    out = io.BytesIO()
    Image.new("RGBA", (50, 50), (0, 0, 0, 0)).save(out, format="PNG")
    with Image.open(io.BytesIO(shrink_image(out.getvalue()))) as img:
        assert all(channel > 245 for channel in img.getpixel((25, 25)))


def test_button_titles_are_cut_and_encodable() -> None:
    raw = SEND_TOAST_SCHEMA(
        {"device_id": "x", "message": "m", "buttons": [{"title": "x" * 60}]}
    )["buttons"]
    assert raw == [{"title": "x" * 40}]
    data = json.loads(
        rich_payload(
            "x",
            "m",
            title=None,
            buttons=[ToastButton("a", "b\udc00" + "c" * 50)],
            timeout=30,
            image=None,
        )
    )
    assert data["buttons"] == [{"id": "a", "title": "b?" + "c" * 38}]


@pytest.mark.parametrize("camera", ["none", "None", " NONE "])
def test_schema_camera_none_text(camera: str) -> None:
    data = SEND_TOAST_SCHEMA({"device_id": "x", "message": "m", "camera": camera})
    assert data["camera"] is None


async def test_snapshot_helper_catches_every_error(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pillow raises many kinds for a broken file; each one means: no picture."""

    async def async_get_image(hass_: HomeAssistant, entity_id: str) -> Any:
        return types.SimpleNamespace(content_type="image/jpeg", content=b"x")

    stand_in = types.ModuleType("homeassistant.components.camera")
    stand_in.async_get_image = async_get_image
    monkeypatch.setitem(sys.modules, "homeassistant.components.camera", stand_in)
    monkeypatch.setattr(
        sys.modules["homeassistant.components"], "camera", stand_in, raising=False
    )
    for error in (struct.error("bad"), EOFError(), SyntaxError("bad"), OSError()):
        with (
            patch(
                "custom_components.teams_ha_link.toast.shrink_image",
                side_effect=error,
            ),
            pytest.raises(HomeAssistantError),
        ):
            await async_camera_snapshot(hass, "camera.front_door")


async def test_picture_gets_the_longer_margin(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """The app checks pictures one at a time, up to 30 s each, before the toast shows."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    with patch(
        "custom_components.teams_ha_link.services.async_camera_snapshot",
        AsyncMock(return_value=b"\xff\xd8jpeg"),
    ):
        task = _call(
            hass,
            {"device_id": device, "message": "m", "camera": "camera.x", "timeout": 10},
        )
        (payload,) = await _wait_published(mqtt_mock, 1)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10 + ANSWER_MARGIN + 1))
    await asyncio.sleep(0)
    assert not task.done()
    async_fire_time_changed(
        hass, utcnow() + timedelta(seconds=10 + ANSWER_MARGIN_IMAGE + 1)
    )
    assert await task == {"id": payload["id"], "button": None, "reason": "no_answer"}


async def test_too_large_payload_is_a_translated_error(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    with (
        patch(
            "custom_components.teams_ha_link.services.async_camera_snapshot",
            AsyncMock(return_value=b"0" * (400 * 1024)),
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "send_toast",
            {"device_id": device, "message": "m", "camera": "camera.x"},
            blocking=True,
        )
    assert err.value.translation_key == "toast_too_large"
    assert _rich_payloads(mqtt_mock) == []
    assert pc_entry.runtime_data.toasts.pending_count == 0


async def test_unload_during_the_snapshot_publishes_nothing(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    toasts = pc_entry.runtime_data.toasts

    async def unload_meanwhile(hass_: HomeAssistant, entity_id: str) -> bytes:
        assert await hass.config_entries.async_unload(pc_entry.entry_id)
        return b"\xff\xd8jpeg"

    with (
        patch(
            "custom_components.teams_ha_link.services.async_camera_snapshot",
            unload_meanwhile,
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "send_toast",
            {"device_id": device, "message": "m", "camera": "camera.x"},
            blocking=True,
        )
    assert err.value.translation_key == "pc_not_loaded"
    assert _rich_payloads(mqtt_mock) == []

    # The stopped listener itself refuses too, whoever calls it.
    with pytest.raises(HomeAssistantError) as err:
        await toasts.async_send("m", None, [], 30, None)
    assert err.value.translation_key == "pc_not_loaded"
    assert _rich_payloads(mqtt_mock) == []


async def test_reload_during_the_snapshot_uses_the_new_listener(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    old = pc_entry.runtime_data.toasts

    async def reload_meanwhile(hass_: HomeAssistant, entity_id: str) -> bytes:
        assert await hass.config_entries.async_reload(pc_entry.entry_id)
        async_fire_mqtt_message(
            hass, INFO_TOPIC, info_payload(version="0.2.0", features=FEATURES)
        )
        await hass.async_block_till_done()
        return b"\xff\xd8jpeg"

    with patch(
        "custom_components.teams_ha_link.services.async_camera_snapshot",
        reload_meanwhile,
    ):
        task = _call(hass, {"device_id": device, "message": "m", "camera": "camera.x"})
        (payload,) = await _wait_published(mqtt_mock, 1)
    new = pc_entry.runtime_data.toasts
    assert new is not old
    assert new.pending_count == 1
    _answer(hass, payload["id"], None, "dismissed")
    assert await task == {"id": payload["id"], "button": None, "reason": "dismissed"}


def _script_config(device: str) -> dict[str, Any]:
    return {
        "script": {
            "doorbell": {
                "sequence": [
                    {
                        "action": f"{DOMAIN}.send_toast",
                        "data": {"device_id": device, "message": "m"},
                        "response_variable": "toast",
                    }
                ]
            }
        }
    }


async def test_stopping_the_script_keeps_the_toast(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """A stopped script does not end the toast: its answer still fires the event once."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "doorbell": {
                    "sequence": [
                        {
                            "action": f"{DOMAIN}.send_toast",
                            "data": {"device_id": device, "message": "m"},
                            "response_variable": "toast",
                        }
                    ]
                }
            }
        },
    )
    events = async_capture_events(hass, EVENT_TOAST_RESULT)
    await hass.services.async_call(
        "script", "turn_on", {"entity_id": "script.doorbell"}
    )
    (payload,) = await _wait_published(mqtt_mock, 1)
    assert hass.states.get("script.doorbell").state == "on"
    await hass.services.async_call(
        "script", "turn_off", {"entity_id": "script.doorbell"}, blocking=True
    )
    assert hass.states.get("script.doorbell").state == "off"
    toasts = pc_entry.runtime_data.toasts
    assert toasts.pending_count == 1

    _answer(hass, payload["id"], None, "dismissed")
    await hass.async_block_till_done()
    assert toasts.pending_count == 0
    assert [e.data["reason"] for e in events] == ["dismissed"]


async def test_failed_publish_leaves_no_toast(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    events = async_capture_events(hass, EVENT_TOAST_RESULT)
    with (
        patch(
            "custom_components.teams_ha_link.toast.mqtt.async_publish",
            AsyncMock(side_effect=HomeAssistantError("no broker")),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN, "send_toast", {"device_id": device, "message": "m"}, blocking=True
        )
    assert pc_entry.runtime_data.toasts.pending_count == 0
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=400))
    await hass.async_block_till_done()
    assert events == []


def _jpeg_claiming(width: int, height: int) -> bytes:
    """A small real JPEG whose frame header claims another size."""
    raw = bytearray(_jpeg(64, 48))
    sof = raw.index(b"\xff\xc0")
    raw[sof + 5 : sof + 9] = struct.pack(">HH", height, width)
    return bytes(raw)


def test_shrink_image_limits_per_format() -> None:
    """16 MP for formats decoded at full size, 40 MP for JPEG (draft scales it down)."""
    with pytest.raises(ValueError, match="too large"):
        shrink_image(_png_header_only(4500, 4000))  # 18 MP PNG
    with pytest.raises(ValueError, match="too large"):
        shrink_image(_jpeg_claiming(8000, 5200))  # 41.6 MP JPEG
    # A 35 MP JPEG passes the size check: draft() decodes it at 1/8. This one is only
    # 64 x 48 inside, so decoding may fail or give grey; either way not "too large".
    try:
        shrink_image(_jpeg_claiming(7000, 5000))
    except Exception as err:
        assert "too large" not in str(err)


def test_shrink_image_only_opens_snapshot_formats() -> None:
    out = io.BytesIO()
    Image.new("RGB", (32, 32), "green").save(out, format="TIFF")
    with pytest.raises(OSError):  # PIL.UnidentifiedImageError
        shrink_image(out.getvalue())
    for fmt in ("PNG", "WEBP", "GIF", "BMP"):
        out = io.BytesIO()
        Image.new("RGB", (32, 32), "green").save(out, format=fmt)
        assert shrink_image(out.getvalue())[:2] == b"\xff\xd8"


async def test_reload_during_the_snapshot_without_info_yet(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """Right after a reload the app's info may not be back: no claim of an old app."""
    device = await _setup(hass, pc_entry, aioclient_mock)

    async def reload_meanwhile(hass_: HomeAssistant, entity_id: str) -> bytes:
        assert await hass.config_entries.async_reload(pc_entry.entry_id)
        return b"\xff\xd8jpeg"

    with (
        patch(
            "custom_components.teams_ha_link.services.async_camera_snapshot",
            reload_meanwhile,
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "send_toast",
            {"device_id": device, "message": "m", "camera": "camera.x"},
            blocking=True,
        )
    assert err.value.translation_key == "pc_reloaded"
    assert _rich_payloads(mqtt_mock) == []


async def test_stopping_the_script_during_the_publish_keeps_the_toast(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """A cancel while the publish waits for the broker: the toast stays and answers."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    assert await async_setup_component(hass, "script", _script_config(device))
    events = async_capture_events(hass, EVENT_TOAST_RESULT)
    entered = asyncio.Event()
    published: list[dict[str, Any]] = []

    async def hanging_publish(
        hass_: HomeAssistant, topic: str, payload: str, *_: Any
    ) -> None:
        published.append(json.loads(payload))
        entered.set()
        await asyncio.Event().wait()  # the broker never confirms

    with patch(
        "custom_components.teams_ha_link.toast.mqtt.async_publish", hanging_publish
    ):
        await hass.services.async_call(
            "script", "turn_on", {"entity_id": "script.doorbell"}
        )
        await asyncio.wait_for(entered.wait(), 5)
        await hass.services.async_call(
            "script", "turn_off", {"entity_id": "script.doorbell"}, blocking=True
        )
    assert hass.states.get("script.doorbell").state == "off"
    toasts = pc_entry.runtime_data.toasts
    assert toasts.pending_count == 1

    _answer(hass, published[0]["id"], None, "dismissed")
    await hass.async_block_till_done()
    assert toasts.pending_count == 0
    assert [e.data["reason"] for e in events] == ["dismissed"]


def test_shrink_image_treats_mpo_as_jpeg() -> None:
    """A JPEG with the MP extension opens as MPO: it gets the JPEG limit (40 MP)."""
    small = Image.new("RGB", (64, 48), "red")
    out = io.BytesIO()
    small.save(out, format="MPO", save_all=True, append_images=[small.copy()])
    raw = bytearray(out.getvalue())
    sof = raw.index(b"\xff\xc0")
    raw[sof + 5 : sof + 9] = struct.pack(">HH", 4000, 5000)  # claims 5000 x 4000
    with Image.open(io.BytesIO(bytes(raw))) as img:
        assert img.format == "MPO"
        assert img.size == (5000, 4000)
    # 20 MP is above the 16 MP of other formats, but passes the size check.
    try:
        shrink_image(bytes(raw))
    except Exception as err:
        assert "too large" not in str(err)


# --- Pre-release review v0.3.0 ------------------------------------------------------


def _jpeg_claiming_progressive(width: int, height: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), "red").save(out, format="JPEG", progressive=True)
    raw = bytearray(out.getvalue())
    sof = raw.index(b"\xff\xc2")
    raw[sof + 5 : sof + 9] = struct.pack(">HH", height, width)
    return bytes(raw)


def test_shrink_image_lower_limit_for_full_size_decoding() -> None:
    """9 MP for PNG and other formats, and for a progressive JPEG (no draft())."""
    with pytest.raises(ValueError, match="too large"):
        shrink_image(_png_header_only(3200, 3000))  # 9.6 MP PNG
    with pytest.raises(ValueError, match="too large"):
        shrink_image(_jpeg_claiming_progressive(3500, 3000))  # 10.5 MP progressive
    # The same size as a baseline JPEG passes the size check.
    try:
        shrink_image(_jpeg_claiming(3500, 3000))
    except Exception as err:
        assert "too large" not in str(err)
    # A real progressive JPEG below the limit is shrunk as usual.
    out = io.BytesIO()
    Image.new("RGB", (1600, 1200), "red").save(out, format="JPEG", progressive=True)
    with Image.open(io.BytesIO(shrink_image(out.getvalue()))) as img:
        assert img.size == (768, 576)


async def test_pictures_are_shrunk_one_at_a_time(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def async_get_image(hass_: HomeAssistant, entity_id: str) -> Any:
        return types.SimpleNamespace(content_type="image/jpeg", content=b"x")

    stand_in = types.ModuleType("homeassistant.components.camera")
    stand_in.async_get_image = async_get_image
    monkeypatch.setitem(sys.modules, "homeassistant.components.camera", stand_in)
    monkeypatch.setattr(
        sys.modules["homeassistant.components"], "camera", stand_in, raising=False
    )
    lock = threading.Lock()
    running = 0
    most = 0

    def slow_shrink(raw: bytes, **_sizes: int) -> bytes:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.05)
        with lock:
            running -= 1
        return b"\xff\xd8"

    with patch("custom_components.teams_ha_link.toast.shrink_image", slow_shrink):
        results = await asyncio.gather(
            *(async_camera_snapshot(hass, f"camera.c{n}") for n in range(3))
        )
    assert results == [b"\xff\xd8"] * 3
    assert most == 1


@pytest.mark.parametrize(
    "error", [ConnectionError("gone"), RuntimeError("bug"), ImportError("no camera")]
)
async def test_any_camera_error_sends_without_picture(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Through the action: an error that is no HomeAssistantError still sends the toast."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    hass.states.async_set("camera.front_door", "idle")

    async def async_get_image(hass_: HomeAssistant, entity_id: str) -> Any:
        raise error

    stand_in = types.ModuleType("homeassistant.components.camera")
    stand_in.async_get_image = async_get_image
    monkeypatch.setitem(sys.modules, "homeassistant.components.camera", stand_in)
    monkeypatch.setattr(
        sys.modules["homeassistant.components"], "camera", stand_in, raising=False
    )
    with caplog.at_level(logging.WARNING):
        await hass.services.async_call(
            DOMAIN,
            "send_toast",
            {"device_id": device, "message": "m", "camera": "camera.front_door"},
            blocking=True,
        )
    (payload,) = _rich_payloads(mqtt_mock)
    assert "image" not in payload
    assert "No image from camera.front_door" in caplog.text


async def test_unknown_camera_is_an_error(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "send_toast",
            {"device_id": device, "message": "m", "camera": "camera.typo"},
            blocking=True,
        )
    assert err.value.translation_key == "camera_not_found"
    assert err.value.translation_placeholders == {"camera": "camera.typo"}
    assert _rich_payloads(mqtt_mock) == []


async def test_registered_camera_without_state_is_tried(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """A camera in the registry (for example not loaded yet) exists: try it."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    er.async_get(hass).async_get_or_create(
        "camera", "demo", "door", suggested_object_id="registered"
    )
    snapshot = AsyncMock(side_effect=HomeAssistantError("not loaded"))
    with patch(
        "custom_components.teams_ha_link.services.async_camera_snapshot", snapshot
    ):
        await hass.services.async_call(
            DOMAIN,
            "send_toast",
            {"device_id": device, "message": "m", "camera": "camera.registered"},
            blocking=True,
        )
    snapshot.assert_awaited_once()
    assert len(_rich_payloads(mqtt_mock)) == 1


async def test_at_most_20_waiting_toasts_per_pc(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    data = {"device_id": device, "message": "m"}
    for _ in range(MAX_PENDING_TOASTS):
        await hass.services.async_call(DOMAIN, "send_toast", data, blocking=True)
    toasts = pc_entry.runtime_data.toasts
    assert toasts.pending_count == MAX_PENDING_TOASTS == 20
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "send_toast", data, blocking=True)
    assert err.value.translation_key == "too_many_toasts"
    assert len(_rich_payloads(mqtt_mock)) == MAX_PENDING_TOASTS

    # One answer frees a place.
    _answer(hass, _rich_payloads(mqtt_mock)[0]["id"], None, "dismissed")
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "send_toast", data, blocking=True)
    assert toasts.pending_count == MAX_PENDING_TOASTS


@pytest.mark.parametrize("empty", ["", "   ", None])
def test_empty_button_id_means_no_id(empty: str | None) -> None:
    raw = SEND_TOAST_SCHEMA(
        {
            "device_id": "x",
            "message": "m",
            "buttons": [{"title": "Open door", "id": empty}],
        }
    )["buttons"]
    assert raw == [{"title": "Open door"}]
    assert toast_buttons(raw) == [ToastButton("open_door", "Open door")]


# --- A click that arrives late (app #145) -------------------------------------------


@pytest.mark.parametrize("button", ["open", None])
async def test_a_late_click_does_nothing(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    clock: Callable[[float], None],
    caplog: pytest.LogCaptureFixture,
    button: str | None,
) -> None:
    """A button and the toast itself: no `clicked`, no button, but an answer and a log."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    events = async_capture_events(hass, EVENT_TOAST_RESULT)
    data = {
        "device_id": device,
        "message": "Someone is at the door",
        "buttons": [{"title": "Open door", "id": "open"}],
        "timeout": 300,
    }
    task = _call(hass, data)
    toast_id = (await _wait_published(mqtt_mock, 1))[0]["id"]
    clock(40)
    for _ in range(2):  # QoS 1 may deliver it twice
        _answer(hass, toast_id, button, "clicked", elapsed_ms=8000)
    want = {"id": toast_id, "button": None, "reason": "too_late"}
    assert await task == want
    await hass.async_block_till_done()
    assert [e.data for e in events] == [{"device_id": device, **want}]
    assert "A click on a toast does not count: it was 32" in caplog.text
    assert pc_entry.runtime_data.toasts.pending_count == 0

    # From the notification centre, minutes later: the wait is no delay.
    caplog.clear()
    task = _call(hass, data)
    toast_id = (await _wait_published(mqtt_mock, 2))[1]["id"]
    clock(290)
    _answer(hass, toast_id, button, "clicked", elapsed_ms=289_000)
    assert await task == {"id": toast_id, "button": button, "reason": "clicked"}
    assert "does not count" not in caplog.text


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({}, "clicked"),
        ({"elapsed_ms": -5}, "too_late"),
        ({"elapsed_ms": "1"}, "too_late"),
    ],
)
async def test_an_answer_without_a_usable_time(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    clock: Callable[[float], None],
    extra: dict[str, Any],
    reason: str,
) -> None:
    """An older app says no time and counts, however late; nonsense does not count."""
    device = await _setup(hass, pc_entry, aioclient_mock)
    task = _call(hass, {"device_id": device, "message": "x", "buttons": ["Open"]})
    toast_id = (await _wait_published(mqtt_mock, 1))[0]["id"]
    clock(40)
    _answer(hass, toast_id, "open", "clicked", retain=True, **extra)
    for _ in range(20):
        await asyncio.sleep(0)
    assert not task.done(), "a retained answer is not one of the app"
    _answer(hass, toast_id, "open", "clicked", **extra)
    answer = await task
    assert answer["reason"] == reason
    assert answer["button"] == ("open" if reason == "clicked" else None)


async def test_only_a_click_can_be_too_late(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    clock: Callable[[float], None],
) -> None:
    device = await _setup(hass, pc_entry, aioclient_mock)
    task = _call(hass, {"device_id": device, "message": "x"})
    toast_id = (await _wait_published(mqtt_mock, 1))[0]["id"]
    clock(40)
    _answer(hass, toast_id, None, "dismissed", elapsed_ms=0)
    assert (await task)["reason"] == "dismissed"
