"""Rich toasts: a toast with a camera image and buttons, and its answer (#12).

The app (protocol 2, capability `toast_rich`) shows a toast for `teamshalink/<id>/toast/rich`
and answers once on `teamshalink/<id>/toast/result` (not retained):

- request: `{"id", "title"?, "message", "image"? (base64 PNG/JPEG), "buttons"?
  (at most 3 x {"id", "title"}), "timeout"? (5-300 s)}`, at most 512 KiB;
- answer: `{"id", "button", "reason"}` with `clicked`, `dismissed`, `timeout`,
  `suppressed`, `duplicate` or `invalid`.

A request over the app's pre-limit (10, then one per second) is dropped without any
answer, so every toast has its own deadline here: the toast's timeout plus a margin. Then
the answer is `no_answer`. `duplicate` is ignored: the waiting toast answers for itself.

Every toast ends in exactly one answer, which is the action's response data and also the
event `teams_ha_link_toast_result`. A late answer after `no_answer` is dropped.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import io
import json
import logging
import re
from typing import Any, Final
import uuid

from homeassistant.components import mqtt
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, TOPIC_BASE
from .entities import parse_availability

_LOGGER = logging.getLogger(__name__)

CAP_TOAST_RICH: Final = "toast_rich"
EVENT_TOAST_RESULT: Final = f"{DOMAIN}_toast_result"

# The app's limits (core/richtoast.rs and core/toastimage.rs in the app).
MAX_RICH_PAYLOAD: Final = 512 * 1024
MAX_BUTTONS: Final = 3
MAX_BUTTON_TITLE: Final = 40
MAX_TITLE: Final = 120
MAX_MESSAGE: Final = 1000
MIN_TIMEOUT: Final = 5
MAX_TIMEOUT: Final = 300
DEFAULT_TIMEOUT: Final = 30
BUTTON_ID_RE: Final = re.compile(r"[a-z0-9_]{1,32}")

# The image: the app scales to at most 768 px anyway and accepts at most 384 KiB decoded.
# A 768 px JPEG is usually 50-150 KiB; above IMAGE_BUDGET it is made smaller still, so the
# base64 text (4/3 of it) stays far below the payload limit.
IMAGE_MAX_SIDE: Final = 768
IMAGE_BUDGET: Final = 256 * 1024
IMAGE_QUALITIES: Final = (80, 65, 50)
IMAGE_MIN_SIDE: Final = 160

# Seconds after the toast's own timeout before the answer is `no_answer`: the broker round
# trip plus the app's image check (milliseconds normally).
ANSWER_MARGIN: Final = 15

REASON_NO_ANSWER: Final = "no_answer"
REASON_DUPLICATE: Final = "duplicate"
REASON_CLICKED: Final = "clicked"
# Reasons are passed on as the app sends them, so a reason a newer app adds still arrives.
_REASON_RE: Final = re.compile(r"[a-z_]{1,32}")
MAX_RESULT_PAYLOAD: Final = 1024


@dataclass(frozen=True, slots=True)
class ToastButton:
    """One button: the id comes back in the answer, the title is shown."""

    id: str
    title: str


@dataclass(frozen=True, slots=True)
class ToastResult:
    """The one answer to one toast."""

    id: str
    button: str | None
    reason: str

    def as_dict(self) -> dict[str, Any]:
        """Return the response data."""
        return {"id": self.id, "button": self.button, "reason": self.reason}


def new_toast_id() -> str:
    """Return a unique id (32 hex characters; the app allows 1-64 of `A-Za-z0-9_-`)."""
    return uuid.uuid4().hex


def _encodable(text: str) -> str:
    """Replace what UTF-8 cannot encode (lone surrogates) with `?`."""
    return text.encode("utf-8", "replace").decode("utf-8")


def rich_payload(
    toast_id: str,
    message: str,
    *,
    title: str | None,
    buttons: list[ToastButton],
    timeout: int,
    image: bytes | None,
) -> str:
    """Return the JSON for `toast/rich`.

    Title and message are cut to what the app shows (it cleans them again). The caller
    keeps the image within IMAGE_BUDGET, so the payload stays far below MAX_RICH_PAYLOAD;
    `ValueError` if it does not.
    """
    data: dict[str, Any] = {
        "id": toast_id,
        "message": _encodable(message[:MAX_MESSAGE]),
    }
    if title:
        data["title"] = _encodable(title[:MAX_TITLE])
    if image is not None:
        data["image"] = base64.b64encode(image).decode("ascii")
    if buttons:
        data["buttons"] = [{"id": b.id, "title": b.title} for b in buttons]
    data["timeout"] = timeout
    payload = json.dumps(data, ensure_ascii=False)
    if len(payload.encode("utf-8")) > MAX_RICH_PAYLOAD:
        raise ValueError("toast payload too large")
    return payload


def shrink_image(raw: bytes) -> bytes:
    """Return the image as a JPEG of at most IMAGE_MAX_SIDE px and IMAGE_BUDGET bytes.

    Blocking (Pillow): run it in the executor. Raises `ValueError` for anything Pillow
    cannot read, and if even the smallest size does not fit.
    """
    # Pillow is a dependency of Home Assistant core itself.
    from PIL import Image, UnidentifiedImageError  # noqa: PLC0415

    try:
        with Image.open(io.BytesIO(raw)) as img:
            # JPEG: let the decoder scale down already (much faster for 4K snapshots).
            img.draft("RGB", (IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
            picture = img.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as err:
        raise ValueError(f"unreadable image: {err}") from err

    side = IMAGE_MAX_SIDE
    while side >= IMAGE_MIN_SIDE:
        scaled = picture.copy()
        scaled.thumbnail((side, side), Image.Resampling.LANCZOS)
        for quality in IMAGE_QUALITIES:
            out = io.BytesIO()
            scaled.save(out, format="JPEG", quality=quality, optimize=True)
            if out.tell() <= IMAGE_BUDGET:
                return out.getvalue()
        side = side * 3 // 4
    raise ValueError("image does not fit the budget")


async def async_camera_snapshot(hass: HomeAssistant, entity_id: str) -> bytes:
    """Return a camera's snapshot, shrunk for the toast.

    Raises HomeAssistantError if the camera gives no image or one that cannot be read.
    """
    # Imported here: the camera integration is only needed for a toast with a picture.
    from homeassistant.components import camera  # noqa: PLC0415

    image = await camera.async_get_image(hass, entity_id)
    try:
        return await hass.async_add_executor_job(shrink_image, image.content)
    except ValueError as err:
        raise HomeAssistantError(str(err)) from err


def parse_result(payload: bytes) -> tuple[str, str | None, str] | None:
    """Return (id, button, reason) of a `toast/result`, or None if it is not one."""
    if not payload or len(payload) > MAX_RESULT_PAYLOAD:
        return None
    try:
        data = json.loads(payload)
    except ValueError, RecursionError:
        return None
    if not isinstance(data, dict):
        return None
    toast_id, button, reason = data.get("id"), data.get("button"), data.get("reason")
    if (
        not isinstance(toast_id, str)
        or not isinstance(reason, str)
        or not _REASON_RE.fullmatch(reason)
        or (
            button is not None
            and not (isinstance(button, str) and BUTTON_ID_RE.fullmatch(button))
        )
    ):
        return None
    return toast_id, button, reason


@dataclass(slots=True)
class _Pending:
    buttons: frozenset[str]
    future: asyncio.Future[ToastResult]
    cancel_timer: CALLBACK_TYPE | None = None


class RichToasts:
    """The rich toasts of one PC: sends them and matches each answer by its id."""

    def __init__(self, hass: HomeAssistant, device_id: str, ha_device_id: str) -> None:
        """Initialise; call `async_subscribe` before sending."""
        self._hass = hass
        self._device_id = device_id
        self._ha_device_id = ha_device_id
        base = f"{TOPIC_BASE}/{device_id}"
        self._rich_topic = f"{base}/toast/rich"
        self._result_topic = f"{base}/toast/result"
        self._availability_topic = f"{base}/availability"
        self._pending: dict[str, _Pending] = {}
        # The app's retained availability: True online, False offline, None unknown.
        self.online: bool | None = None

    @property
    def pending_count(self) -> int:
        """Return how many toasts wait for their answer."""
        return len(self._pending)

    async def async_subscribe(self) -> CALLBACK_TYPE:
        """Listen to `toast/result` and availability.

        The returned callback also ends every waiting toast with `no_answer`.
        """
        unsubscribe_result = await mqtt.async_subscribe(
            self._hass, self._result_topic, self._result_received, encoding=None
        )
        unsubscribe_availability = await mqtt.async_subscribe(
            self._hass,
            self._availability_topic,
            self._availability_received,
            encoding=None,
        )

        @callback
        def stop() -> None:
            unsubscribe_result()
            unsubscribe_availability()
            for toast_id in list(self._pending):
                self._finish(ToastResult(toast_id, None, REASON_NO_ANSWER))

        return stop

    async def async_send(
        self,
        message: str,
        title: str | None,
        buttons: list[ToastButton],
        timeout: int,
        image: bytes | None,
    ) -> asyncio.Future[ToastResult]:
        """Publish one toast and return the future of its one answer.

        The future always ends: with the app's answer, or `no_answer` after the toast's
        timeout plus ANSWER_MARGIN seconds, or when the entry unloads.
        """
        toast_id = new_toast_id()
        payload = rich_payload(
            toast_id,
            message,
            title=title,
            buttons=buttons,
            timeout=timeout,
            image=image,
        )
        pending = _Pending(
            buttons=frozenset(b.id for b in buttons),
            future=self._hass.loop.create_future(),
        )
        self._pending[toast_id] = pending

        @callback
        def deadline(_now: Any) -> None:
            pending.cancel_timer = None
            self._finish(ToastResult(toast_id, None, REASON_NO_ANSWER))

        pending.cancel_timer = async_call_later(
            self._hass, timeout + ANSWER_MARGIN, deadline
        )
        try:
            await mqtt.async_publish(self._hass, self._rich_topic, payload, 0, False)
        except BaseException:
            if pending.cancel_timer is not None:
                pending.cancel_timer()
            self._pending.pop(toast_id, None)
            pending.future.cancel()
            raise
        return pending.future

    @callback
    def _availability_received(self, msg: mqtt.ReceiveMessage) -> None:
        # Anything else than online/offline is ignored: unknown is not "offline". An
        # empty retained message (app removed or moved) makes it unknown again.
        online = parse_availability(_as_bytes(msg.payload))
        if online is None and msg.payload:
            return
        self.online = online

    @callback
    def _result_received(self, msg: mqtt.ReceiveMessage) -> None:
        parsed = parse_result(_as_bytes(msg.payload))
        if parsed is None:
            _LOGGER.debug("Ignoring an unreadable toast result on %s", msg.topic)
            return
        toast_id, button, reason = parsed
        pending = self._pending.get(toast_id)
        if pending is None:
            # Not ours (another Home Assistant on the broker), or late after no_answer.
            _LOGGER.debug("Ignoring a toast result for an unknown id on %s", msg.topic)
            return
        if reason == REASON_DUPLICATE:
            return
        if button is not None and (
            reason != REASON_CLICKED or button not in pending.buttons
        ):
            _LOGGER.debug(
                "Ignoring a toast result with a foreign button on %s", msg.topic
            )
            return
        self._finish(ToastResult(toast_id, button, reason))

    @callback
    def _finish(self, result: ToastResult) -> None:
        pending = self._pending.pop(result.id, None)
        if pending is None:
            return
        if pending.cancel_timer is not None:
            pending.cancel_timer()
        if not pending.future.done():
            pending.future.set_result(result)
        self._hass.bus.async_fire(
            EVENT_TOAST_RESULT,
            {"device_id": self._ha_device_id, **result.as_dict()},
        )


def _as_bytes(payload: str | bytes | bytearray) -> bytes:
    if isinstance(payload, str):
        return payload.encode("utf-8")
    return bytes(payload)
