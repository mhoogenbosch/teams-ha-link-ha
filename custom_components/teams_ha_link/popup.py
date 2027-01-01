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

With `popup_refresh` the app takes newer pictures for the popup on the screen on
`teamshalink/<id>/popup/update`: `{"id", "image"}`, at most 384 KiB and 1920 px, without an
answer. `async_send(refresh=...)` then sends one about every second, one at a time, until
the popup has its answer, its deadline passes, the PC goes offline, a newer popup is sent
to it or the entry unloads.

With `popup_keep_open` a button may hold `keep_open`, and the request `keep_open_time`
(10-60 s): a click on it answers with `"open": true` and the popup stays that long. The
caller has its answer then, but the popup is not over: the pictures go on, and
`async_feedback` can tell the app on `teamshalink/<id>/popup/feedback` what came of it
(`{"id", "button", "ok", "text"?}`), until the app's last message (without `open`), the
deadline here, a newer popup or the end of the entry. A click on another button of that
popup is one more event; the last message is one only when it holds a button.

A click that was stuck on the network can arrive up to about a minute late, and must not open
a door by then. So every answer `clicked` of a newer app holds `elapsed_ms`: the time between
its getting the request and the click, on its own clock. The time here since the request was
sent, minus that, is what both were on their way (`click_problem`); above MAX_CLICK_DELAY the
answer is `too_late`, without a button. An app that does not send it works as before.

A request over the app's pre-limit is dropped without an answer, so every popup has its
own deadline here: its timeout plus ANSWER_MARGIN. Then the answer is `no_answer`.
`duplicate` is ignored: the waiting popup answers for itself. Every popup has exactly
one answer, which is the action's response data and also the event
`teams_ha_link_popup_result`. A late answer after `no_answer` is dropped.

Trust: as with rich toasts, the picture and the answer are only as private and as
trustworthy as the broker's ACL (README, "Broker security").
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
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
CAP_POPUP_REFRESH: Final = "popup_refresh"
CAP_POPUP_KEEP_OPEN: Final = "popup_keep_open"
EVENT_POPUP_RESULT: Final = f"{DOMAIN}_popup_result"

# The app's limits (core/popup.rs in the app).
MAX_POPUP_PAYLOAD: Final = 1536 * 1024
MIN_TIMEOUT: Final = 5
MAX_TIMEOUT: Final = 120
DEFAULT_TIMEOUT: Final = 15
MIN_WIDTH: Final = 240
MAX_WIDTH: Final = 1600
DEFAULT_WIDTH: Final = 640
# How long a popup stays after a click on a button with `keep_open`.
MIN_KEEP_OPEN_TIME: Final = 10
MAX_KEEP_OPEN_TIME: Final = 60
DEFAULT_KEEP_OPEN_TIME: Final = 20
# What the app shows of the text of a feedback.
MAX_FEEDBACK_TEXT: Final = 40

# The picture sent: the app shows it at `width` logical px, times the screen's scale
# (150 % makes 640 into 960 pixels), and enlarges a small picture at most twice. Twice the
# width covers a scale up to 200 %; 1920 px caps it at Full HD, which no popup within
# 90 % of a common screen needs more of. A 1920 px JPEG is usually 200-500 KiB; above
# IMAGE_BUDGET it is made smaller still, so the base64 text (4/3 of it, 1 MiB) stays
# within the app's 1 MiB picture and 1.5 MiB payload.
IMAGE_MAX_SIDE_CAP: Final = 1920
IMAGE_BUDGET: Final = 768 * 1024

# Newer pictures (`popup/update`): smaller than the first one, because one goes over the
# broker every second. 1280 px is sharp in a popup of 1280 screen pixels; a wider one gets a
# little softer. The app takes at most 384 KiB and 1920 px.
REFRESH_INTERVAL: Final = 1.0
# At least this long between two pictures, also when one took longer than the interval.
REFRESH_REST: Final = 0.2
REFRESH_MAX_SIDE: Final = 1280
REFRESH_BUDGET: Final = 192 * 1024
MAX_UPDATE_PAYLOAD: Final = 528 * 1024
# After this many failed pictures in a row the refresh stops; the last one stays.
REFRESH_MAX_FAILURES: Final = 5

# Seconds after the popup's own timeout before the answer is `no_answer`: the broker round
# trip, plus the app's work before the timeout starts (it starts once the popup is on the
# screen, engine.rs in the app): reading the picture (at most 10 s, then `suppressed`) and,
# during a call, a fresh look at Teams (at most 3 s).
ANSWER_MARGIN: Final = 20

# A click counts when it and its request were at most this many seconds on their way: well
# below the 15 seconds after which the app says that there was no answer. The app says so
# sooner in a popup that stays open for less than 20 seconds (5 before it closes): then
# CLICK_DELAY_SHARE of that wait.
MAX_CLICK_DELAY: Final = 10.0
NO_ANSWER_BEFORE_CLOSE: Final = 5
CLICK_DELAY_SHARE: Final = 2 / 3
# The app cannot have waited longer than this integration did, apart from two clocks that
# run at a slightly different speed.
CLOCK_TOLERANCE: Final = 1.0
# The click came too late (or nobody can tell): nothing may act on it.
REASON_TOO_LATE: Final = "too_late"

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


def refresh_max_side(width: int) -> int:
    """Return the longest side of a newer picture for a popup `width` px wide."""
    return min(image_max_side(width), REFRESH_MAX_SIDE)


def update_payload(popup_id: str, image: bytes) -> str:
    """Return the JSON for `popup/update`."""
    return json.dumps(
        {"id": popup_id, "image": base64.b64encode(image).decode("ascii")}
    )


def feedback_payload(
    popup_id: str, button: str, success: bool, text: str | None
) -> str:
    """Return the JSON for `popup/feedback`; the text on one line, cut to what is shown."""
    data: dict[str, Any] = {"id": popup_id, "button": button, "ok": success}
    if text := _encodable(" ".join((text or "").split())[:MAX_FEEDBACK_TEXT].rstrip()):
        data["text"] = text
    return json.dumps(data, ensure_ascii=False)


def stays_open(payload: bytes) -> bool:
    """Return whether a valid `popup/result` says that the popup is still open."""
    return json.loads(payload).get("open") is True


def click_problem(payload: bytes, waited: float, limit: float) -> str | None:
    """Return why the click in a valid `popup/result` may not count any more, or None.

    `waited`: the seconds since the request was sent. A click without `elapsed_ms` is from an
    app that does not know it, and counts. One that makes no sense does not: then nobody
    knows how old the click is.
    """
    data = json.loads(payload)
    if "elapsed_ms" not in data:
        return None
    elapsed = data["elapsed_ms"]
    if type(elapsed) is not int or elapsed < 0:
        return "its time is not a number of milliseconds"
    # Compared as whole numbers first: a huge one does not fit in a float.
    if elapsed > (waited + CLOCK_TOLERANCE) * 1000:
        return "its time is longer than the popup exists"
    delay = waited - elapsed / 1000
    if delay > limit:
        return f"it was {delay:.1f} s on its way, more than {limit:.1f} s"
    return None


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
    # Leaves the popup open, for an app with `popup_keep_open`.
    keep_open: bool = False

    def as_payload(self) -> dict[str, Any]:
        """Return the button as the app reads it."""
        data: dict[str, Any] = {"id": self.id, "title": _encodable(self.title)}
        if self.confirm:
            data["confirm"] = True
        if self.path is not None:
            data["path"] = self.path
        if self.keep_open:
            data["keep_open"] = True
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
    keep_open_time: int = DEFAULT_KEEP_OPEN_TIME,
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
        if any(button.keep_open for button in buttons):
            data["keep_open_time"] = keep_open_time
    payload = json.dumps(data, ensure_ascii=False)
    if len(payload.encode("utf-8")) > MAX_POPUP_PAYLOAD:
        raise PopupTooLargeError("popup payload too large")
    return payload


@dataclass(slots=True)
class _Pending:
    future: asyncio.Future[PopupResult]
    # When the request was sent, on the clock of the event loop.
    sent: float
    cancel_timer: CALLBACK_TYPE | None = None
    # The ids of its buttons: no other id is an answer.
    buttons: frozenset[str] = field(default_factory=frozenset)
    # Sends newer pictures while the popup is open.
    refresh: asyncio.Task[None] | None = None
    # The buttons that leave it open, how long, and which of them were clicked, in order.
    keep_open: frozenset[str] = field(default_factory=frozenset)
    keep_open_time: int = DEFAULT_KEEP_OPEN_TIME
    kept: list[str] = field(default_factory=list)
    # Those that were clicked too late: they count as little as a repeated click.
    too_late: set[str] = field(default_factory=set)

    @property
    def answered(self) -> bool:
        """Return whether a click gave the answer while the popup stayed open."""
        return bool(self.kept or self.too_late)

    def max_click_delay(self, *, still_open: bool) -> float:
        """Return how many seconds a click may be on its way."""
        if not still_open:
            return MAX_CLICK_DELAY
        wait = self.keep_open_time - NO_ANSWER_BEFORE_CLOSE
        return min(MAX_CLICK_DELAY, wait * CLICK_DELAY_SHARE)

    def stop_refresh(self) -> None:
        """Send no more pictures."""
        if self.refresh is not None:
            self.refresh.cancel()
            self.refresh = None


def _refused(
    pending: _Pending, button: str | None, reason: str, *, still_open: bool
) -> str | None:
    """Return why this result cannot be about the popup, or None if it can."""
    if button is not None and (
        button not in pending.buttons or reason != REASON_CLICKED
    ):
        return "a wrong button"
    if button is not None and (button in pending.kept or button in pending.too_late):
        # Such a button counts once: a repeat never runs anything again.
        return "a second click on a button"
    if still_open and (button is None or button not in pending.keep_open):
        return "this popup does not stay open"
    return None


class Popups:
    """The camera popups of one PC: sends them and matches each answer by its id."""

    def __init__(self, hass: HomeAssistant, device_id: str, ha_device_id: str) -> None:
        """Initialise; call `async_subscribe` before sending."""
        self._hass = hass
        self._ha_device_id = ha_device_id
        base = f"{TOPIC_BASE}/{device_id}"
        self._show_topic = f"{base}/popup/show"
        self._update_topic = f"{base}/popup/update"
        self._feedback_topic = f"{base}/popup/feedback"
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
        """Return how many popups wait for their answer, or are still open after it."""
        return len(self._pending)

    async def async_subscribe(self) -> CALLBACK_TYPE:
        """Listen to `popup/result` and availability.

        The returned callback also ends every waiting popup with `no_answer`, and stops the
        pictures of one that is still open after its answer.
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
        keep_open_time: int = DEFAULT_KEEP_OPEN_TIME,
        refresh: Callable[[], Awaitable[bytes]] | None = None,
    ) -> asyncio.Future[PopupResult]:
        """Publish one popup and return the future of its one answer.

        `refresh` returns a newer picture; with it the popup gets one about every second
        until it ends. Only for an app with `popup_refresh`.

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
                keep_open_time=keep_open_time,
            )
        except PopupTooLargeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="popup_too_large"
            ) from err
        pending = _Pending(
            future=self._hass.loop.create_future(),
            sent=self._hass.loop.time(),
            buttons=frozenset(button.id for button in buttons or ()),
            keep_open=frozenset(b.id for b in buttons or () if b.keep_open),
            keep_open_time=keep_open_time,
        )
        self._pending[popup_id] = pending
        self._set_deadline(popup_id, pending, timeout)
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
        # Nothing to do when it ended, or a newer popup came, while the publish waited.
        if next(reversed(self._pending), None) != popup_id:
            return pending.future
        # The app shows one popup at a time: this one takes the place of the older ones. Only
        # now, so a popup that cannot be sent does not stop the pictures of the open one.
        self._stop_refreshing()
        if refresh is not None and self.online is not False:
            pending.refresh = self._hass.async_create_background_task(
                self._async_refresh(popup_id, image, refresh),
                f"{DOMAIN} popup refresh",
            )
        return pending.future

    @callback
    def _set_deadline(self, popup_id: str, pending: _Pending, seconds: int) -> None:
        """End the popup here ANSWER_MARGIN after `seconds`, in place of an earlier time."""
        if pending.cancel_timer is not None:
            pending.cancel_timer()

        @callback
        def deadline(_now: Any) -> None:
            pending.cancel_timer = None
            self._finish(popup_id, REASON_NO_ANSWER)

        pending.cancel_timer = async_call_later(
            self._hass, seconds + ANSWER_MARGIN, deadline
        )

    async def async_feedback(
        self, popup_id: str, button: str | None, success: bool, text: str | None
    ) -> bool:
        """Tell the app what came of a clicked button that left its popup open.

        Without `button`: the first one that was clicked, which is the one in the answer.
        Returns False, and sends nothing, when there is no such button in an open popup:
        then the popup closed meanwhile, or the app does not leave popups open. The app
        itself drops what it does not wait for.
        """
        pending = self._pending.get(popup_id)
        if pending is None or not pending.kept or self.online is False:
            return False
        if button is None:
            button = pending.kept[0]
        elif button not in pending.kept:
            return False
        if not mqtt.is_connected(self._hass):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="mqtt_not_connected"
            )
        await self._async_publish_feedback(popup_id, button, success, text)
        return True

    async def _async_publish_feedback(
        self, popup_id: str, button: str, success: bool, text: str | None
    ) -> None:
        # QoS 1: the app takes only the first one, so a repeat does no harm. Not retained:
        # an old result must never say something about a door.
        await mqtt.async_publish(
            self._hass,
            self._feedback_topic,
            feedback_payload(popup_id, button, success, text),
            1,
            False,
        )

    @callback
    def _stop_refreshing(self) -> None:
        for pending in self._pending.values():
            pending.stop_refresh()

    async def _async_refresh(
        self, popup_id: str, last: bytes, refresh: Callable[[], Awaitable[bytes]]
    ) -> None:
        """Send newer pictures for one popup, one at a time, until it is cancelled.

        The next picture is only asked for after the previous one is sent, so a slow
        camera or broker gives fewer pictures and never a queue. The answer's deadline
        cancels it at the latest.
        """
        loop = self._hass.loop
        failures = 0
        started = loop.time()
        while failures < REFRESH_MAX_FAILURES:
            await asyncio.sleep(
                max(started + REFRESH_INTERVAL - loop.time(), REFRESH_REST)
            )
            started = loop.time()
            try:
                image = await refresh()
                payload = update_payload(popup_id, image)
                if len(payload) > MAX_UPDATE_PAYLOAD:
                    raise HomeAssistantError("popup picture too large")
                if image != last:
                    await mqtt.async_publish(
                        self._hass, self._update_topic, payload, 0, False
                    )
            except HomeAssistantError as err:
                # The popup keeps its last good picture.
                failures += 1
                _LOGGER.debug("No newer picture for a popup: %s", err)
                continue
            failures = 0
            last = image
        _LOGGER.debug("Stopped the pictures of a popup after %s failures", failures)

    @callback
    def _availability_received(self, msg: mqtt.ReceiveMessage) -> None:
        # Anything else than online/offline is ignored; an empty retained message makes
        # it unknown again.
        online = parse_availability(_as_bytes(msg.payload))
        if online is None and msg.payload:
            return
        self.online = online
        if online is False:
            self._stop_refreshing()

    @callback
    def _result_received(self, msg: mqtt.ReceiveMessage) -> None:
        if msg.retain:
            # Never one of the app: it is about a popup of long ago.
            _LOGGER.debug("Ignoring a retained popup result on %s", msg.topic)
            return
        payload = _as_bytes(msg.payload)
        parsed = parse_result(payload)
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
        still_open = stays_open(payload)
        if why := _refused(pending, button, reason, still_open=still_open):
            _LOGGER.debug("Ignoring a popup result: %s", why)
            return
        if reason == REASON_CLICKED and (
            problem := click_problem(
                payload,
                self._hass.loop.time() - pending.sent,
                pending.max_click_delay(still_open=still_open),
            )
        ):
            _LOGGER.warning("A click in a camera popup does not count: %s", problem)
            self._click_too_late(popup_id, pending, button if still_open else None)
        elif still_open and button is not None:
            pending.kept.append(button)
            self._set_deadline(popup_id, pending, pending.keep_open_time)
            self._answer(popup_id, pending, reason, button)
        else:
            self._finish(popup_id, reason, button)

    @callback
    def _click_too_late(
        self, popup_id: str, pending: _Pending, button: str | None
    ) -> None:
        """Answer `too_late`; with `button` the popup is still open and says so there."""
        if button is None:
            self._finish(popup_id, REASON_TOO_LATE)
            return
        first = not pending.answered
        pending.too_late.add(button)
        self._set_deadline(popup_id, pending, pending.keep_open_time)
        if first:
            self._answer(popup_id, pending, REASON_TOO_LATE, None)
        # Nothing was done with it here, so this is true. Without a text the app uses its own
        # word, in its own language.
        self._hass.async_create_task(
            self._async_tell_failed(popup_id, button), f"{DOMAIN} popup too late"
        )

    async def _async_tell_failed(self, popup_id: str, button: str) -> None:
        try:
            await self._async_publish_feedback(popup_id, button, False, None)
        except HomeAssistantError as err:
            # The app then says by itself that there was no answer.
            _LOGGER.debug("Could not tell the app that a click was too late: %s", err)

    @callback
    def _finish(self, popup_id: str, reason: str, button: str | None = None) -> None:
        """End a popup: with its one answer, or silently when it has that already."""
        pending = self._pending.pop(popup_id, None)
        if pending is None:
            return
        pending.stop_refresh()
        if pending.cancel_timer is not None:
            pending.cancel_timer()
        if not pending.answered or button is not None:
            self._answer(popup_id, pending, reason, button)

    @callback
    def _answer(
        self, popup_id: str, pending: _Pending, reason: str, button: str | None
    ) -> None:
        """Give the answer to the caller (the first one) and as an event."""
        result = PopupResult(
            popup_id, reason, button, with_button=bool(pending.buttons)
        )
        if not pending.future.done():
            pending.future.set_result(result)
        self._hass.bus.async_fire(
            EVENT_POPUP_RESULT, {"device_id": self._ha_device_id, **result.as_dict()}
        )
