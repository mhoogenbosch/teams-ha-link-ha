"""Rich toasts: a toast with a camera image and buttons, and its answer (#12).

The app (protocol 2, capability `toast_rich`) shows a toast for `teamshalink/<id>/toast/rich`
and answers once on `teamshalink/<id>/toast/result` (not retained):

- request: `{"id", "title"?, "message", "image"? (base64 PNG/JPEG), "buttons"?
  (at most 3 x {"id", "title"}), "timeout"? (5-300 s)}`, at most 512 KiB;
- answer: `{"id", "button", "reason"}` with `clicked`, `dismissed`, `timeout`,
  `suppressed`, `duplicate` or `invalid`. `suppressed` also covers a toast the app held
  back while the screen was shared (app #3): dropped, or no longer current afterwards.

A request over the app's pre-limit (10, then one per second) is dropped without any
answer, so every toast has its own deadline here: the toast's timeout plus a margin (15 s,
45 s with a picture). Then the answer is `no_answer`. `duplicate` is ignored: the waiting toast answers for itself.

A click of a newer app also holds `elapsed_ms`; one that was more than MAX_CLICK_DELAY on its
way is answered `too_late`, without a button (click.py).

Every toast ends in exactly one answer, which is the action's response data and also the
event `teams_ha_link_toast_result`. A late answer after `no_answer` is dropped.

Trust: the answer is only as trustworthy as the broker. Any client that can read
`toast/rich` sees the id (and the picture) and, if it may write `toast/result`, can answer
in its place. Nothing in the payload can prevent that; only the broker's ACL can (README,
"Broker security").
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from functools import partial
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

from . import click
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

# Larger snapshots are refused before Pillow decodes them (a decompression bomb would
# otherwise allocate a huge buffer). A baseline JPEG may be larger: draft() lets its
# decoder scale down while decoding, and 40 MP is above any camera snapshot (8K is 33 MP).
# Other formats and progressive JPEGs (draft() does not help there) are decoded at full
# size: a 16 MP PNG or WebP took 270-340 MiB at its peak, so they get 9 MP (4K is
# 8.3 MP). Pictures are also shrunk one at a time (see async_camera_snapshot).
IMAGE_MAX_PIXELS_JPEG: Final = 40_000_000
IMAGE_MAX_PIXELS: Final = 9_000_000
# Only the formats a camera snapshot comes in; Pillow tries no other decoders.
IMAGE_FORMATS: Final = ("JPEG", "PNG", "WEBP", "GIF", "BMP")

# The image: the app scales to at most 768 px anyway and accepts at most 384 KiB decoded.
# A 768 px JPEG is usually 50-150 KiB; above IMAGE_BUDGET it is made smaller still, so the
# base64 text (4/3 of it) stays far below the payload limit.
IMAGE_MAX_SIDE: Final = 768
IMAGE_BUDGET: Final = 256 * 1024
IMAGE_QUALITIES: Final = (80, 65, 50)
IMAGE_MIN_SIDE: Final = 160

# Waiting toasts per PC. More is no real use (the app shows at most 5 at once) and would
# only keep futures, timers and payloads in memory.
MAX_PENDING_TOASTS: Final = 20

# Seconds after the toast's own timeout before the answer is `no_answer`: the broker round
# trip. With a picture also the app's image check: pictures are checked one at a time, a
# check may take up to 30 s (then `suppressed`), and the toast's own timeout only starts
# once it is shown (engine.rs in the app). So a toast with a picture gets 45 s. That
# covers one toast with a picture: a second one queued behind it in the app could only
# exceed it if the first check hangs (normally milliseconds), and then ends `no_answer`.
ANSWER_MARGIN: Final = 15
ANSWER_MARGIN_IMAGE: Final = 45


class ToastTooLargeError(ValueError):
    """The `toast/rich` payload would be larger than the app accepts."""


_SHRINK_LOCK: Final = f"{DOMAIN}_shrink_lock"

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

    Title, message and button titles are cut to what the app shows (it cleans them
    again); what UTF-8 cannot encode becomes `?`. The caller keeps the image within
    IMAGE_BUDGET, so the payload stays far below MAX_RICH_PAYLOAD; `ToastTooLargeError`
    if it does not.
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
        data["buttons"] = [
            {"id": b.id, "title": _encodable(b.title[:MAX_BUTTON_TITLE])}
            for b in buttons
        ]
    data["timeout"] = timeout
    payload = json.dumps(data, ensure_ascii=False)
    if len(payload.encode("utf-8")) > MAX_RICH_PAYLOAD:
        raise ToastTooLargeError("toast payload too large")
    return payload


def shrink_image(
    raw: bytes, *, max_side: int = IMAGE_MAX_SIDE, budget: int = IMAGE_BUDGET
) -> bytes:
    """Return the image as a JPEG of at most `max_side` px and `budget` bytes.

    The defaults are the toast's; the camera popup (#101) asks for a larger picture.

    Blocking (Pillow): run it in the executor. Raises `ValueError` for a picture above
    IMAGE_MAX_PIXELS and if even the smallest size does not fit; anything Pillow raises
    for a broken file is passed on (the caller catches every exception). The EXIF
    orientation is applied, and transparency is put on white.
    """
    # Pillow is a dependency of Home Assistant core itself.
    from PIL import Image, ImageOps  # noqa: PLC0415

    with Image.open(io.BytesIO(raw), formats=IMAGE_FORMATS) as img:
        # Only the header is read so far: refuse a huge picture before any decoding.
        width, height = img.size
        # A JPEG with the MP extension opens as "MPO", also with formats=("JPEG",); it
        # is a JPEG subclass, so draft() scales it down while decoding too. Not for a
        # progressive JPEG: that is decoded at full size.
        is_jpeg = img.format in ("JPEG", "MPO")
        progressive = bool(img.info.get("progressive") or img.info.get("progression"))
        scales = is_jpeg and not progressive
        limit = IMAGE_MAX_PIXELS_JPEG if scales else IMAGE_MAX_PIXELS
        if width * height > limit:
            raise ValueError(f"image too large: {width} x {height}")
        # JPEG: let the decoder scale down already (much faster for 4K snapshots).
        img.draft("RGB", (max_side, max_side))
        picture = ImageOps.exif_transpose(img)
        if picture.mode in ("RGBA", "LA", "PA") or (
            picture.mode == "P" and "transparency" in picture.info
        ):
            rgba = picture.convert("RGBA")
            picture = Image.new("RGB", rgba.size, "white")
            picture.paste(rgba, mask=rgba.getchannel("A"))
        else:
            picture = picture.convert("RGB")

    side = max_side
    while side >= IMAGE_MIN_SIDE:
        scaled = picture.copy()
        scaled.thumbnail((side, side), Image.Resampling.LANCZOS)
        for quality in IMAGE_QUALITIES:
            out = io.BytesIO()
            scaled.save(out, format="JPEG", quality=quality, optimize=True)
            if out.tell() <= budget:
                return out.getvalue()
        side = side * 3 // 4
    raise ValueError("image does not fit the budget")


async def async_camera_snapshot(
    hass: HomeAssistant,
    entity_id: str,
    *,
    max_side: int = IMAGE_MAX_SIDE,
    budget: int = IMAGE_BUDGET,
) -> bytes:
    """Return a camera's snapshot, shrunk for the toast (or with `max_side`/`budget`).

    Raises HomeAssistantError if the camera gives no image or one that cannot be used,
    whatever went wrong: a camera integration may raise anything (aiohttp.ClientError,
    ConnectionError, ...), and every failure means "no picture", never a failed action.
    A cancel is passed on.
    """
    try:
        # Imported here: the camera integration is only needed for a toast with a picture.
        from homeassistant.components import camera  # noqa: PLC0415

        image = await camera.async_get_image(hass, entity_id)
    except Exception as err:
        raise HomeAssistantError(f"no image from the camera: {err!r}") from err
    # One picture at a time: decoding a large snapshot can take a few hundred MiB.
    lock: asyncio.Lock = hass.data.setdefault(_SHRINK_LOCK, asyncio.Lock())
    try:
        async with lock:
            return await hass.async_add_executor_job(
                partial(shrink_image, image.content, max_side=max_side, budget=budget)
            )
    except Exception as err:
        # Pillow raises many kinds for a broken file (OSError, SyntaxError, struct.error,
        # EOFError, ...): every one means "no usable picture", never a failed action.
        raise HomeAssistantError(f"unusable image: {err!r}") from err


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
    # `click.now()` when the request was sent.
    sent: float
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
        # Set once the entry unloads: a call that was still fetching the snapshot must not
        # publish on a PC this integration no longer listens to.
        self._stopped = False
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
            self._stopped = True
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
        timeout plus ANSWER_MARGIN (ANSWER_MARGIN_IMAGE with a picture) seconds, or when
        the entry unloads. Raises a translated HomeAssistantError once the entry is
        unloaded or if the payload would be too large.
        """
        if self._stopped:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="pc_not_loaded"
            )
        if len(self._pending) >= MAX_PENDING_TOASTS:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="too_many_toasts",
                translation_placeholders={"max": str(MAX_PENDING_TOASTS)},
            )
        toast_id = new_toast_id()
        try:
            payload = rich_payload(
                toast_id,
                message,
                title=title,
                buttons=buttons,
                timeout=timeout,
                image=image,
            )
        except ToastTooLargeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="toast_too_large"
            ) from err
        pending = _Pending(
            buttons=frozenset(b.id for b in buttons),
            future=self._hass.loop.create_future(),
            sent=click.now(),
        )
        self._pending[toast_id] = pending

        @callback
        def deadline(_now: Any) -> None:
            pending.cancel_timer = None
            self._finish(ToastResult(toast_id, None, REASON_NO_ANSWER))

        margin = ANSWER_MARGIN if image is None else ANSWER_MARGIN_IMAGE
        pending.cancel_timer = async_call_later(self._hass, timeout + margin, deadline)
        try:
            # QoS 0 and not retained: a toast is for now only. With QoS 1 the MQTT client
            # queues the message while the broker is away and Home Assistant reports the
            # publish as failed, so the toast would be forgotten here and still pop up,
            # with an old picture, after the reconnect.
            await mqtt.async_publish(self._hass, self._rich_topic, payload, 0, False)
        except asyncio.CancelledError:
            # The caller was cancelled (a stopped script) while the publish waited for the
            # broker. The MQTT client hands the message over before it waits, so the toast
            # is most likely on its way: it stays, and its answer or the deadline still
            # ends it with one event (#12, review L4).
            raise
        except BaseException:
            # The publish failed (no broker, MQTT not loaded): there is no toast.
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
        if msg.retain:
            # Never one of the app: it is about a toast of long ago.
            _LOGGER.debug("Ignoring a retained toast result on %s", msg.topic)
            return
        payload = _as_bytes(msg.payload)
        parsed = parse_result(payload)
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
        if reason == REASON_CLICKED and (
            problem := click.click_problem(payload, pending.sent)
        ):
            _LOGGER.warning("A click on a toast does not count: %s", problem)
            button, reason = None, click.REASON_TOO_LATE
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
