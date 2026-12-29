"""Camera popup: a window with a large camera picture on the PC, and its answer (#101).

The app (capability `popup_image`, protocol 1) shows a popup for
`teamshalink/<id>/popup/show` and answers once on `teamshalink/<id>/popup/result` (not
retained):

- request: `{"id", "title"?, "image" (base64 PNG/JPEG), "timeout"? (5-120 s),
  "width"? (240-1600 logical px)}`, at most 1.5 MiB, the picture at most 1 MiB;
- answer: `{"id", "reason"}` with `clicked`, `timeout`, `replaced` (a newer popup took
  its place), `suppressed` (not shown or taken away: screen shared, PC locked, Focus,
  during a call if the user said so), `duplicate` or `invalid`.

With `popup_actions` the request may also hold `path` (the Home Assistant page a click on
the picture opens) and `buttons` (at most three of `{"id", "title", "confirm"?, "path"?}`);
the answer then holds `"button"` when one was chosen. Only a path is ever sent: the PC's
user sets the address it belongs to in the app, which opens nothing without it. An app
without the capability refuses these fields, so they are never sent to it.

A request over the app's pre-limit is dropped without an answer, so every popup has its
own deadline here: its timeout plus ANSWER_MARGIN. Then the answer is `no_answer`.
`duplicate` is ignored: the waiting popup answers for itself. Every popup ends in exactly
one answer, which is the action's response data and also the event
`teams_ha_link_popup_result`. A late answer after `no_answer` is dropped.

Trust: as with rich toasts, the picture and the answer are only as private and as
trustworthy as the broker's ACL (README, "Broker security").
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import json
import logging
import re
from typing import Any, Final

from homeassistant.components import mqtt
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, TOPIC_BASE
from .entities import parse_availability
from .toast import (
    MAX_TITLE,
    REASON_CLICKED,
    REASON_DUPLICATE,
    REASON_NO_ANSWER,
    _as_bytes,
    _encodable,
    new_toast_id,
    parse_result,
)

_LOGGER = logging.getLogger(__name__)

CAP_POPUP_IMAGE: Final = "popup_image"
CAP_POPUP_ACTIONS: Final = "popup_actions"
EVENT_POPUP_RESULT: Final = f"{DOMAIN}_popup_result"

# The app's limits (core/popup.rs in the app).
MAX_POPUP_PAYLOAD: Final = 1536 * 1024
MIN_TIMEOUT: Final = 5
MAX_TIMEOUT: Final = 120
DEFAULT_TIMEOUT: Final = 15
MIN_WIDTH: Final = 240
MAX_WIDTH: Final = 1600
DEFAULT_WIDTH: Final = 640

# The picture sent: the app shows it at `width` logical px, times the screen's scale
# (150 % makes 640 into 960 pixels), and enlarges a small picture at most twice. Twice the
# width covers a scale up to 200 %; 1920 px caps it at Full HD, which no popup within
# 90 % of a common screen needs more of. A 1920 px JPEG is usually 200-500 KiB; above
# IMAGE_BUDGET it is made smaller still, so the base64 text (4/3 of it, 1 MiB) stays
# within the app's 1 MiB picture and 1.5 MiB payload.
IMAGE_MAX_SIDE_CAP: Final = 1920
IMAGE_BUDGET: Final = 768 * 1024

# Seconds after the popup's own timeout before the answer is `no_answer`: the broker round
# trip, plus the app's work before the timeout starts (it starts once the popup is on the
# screen, engine.rs in the app): reading the picture (at most 10 s, then `suppressed`) and,
# during a call, a fresh look at Teams (at most 3 s).
ANSWER_MARGIN: Final = 20

# Waiting popups per PC. The app shows one at a time, so more only wait for `replaced`.
MAX_PENDING_POPUPS: Final = 10


# The paths the app opens (core/hapage.rs in the app): plain characters only, so a browser
# reads the address in one way, and none of the pages of Home Assistant known to hand out
# access or to prepare a change from a link: the OAuth pages, the API, the settings (import
# a blueprint, add an integration or a repository of apps; the developer tools are
# `config/tools`), their places in older versions, and the pages that install a repository.
MAX_PATH: Final = 256
_PATH_RE: Final = re.compile(
    r"(?P<steps>/[A-Za-z0-9._~/-]*)"
    r"(?:\?(?P<query>[A-Za-z0-9._~=&:,+/-]*))?"
    r"(?:#[A-Za-z0-9._~=&:,+/-]*)?"
)
_REFUSED_ROOTS: Final = frozenset(
    {"auth", "api", "config", "hassio", "developer-tools", "marketplace", "hacs"}
)
# The step of "My Home Assistant" links, at the root or inside a panel.
_MY_REDIRECT: Final = "_my_redirect"


def valid_path(path: str) -> bool:
    """Return whether the app opens this path below its Home Assistant address."""
    if len(path) > MAX_PATH or (match := _PATH_RE.fullmatch(path)) is None:
        return False
    steps = match["steps"].split("/")[1:]
    if steps[0].lower() in _REFUSED_ROOTS or {".", ".."} & set(steps):
        return False
    if _MY_REDIRECT in (step.lower() for step in steps):
        return False
    # No other address inside the query or the fragment (`next=https://...`).
    if "//" in path[len(match["steps"]) :]:
        return False
    # An empty step is only right at the end: `//` starts another host.
    return (
        "" not in steps[:-1] and "auth_callback" not in (match["query"] or "").lower()
    )


def image_max_side(width: int) -> int:
    """Return the longest side of the picture to send for a popup `width` px wide."""
    return min(2 * width, IMAGE_MAX_SIDE_CAP)


class PopupTooLargeError(ValueError):
    """The `popup/show` payload would be larger than the app accepts."""


@dataclass(frozen=True, slots=True)
class PopupButton:
    """One button: the id comes back in the answer, the title is shown."""

    id: str
    title: str
    # Needs a second click on the PC.
    confirm: bool = False
    # The Home Assistant page that opens with it.
    path: str | None = None

    def as_payload(self) -> dict[str, Any]:
        """Return the button as the app reads it."""
        data: dict[str, Any] = {"id": self.id, "title": _encodable(self.title)}
        if self.confirm:
            data["confirm"] = True
        if self.path is not None:
            data["path"] = self.path
        return data


@dataclass(frozen=True, slots=True)
class PopupResult:
    """The one answer to one popup."""

    id: str
    reason: str
    button: str | None = None
    # Only a popup with buttons says which one, also when that is none.
    with_button: bool = False

    def as_dict(self) -> dict[str, Any]:
        """Return the response data."""
        if self.with_button:
            return {"id": self.id, "button": self.button, "reason": self.reason}
        return {"id": self.id, "reason": self.reason}


def popup_payload(
    popup_id: str,
    *,
    title: str | None,
    image: bytes,
    timeout: int,
    width: int,
    path: str | None = None,
    buttons: list[PopupButton] | None = None,
) -> str:
    """Return the JSON for `popup/show`.

    The title is cut to what the app shows (it cleans it again); what UTF-8 cannot encode
    becomes `?`. `PopupTooLargeError` if the payload would be over MAX_POPUP_PAYLOAD.
    """
    data: dict[str, Any] = {"id": popup_id}
    if title:
        data["title"] = _encodable(" ".join(title.split())[:MAX_TITLE])
    data["image"] = base64.b64encode(image).decode("ascii")
    data["timeout"] = timeout
    data["width"] = width
    if path is not None:
        data["path"] = path
    if buttons:
        data["buttons"] = [button.as_payload() for button in buttons]
    payload = json.dumps(data, ensure_ascii=False)
    if len(payload.encode("utf-8")) > MAX_POPUP_PAYLOAD:
        raise PopupTooLargeError("popup payload too large")
    return payload


@dataclass(slots=True)
class _Pending:
    future: asyncio.Future[PopupResult]
    cancel_timer: CALLBACK_TYPE | None = None
    # The ids of its buttons: no other id is an answer.
    buttons: frozenset[str] = field(default_factory=frozenset)


class Popups:
    """The camera popups of one PC: sends them and matches each answer by its id."""

    def __init__(self, hass: HomeAssistant, device_id: str, ha_device_id: str) -> None:
        """Initialise; call `async_subscribe` before sending."""
        self._hass = hass
        self._ha_device_id = ha_device_id
        base = f"{TOPIC_BASE}/{device_id}"
        self._show_topic = f"{base}/popup/show"
        self._result_topic = f"{base}/popup/result"
        self._availability_topic = f"{base}/availability"
        self._pending: dict[str, _Pending] = {}
        # Set once the entry unloads: a call that was still fetching the snapshot must not
        # publish on a PC this integration no longer listens to.
        self._stopped = False
        # The app's retained availability: True online, False offline, None unknown.
        self.online: bool | None = None

    @property
    def pending_count(self) -> int:
        """Return how many popups wait for their answer."""
        return len(self._pending)

    async def async_subscribe(self) -> CALLBACK_TYPE:
        """Listen to `popup/result` and availability.

        The returned callback also ends every waiting popup with `no_answer`.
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
            for popup_id in list(self._pending):
                self._finish(popup_id, REASON_NO_ANSWER)

        return stop

    async def async_send(
        self,
        title: str | None,
        image: bytes,
        timeout: int,
        width: int,
        *,
        path: str | None = None,
        buttons: list[PopupButton] | None = None,
    ) -> asyncio.Future[PopupResult]:
        """Publish one popup and return the future of its one answer.

        The future always ends: with the app's answer, `no_answer` after the popup's
        timeout plus ANSWER_MARGIN seconds, or when the entry unloads. Raises a
        translated HomeAssistantError once the entry is unloaded, with too many waiting
        popups, or if the payload would be too large.
        """
        if self._stopped:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="pc_not_loaded"
            )
        if len(self._pending) >= MAX_PENDING_POPUPS:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="too_many_popups",
                translation_placeholders={"max": str(MAX_PENDING_POPUPS)},
            )
        popup_id = new_toast_id()
        try:
            payload = popup_payload(
                popup_id,
                title=title,
                image=image,
                timeout=timeout,
                width=width,
                path=path,
                buttons=buttons,
            )
        except PopupTooLargeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="popup_too_large"
            ) from err
        pending = _Pending(
            future=self._hass.loop.create_future(),
            buttons=frozenset(button.id for button in buttons or ()),
        )
        self._pending[popup_id] = pending

        @callback
        def deadline(_now: Any) -> None:
            pending.cancel_timer = None
            self._finish(popup_id, REASON_NO_ANSWER)

        pending.cancel_timer = async_call_later(
            self._hass, timeout + ANSWER_MARGIN, deadline
        )
        try:
            # QoS 0 and not retained, like a rich toast: a doorbell picture is for now
            # only, never to pop up after a broker reconnect.
            await mqtt.async_publish(self._hass, self._show_topic, payload, 0, False)
        except asyncio.CancelledError:
            # The caller was cancelled while the publish waited for the broker; the
            # message is most likely on its way, so its answer or the deadline ends it.
            raise
        except BaseException:
            # The publish failed (no broker, MQTT not loaded): there is no popup.
            if pending.cancel_timer is not None:
                pending.cancel_timer()
            self._pending.pop(popup_id, None)
            pending.future.cancel()
            raise
        return pending.future

    @callback
    def _availability_received(self, msg: mqtt.ReceiveMessage) -> None:
        # Anything else than online/offline is ignored; an empty retained message makes
        # it unknown again.
        online = parse_availability(_as_bytes(msg.payload))
        if online is None and msg.payload:
            return
        self.online = online

    @callback
    def _result_received(self, msg: mqtt.ReceiveMessage) -> None:
        parsed = parse_result(_as_bytes(msg.payload))
        if parsed is None:
            _LOGGER.debug("Ignoring an unreadable popup result on %s", msg.topic)
            return
        popup_id, button, reason = parsed
        pending = self._pending.get(popup_id)
        if pending is None:
            # Not ours (another Home Assistant on the broker), or late after no_answer.
            _LOGGER.debug("Ignoring a popup result for an unknown id on %s", msg.topic)
            return
        if reason == REASON_DUPLICATE:
            return
        if button is not None and (
            button not in pending.buttons or reason != REASON_CLICKED
        ):
            _LOGGER.debug("Ignoring a popup result with a wrong button")
            return
        self._finish(popup_id, reason, button)

    @callback
    def _finish(self, popup_id: str, reason: str, button: str | None = None) -> None:
        pending = self._pending.pop(popup_id, None)
        if pending is None:
            return
        result = PopupResult(
            popup_id, reason, button, with_button=bool(pending.buttons)
        )
        if pending.cancel_timer is not None:
            pending.cancel_timer()
        if not pending.future.done():
            pending.future.set_result(result)
        self._hass.bus.async_fire(
            EVENT_POPUP_RESULT, {"device_id": self._ha_device_id, **result.as_dict()}
        )
