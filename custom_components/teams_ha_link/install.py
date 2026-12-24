"""Install requests: the update entity asks the app to look for an update now (#94).

The app (protocol 2, capability `update_install`, only on its installed copy) takes a
request on `teamshalink/<id>/update/install` and answers on `teamshalink/<id>/update/result`
(not retained):

- request: `{"id"}` and nothing else. Home Assistant never sends a URL, file or version:
  the app asks GitHub itself and checks the download as it always does;
- answers: `{"id", "result", "reason", "version"}`. First `checking` when the app starts
  looking (another answer follows), then one final `result`: `up_to_date`, `waiting`
  (with `version`: the update installs at the next quiet moment on the PC), `asked` (with
  `version`: the Install/Later question is on the PC), `failed`, `disabled` (the app's
  Updates setting is "Do not check") or `refused` with a `reason`: `busy`, `rate_limited`,
  `not_available` or `version_refused`.

The app never installs because of a request: what follows depends on its own Updates
setting, which Home Assistant cannot change. A request has a deadline here: FIRST_ANSWER
seconds for the first answer, then FINAL_ANSWER seconds for the final one after
`checking` (the app downloads and verifies the exe in between). Then the request ends with
`no_answer`; a later final answer for it still updates the entity's `install_result`.

Trust: as with toasts, any client that may write `update/result` can answer in the app's
place, and any client that may write `update/install` can make the app look for an update
(README, "Broker security").
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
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
from .models import clean_version

_LOGGER = logging.getLogger(__name__)

CAP_UPDATE_INSTALL: Final = "update_install"

RESULT_CHECKING: Final = "checking"
RESULT_REFUSED: Final = "refused"
# The final answers that mean "done as far as Home Assistant goes": the update waits for a
# quiet moment, or the question is on the PC. Everything else is an error for the action.
SUCCESS: Final = frozenset({"waiting", "asked"})
STATUS_NO_ANSWER: Final = "no_answer"

# Seconds for the app's first answer (it answers at once), and for the final answer after
# `checking`: the check, the download of a ~13 MB exe and its verification.
FIRST_ANSWER: Final = 30
FINAL_ANSWER: Final = 600

MAX_RESULT_PAYLOAD: Final = 1024
# Words as the app sends them; a result or reason a newer app adds still arrives.
_WORD_RE: Final = re.compile(r"[a-z_]{1,32}")
_ID_RE: Final = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True, slots=True)
class InstallResult:
    """One answer of the app to one request."""

    id: str
    result: str
    reason: str | None = None
    version: str | None = None

    @property
    def status(self) -> str:
        """One word for the entity: the reason of a refusal, otherwise the result."""
        if self.result == RESULT_REFUSED and self.reason:
            return self.reason
        return self.result


def new_request_id() -> str:
    """Return a unique id (32 hex characters; the app allows 1-64 of `A-Za-z0-9_-`)."""
    return uuid.uuid4().hex


def install_payload(request_id: str) -> str:
    """Return the JSON for `update/install`: the id and nothing else."""
    return json.dumps({"id": request_id})


def parse_result(payload: bytes) -> InstallResult | None:
    """Return the answer on `update/result`, or None if it is not one."""
    if not payload or len(payload) > MAX_RESULT_PAYLOAD:
        return None
    try:
        data = json.loads(payload)
    except ValueError, RecursionError:
        return None
    if not isinstance(data, dict):
        return None
    request_id, result = data.get("id"), data.get("result")
    reason, version = data.get("reason"), data.get("version")
    if (
        not isinstance(request_id, str)
        or not _ID_RE.fullmatch(request_id)
        or not isinstance(result, str)
        or not _WORD_RE.fullmatch(result)
        or (
            reason is not None
            and not (isinstance(reason, str) and _WORD_RE.fullmatch(reason))
        )
    ):
        return None
    return InstallResult(request_id, result, reason, clean_version(version))


@dataclass(slots=True)
class _Pending:
    id: str
    future: asyncio.Future[InstallResult]
    cancel_timer: CALLBACK_TYPE | None = None
    # Set by the first `checking`: only that one gives FINAL_ANSWER, so a repeated
    # `checking` cannot keep the request waiting forever.
    checking: bool = False


class InstallRequests:
    """The install requests of one PC: at most one at a time."""

    def __init__(self, hass: HomeAssistant, device_id: str) -> None:
        """Initialise; call `async_subscribe` before requesting."""
        self._hass = hass
        base = f"{TOPIC_BASE}/{device_id}"
        self._install_topic = f"{base}/update/install"
        self._result_topic = f"{base}/update/result"
        self._pending: _Pending | None = None
        # The id of the last request: a final answer after its deadline still counts
        # for `status` (the app may have taken longer to download).
        self._last_id: str | None = None
        self._stopped = False
        self._listeners: list[Callable[[], None]] = []
        # What the app last answered, as one word (see InstallResult.status). None until
        # the first request.
        self.status: str | None = None

    @property
    def pending(self) -> bool:
        """Return True while a request waits for its final answer."""
        return self._pending is not None

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener` whenever `status` changes."""
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            self._listeners.remove(listener)

        return remove

    async def async_subscribe(self) -> CALLBACK_TYPE:
        """Listen to `update/result`; the returned callback ends a waiting request."""
        unsubscribe = await mqtt.async_subscribe(
            self._hass, self._result_topic, self._result_received, encoding=None
        )

        @callback
        def stop() -> None:
            self._stopped = True
            unsubscribe()
            if self._pending is not None:
                self._finish(InstallResult(self._pending.id, STATUS_NO_ANSWER))

        return stop

    async def async_request(self) -> InstallResult:
        """Send one request and return its final answer, or `no_answer`.

        Raises a translated HomeAssistantError once the entry is unloaded or while an
        earlier request still waits.
        """
        if self._stopped:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="pc_not_loaded"
            )
        if self._pending is not None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="update_install_pending"
            )
        request_id = new_request_id()
        pending = _Pending(id=request_id, future=self._hass.loop.create_future())
        self._pending = pending
        self._last_id = request_id
        self._set_deadline(pending, FIRST_ANSWER)
        try:
            # QoS 0 and not retained, as for toasts: a request is for now only, and the
            # app ignores retained requests anyway.
            await mqtt.async_publish(
                self._hass, self._install_topic, install_payload(request_id), 0, False
            )
        except asyncio.CancelledError:
            # Most likely on its way already: its answer or the deadline ends it.
            raise
        except BaseException:
            if pending.cancel_timer is not None:
                pending.cancel_timer()
            self._pending = None
            pending.future.cancel()
            raise
        return await pending.future

    @callback
    def _set_deadline(self, pending: _Pending, seconds: int) -> None:
        if pending.cancel_timer is not None:
            pending.cancel_timer()

        @callback
        def deadline(_now: Any) -> None:
            pending.cancel_timer = None
            self._finish(InstallResult(pending.id, STATUS_NO_ANSWER))

        pending.cancel_timer = async_call_later(self._hass, seconds, deadline)

    @callback
    def _result_received(self, msg: mqtt.ReceiveMessage) -> None:
        payload = msg.payload
        parsed = parse_result(
            payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        )
        if parsed is None:
            _LOGGER.debug("Ignoring an unreadable update result on %s", msg.topic)
            return
        pending = self._pending
        if pending is None or parsed.id != pending.id:
            if parsed.id == self._last_id and parsed.result != RESULT_CHECKING:
                # The final answer after our deadline: still what the app did.
                self._set_status(parsed)
            else:
                _LOGGER.debug("Ignoring an update result for another request")
            return
        if parsed.result == RESULT_CHECKING:
            if not pending.checking:
                pending.checking = True
                self._set_status(parsed)
                self._set_deadline(pending, FINAL_ANSWER)
            return
        self._finish(parsed)

    @callback
    def _finish(self, result: InstallResult) -> None:
        pending = self._pending
        if pending is None or pending.id != result.id:
            return
        self._pending = None
        if pending.cancel_timer is not None:
            pending.cancel_timer()
        if not pending.future.done():
            pending.future.set_result(result)
        self._set_status(result)

    @callback
    def _set_status(self, result: InstallResult) -> None:
        self.status = result.status
        for listener in list(self._listeners):
            listener()
