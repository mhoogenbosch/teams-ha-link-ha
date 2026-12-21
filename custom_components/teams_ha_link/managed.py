"""Managed settings of the app: the client for `settings/state`, `set` and `result` (#23).

The app (protocol 2 part 3, capabilities `managed_settings` and `ha_discovery_setting`)
lets Home Assistant change exactly one setting, `ha_discovery`, and only after the user
allows it on the PC. See docs/PROTOCOL-2-PROPOSAL.md, section 3, "As built":

- `settings/state` (retained): `{"revision", "remote_allowed", "ha_discovery"}`.
- `settings/set`: `{"revision": n, "changes": {"ha_discovery": false}}`.
- `settings/result`: `{"revision", "ok", "errors"}`. A valid request first gets
  `request: pending`, then `ok: true` after Allow or `request: declined`. Other reasons:
  `request: busy` (another question is open, no later answer), `request: remote_disabled`,
  `request: invalid`, `revision: stale`, `changes: empty|invalid`, `<field>:
  invalid|not_allowed`.

This integration only asks after a click of the user in a repair, never on its own, and it
never turns `ha_discovery` back off by itself. After `ok: true` it acts only once
`settings/state` shows the new value.

Correlation: a result carries no request id. Before `pending`, the first readable result is
taken as the answer to this request. That window cannot be closed by the protocol: a
result of another client's request that arrives in it (for example a second Home Assistant
on the same broker) is taken as ours. After `pending`, only answers this request can still
get are accepted: `ok: true`, `request: declined`, `request: remote_disabled` (the user
turned remote management off meanwhile) and `revision: stale` with a newer revision than
ours (the setting was changed in the app's window meanwhile). `busy`, `invalid`, `not_allowed` and `changes: ...` then
belong to another request and are ignored.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
import json
import logging
from typing import Any, Final

from homeassistant.components import mqtt
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import TOPIC_BASE

_LOGGER = logging.getLogger(__name__)

CAP_MANAGED_SETTINGS: Final = "managed_settings"
CAP_HA_DISCOVERY_SETTING: Final = "ha_discovery_setting"
KEY_HA_DISCOVERY: Final = "ha_discovery"

# The app's state payload is about 60 bytes; its result names at most a few fields.
MAX_STATE_PAYLOAD: Final = 1024
MAX_RESULT_PAYLOAD: Final = 4096
MAX_RESULT_ERRORS: Final = 16
MAX_REVISION: Final = 2**64 - 1

# Seconds to wait for the app's first answer (`pending`, or a refusal at once).
FIRST_ANSWER_TIMEOUT: Final = 10.0
# Seconds to wait for the final answer after `pending`: the question on the PC waits
# about 25 s, plus margin for the broker.
FINAL_ANSWER_TIMEOUT: Final = 40.0
# Seconds to wait for `settings/state` to show the change after `ok: true`, or a newer
# revision after `stale`.
STATE_TIMEOUT: Final = 10.0
# After `busy`, how long an open question on the PC can last at most.
BUSY_HOLD: Final = FINAL_ANSWER_TIMEOUT
# After `declined`, seconds in which a new click is answered `declined` here, without
# asking the app: quick repeated clicks would hit its rate limit and get no answer.
DECLINED_HOLD: Final = 10.0
# After `declined`, seconds to wait for a state with `remote_allowed: false`: that is
# "Don't ask again" on the PC, not a plain refusal.
DONT_ASK_WAIT: Final = 2.0


class Outcome(StrEnum):
    """The end of one request, as shown to the user."""

    OK = "ok"
    # No `settings/state` seen: the app is offline or never published it.
    NO_STATE = "no_state"
    # No answer in time: the app or the broker is gone.
    NO_ANSWER = "no_answer"
    # Home Assistant could not publish: no broker, or MQTT is not loaded.
    NOT_CONNECTED = "not_connected"
    REMOTE_DISABLED = "remote_disabled"
    # "Don't ask again" on the PC: declined, and remote management turned off.
    REMOTE_TURNED_OFF = "remote_turned_off"
    BUSY = "busy"
    DECLINED = "declined"
    STALE = "stale"
    NOT_ALLOWED = "not_allowed"
    INVALID = "invalid"
    # `ok: true`, but the state did not show the new value in time.
    NOT_APPLIED = "not_applied"
    # Migration (#23): the entities were not moved (yet); it is tried again by itself.
    MIGRATION_INCOMPLETE = "migration_incomplete"


@dataclass(frozen=True, slots=True)
class SettingsState:
    """The app's retained `settings/state`."""

    revision: int
    remote_allowed: bool
    ha_discovery: bool


@dataclass(frozen=True, slots=True)
class SettingsResult:
    """One `settings/result` message."""

    revision: int
    ok: bool
    errors: dict[str, str]

    @property
    def is_pending(self) -> bool:
        """Return True for the first answer to a valid request."""
        return not self.ok and self.errors == {"request": "pending"}


def supports_managed_discovery(features: tuple[str, ...] | list[str]) -> bool:
    """Return True if the app can turn its MQTT discovery off on request."""
    return CAP_MANAGED_SETTINGS in features and CAP_HA_DISCOVERY_SETTING in features


def _load_object(payload: bytes, limit: int) -> dict[str, Any] | None:
    if not payload or len(payload) > limit:
        return None
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _revision(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= MAX_REVISION else None


def parse_settings_state(payload: bytes) -> SettingsState | None:
    """Return the state, or None for anything else (unknown is not "no").

    Keys a newer app adds are ignored; the three known ones must have their exact type.
    """
    data = _load_object(payload, MAX_STATE_PAYLOAD)
    if data is None:
        return None
    revision = _revision(data.get("revision"))
    remote_allowed = data.get("remote_allowed")
    ha_discovery = data.get(KEY_HA_DISCOVERY)
    if (
        revision is None
        or not isinstance(remote_allowed, bool)
        or not isinstance(ha_discovery, bool)
    ):
        return None
    return SettingsState(revision, remote_allowed, ha_discovery)


def parse_settings_result(payload: bytes) -> SettingsResult | None:
    """Return the result, or None if it is not exactly one."""
    data = _load_object(payload, MAX_RESULT_PAYLOAD)
    if data is None:
        return None
    revision = _revision(data.get("revision"))
    ok = data.get("ok")
    errors = data.get("errors")
    if revision is None or not isinstance(ok, bool) or not isinstance(errors, dict):
        return None
    if len(errors) > MAX_RESULT_ERRORS or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in errors.items()
    ):
        return None
    if ok == bool(errors):
        # `ok` is exactly "no errors" in the app; anything else is not a real result.
        return None
    return SettingsResult(revision, ok, dict(errors))


def outcome_of(errors: dict[str, str]) -> Outcome:
    """Return the outcome of a refused request, the whole-request reason first."""
    request = errors.get("request")
    if request in ("busy", "declined", "remote_disabled"):
        return Outcome(request)
    if errors.get("revision") == "stale":
        return Outcome.STALE
    if "not_allowed" in errors.values():
        return Outcome.NOT_ALLOWED
    return Outcome.INVALID


def _answers_after_pending(result: SettingsResult, revision: int) -> bool:
    """Return True if `result` can be the final answer to our pending request.

    `stale` counts only with a newer revision than ours: the setting was changed in the
    app's window meanwhile. A `stale` at our own revision answers another request.
    """
    if result.ok or result.errors in (
        {"request": "declined"},
        {"request": "remote_disabled"},
    ):
        return True
    return result.errors == {"revision": "stale"} and result.revision > revision


def settings_topic(device_id: str, name: str) -> str:
    """Return `teamshalink/<id>/settings/<name>`."""
    return f"{TOPIC_BASE}/{device_id}/settings/{name}"


class ManagedSettings:
    """The managed-settings client of one PC.

    Holds the last `settings/state`, and asks for `ha_discovery` changes one at a time.
    """

    def __init__(self, hass: HomeAssistant, device_id: str) -> None:
        """Initialise the client; call `async_subscribe` to start listening."""
        self.hass = hass
        self.device_id = device_id
        self.state: SettingsState | None = None
        self._listeners: list[Callable[[], None]] = []
        self._lock = asyncio.Lock()
        self._results: asyncio.Queue[SettingsResult] | None = None
        self._state_waiters: list[
            tuple[Callable[[SettingsState], bool], asyncio.Future[None]]
        ] = []
        # Loop time until which a question on the PC may still be open after `busy`.
        self._busy_until: float | None = None
        # Loop time until which a new click is answered `declined` here (DECLINED_HOLD).
        self._declined_until: float | None = None

    async def async_subscribe(self) -> CALLBACK_TYPE:
        """Subscribe to `settings/state` and `settings/result`; return the remover."""
        removers = [
            await mqtt.async_subscribe(
                self.hass,
                settings_topic(self.device_id, "state"),
                self._state_received,
                qos=1,
                encoding=None,
            ),
            await mqtt.async_subscribe(
                self.hass,
                settings_topic(self.device_id, "result"),
                self._result_received,
                qos=1,
                encoding=None,
            ),
        ]

        @callback
        def remove() -> None:
            for remover in removers:
                remover()

        return remove

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener` when the state changes; return the remover."""
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    @property
    def asking(self) -> bool:
        """Return True while a request is running."""
        return self._lock.locked()

    @callback
    def _state_received(self, msg: mqtt.ReceiveMessage) -> None:
        payload = msg.payload
        if not payload:
            # Cleared (Remove app data): nothing is known any more.
            state = None
        else:
            state = parse_settings_state(bytes(payload))
            if state is None:
                _LOGGER.debug("Ignoring an unreadable settings state on %s", msg.topic)
                return
        if state == self.state:
            return
        self.state = state
        # A change of the state ends any open question on the PC.
        self._busy_until = None
        if state is not None:
            for predicate, future in self._state_waiters:
                if not future.done() and predicate(state):
                    future.set_result(None)
        for listener in list(self._listeners):
            listener()

    @callback
    def _result_received(self, msg: mqtt.ReceiveMessage) -> None:
        if msg.retain:
            # The app never retains a result; an old retained one answers nothing.
            return
        result = parse_settings_result(bytes(msg.payload))
        if result is None:
            _LOGGER.debug("Ignoring an unreadable settings result on %s", msg.topic)
            return
        if self._results is not None:
            self._results.put_nowait(result)
        elif not result.is_pending and outcome_of(result.errors) is not Outcome.BUSY:
            # A final answer to some request: the open question is over.
            self._busy_until = None

    async def async_request_discovery_off(self) -> Outcome:
        """Ask the app to turn its MQTT discovery off; the user confirms it on the PC.

        Only call this after a click of the user. There is deliberately no way to ask
        for another value here: the integration never turns the app's discovery off or
        on by itself. `stale` is retried once with the newer revision; every other
        refusal is returned as it is.
        """
        if self._lock.locked():
            return Outcome.BUSY
        async with self._lock:
            return await self._async_request(False)

    async def async_request_discovery_on_for_removal(self) -> Outcome:
        """Ask the app to turn its MQTT discovery back on; only for a removed entry.

        The one exception to "off only": removing the config entry of a migrated PC
        (#23, choice 4), so the PC does not end up without entities. Waits for the
        retained state first, because the client was just created.
        """
        if not await self._async_wait_for_state(lambda s: True):
            return Outcome.NO_STATE
        if self._lock.locked():
            return Outcome.BUSY
        async with self._lock:
            return await self._async_request(True)

    async def _async_request(self, value: bool) -> Outcome:
        now = self.hass.loop.time()
        if self._busy_until is not None and now < self._busy_until:
            return Outcome.BUSY
        if self._declined_until is not None and now < self._declined_until:
            return Outcome.DECLINED
        outcome = await self._async_try(value)
        if outcome is Outcome.STALE:
            # The settings changed meanwhile: once more, at the new revision.
            outcome = await self._async_try(value)
        return outcome

    async def _async_try(self, value: bool) -> Outcome:
        state = self.state
        if state is None:
            return Outcome.NO_STATE
        if state.ha_discovery == value:
            return Outcome.OK
        if not state.remote_allowed:
            return Outcome.REMOTE_DISABLED
        try:
            result = await self._async_ask(state.revision, value)
        except HomeAssistantError as err:
            _LOGGER.debug("Could not ask the app on %s: %s", self.device_id, err)
            return Outcome.NOT_CONNECTED
        return await self._async_outcome(result, value)

    async def _async_outcome(
        self, result: SettingsResult | None, value: bool
    ) -> Outcome:
        if result is None:
            return Outcome.NO_ANSWER
        if result.ok:
            shown = await self._async_wait_for_state(lambda s: s.ha_discovery == value)
            return Outcome.OK if shown else Outcome.NOT_APPLIED
        _LOGGER.debug(
            "The app on %s refused ha_discovery=%s: %s",
            self.device_id,
            value,
            result.errors,
        )
        outcome = outcome_of(result.errors)
        if outcome is Outcome.STALE:
            newer = result.revision
            await self._async_wait_for_state(lambda s: s.revision >= newer)
        elif outcome is Outcome.BUSY:
            self._busy_until = self.hass.loop.time() + BUSY_HOLD
        elif outcome is Outcome.DECLINED:
            self._declined_until = self.hass.loop.time() + DECLINED_HOLD
            if await self._async_wait_for_state(
                lambda s: not s.remote_allowed, DONT_ASK_WAIT
            ):
                return Outcome.REMOTE_TURNED_OFF
        return outcome

    async def _async_ask(self, revision: int, value: bool) -> SettingsResult | None:
        """Publish one request; return its final answer, or None without one.

        Raises HomeAssistantError if the request cannot be published.
        """
        queue: asyncio.Queue[SettingsResult] = asyncio.Queue()
        self._results = queue
        try:
            # QoS 0: a duplicate delivery would be a second question, answered `busy`.
            await mqtt.async_publish(
                self.hass,
                settings_topic(self.device_id, "set"),
                json.dumps(
                    {"revision": revision, "changes": {KEY_HA_DISCOVERY: value}},
                    separators=(",", ":"),
                ),
                0,
                False,
            )
            pending = False
            async with asyncio.timeout(FIRST_ANSWER_TIMEOUT) as deadline:
                while True:
                    result = await queue.get()
                    if result.is_pending and not pending:
                        pending = True
                        deadline.reschedule(
                            self.hass.loop.time() + FINAL_ANSWER_TIMEOUT
                        )
                        continue
                    if not pending:
                        return result
                    if _answers_after_pending(result, revision):
                        return result
                    _LOGGER.debug(
                        "Ignoring a settings result of another request on %s: %s",
                        self.device_id,
                        result.errors,
                    )
        except TimeoutError:
            return None
        finally:
            self._results = None

    async def _async_wait_for_state(
        self,
        predicate: Callable[[SettingsState], bool],
        timeout: float | None = None,
    ) -> bool:
        """Wait for a matching state; return whether it came (default STATE_TIMEOUT s)."""
        if self.state is not None and predicate(self.state):
            return True
        future: asyncio.Future[None] = self.hass.loop.create_future()
        waiter = (predicate, future)
        self._state_waiters.append(waiter)
        try:
            async with asyncio.timeout(STATE_TIMEOUT if timeout is None else timeout):
                await future
        except TimeoutError:
            return False
        finally:
            self._state_waiters.remove(waiter)
        return True


async def async_ask_discovery_on(hass: HomeAssistant, device_id: str) -> Outcome:
    """Ask the app to publish its MQTT discovery again, after removing a migrated PC.

    Only when the user removes the config entry of a migrated PC (#23, choice 4).

    The entry is already unloaded, so a short-lived client reads the retained state
    first. The answer only matters for the log: the entry is gone either way.
    """
    client = ManagedSettings(hass, device_id)
    try:
        remove = await client.async_subscribe()
    except HomeAssistantError:
        return Outcome.NOT_CONNECTED
    try:
        outcome = await client.async_request_discovery_on_for_removal()
    finally:
        remove()
    _LOGGER.info(
        "Asked the app on %s to turn MQTT discovery back on: %s", device_id, outcome
    )
    return outcome
