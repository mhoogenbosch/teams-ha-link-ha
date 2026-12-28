"""The managed-settings client and its repairs (#23, part B)."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator, MqttMockHAClient

from custom_components.teams_ha_link import managed
from custom_components.teams_ha_link.const import (
    CONF_DEVICE_ID,
    CONF_ENTRY_TYPE,
    CONF_OWNS_ENTITIES,
    DOMAIN,
    ENTRY_TYPE_PC,
)
from custom_components.teams_ha_link.managed import (
    ManagedSettings,
    Outcome,
    SettingsResult,
    SettingsState,
    outcome_of,
    parse_settings_result,
    parse_settings_state,
)
from custom_components.teams_ha_link.repairs import async_create_fix_flow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from .conftest import DEVICE_ID, INFO_TOPIC, RELEASES_URL, TITLE, info_payload, release
from .helpers import add_mqtt_device

BASE = f"teamshalink/{DEVICE_ID}/settings"
CAPS = ["in_meeting", "managed_settings", "ha_discovery_setting"]
MIGRATE = f"migrate_entities_{DEVICE_ID}"
REMOTE = f"remote_settings_disabled_{DEVICE_ID}"
BACK_ON = f"discovery_back_on_{DEVICE_ID}"


def state(revision: int = 4, *, remote: bool = True, discovery: bool = True) -> str:
    return json.dumps(
        {"revision": revision, "remote_allowed": remote, "ha_discovery": discovery}
    )


def result(revision: int, /, **errors: str) -> str:
    return json.dumps({"revision": revision, "ok": not errors, "errors": errors})


PENDING = {"request": "pending"}


class FakeApp:
    """Answers `settings/set` like the app: one scripted list of messages per request."""

    def __init__(self, hass: HomeAssistant, mqtt_mock: MqttMockHAClient) -> None:
        self.hass = hass
        self.requests: list[dict[str, Any]] = []
        self.publishes: list[tuple[Any, ...]] = []
        self.answers: list[list[tuple[str, str]]] = []

        async def publish(topic: str, payload: Any, *args: Any, **kwargs: Any) -> None:
            if topic != f"{BASE}/set":
                return
            self.publishes.append((topic, payload, *args))
            self.requests.append(json.loads(payload))
            for name, body in self.answers.pop(0) if self.answers else []:
                hass.loop.call_soon(
                    async_fire_mqtt_message, hass, f"{BASE}/{name}", body
                )

        mqtt_mock.async_publish.side_effect = publish

    def answer(self, *messages: tuple[str, str]) -> None:
        self.answers.append(list(messages))


@pytest.fixture(autouse=True)
def short_timeouts() -> Any:
    """Keep waits short; the values themselves are in the module."""
    with (
        patch.object(managed, "FIRST_ANSWER_TIMEOUT", 0.2),
        patch.object(managed, "FINAL_ANSWER_TIMEOUT", 0.3),
        patch.object(managed, "STATE_TIMEOUT", 0.2),
        patch.object(managed, "BUSY_HOLD", 60.0),
        patch.object(managed, "DECLINED_HOLD", 0.0),
        patch.object(managed, "DONT_ASK_WAIT", 0.05),
    ):
        yield


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    *,
    features: list[str] | None = None,
    settings: str | None = None,
) -> ManagedSettings:
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=features or CAPS))
    if settings is not None:
        async_fire_mqtt_message(hass, f"{BASE}/state", settings, retain=True)
    await hass.async_block_till_done()
    client = entry.runtime_data.settings
    assert client is not None
    return client


async def _reloaded(
    hass: HomeAssistant, entry: MockConfigEntry, before: ManagedSettings
) -> None:
    """Wait for the reload that follows once the app's discovery is off (#42).

    A test that ends during it leaves an MQTT timer behind and fails at teardown.
    """
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.settings is not before


# Parsers.


def test_parse_settings_state() -> None:
    assert parse_settings_state(state().encode()) == SettingsState(4, True, True)
    # A newer app may add settings; the known ones still count.
    assert parse_settings_state(
        b'{"revision": 0, "remote_allowed": false, "ha_discovery": false, "x": 1}'
    ) == SettingsState(0, False, False)


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"null",
        b"[]",
        b"not json",
        b'{"remote_allowed": true, "ha_discovery": true}',
        b'{"revision": true, "remote_allowed": true, "ha_discovery": true}',
        b'{"revision": -1, "remote_allowed": true, "ha_discovery": true}',
        b'{"revision": 1.5, "remote_allowed": true, "ha_discovery": true}',
        b'{"revision": 18446744073709551616, "remote_allowed": true, "ha_discovery": true}',
        b'{"revision": 1, "remote_allowed": "yes", "ha_discovery": true}',
        b'{"revision": 1, "remote_allowed": true, "ha_discovery": null}',
        b'{"revision": 1, "remote_allowed": true, "ha_discovery": true, "p": "'
        + b"x" * 1024
        + b'"}',
    ],
)
def test_parse_settings_state_refuses(payload: bytes) -> None:
    assert parse_settings_state(payload) is None


def test_parse_settings_result() -> None:
    assert parse_settings_result(result(5).encode()) == SettingsResult(5, True, {})
    assert parse_settings_result(
        result(4, request="pending").encode()
    ) == SettingsResult(4, False, PENDING)


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"{}",
        b'{"revision": 1, "ok": true, "errors": {"request": "busy"}}',
        b'{"revision": 1, "ok": false, "errors": {}}',
        b'{"revision": 1, "ok": false, "errors": {"request": 1}}',
        b'{"revision": 1, "ok": false, "errors": []}',
        b'{"revision": 1, "ok": "no", "errors": {}}',
        b'{"revision": false, "ok": true, "errors": {}}',
        json.dumps(
            {"revision": 1, "ok": False, "errors": {f"k{i}": "x" for i in range(17)}}
        ).encode(),
    ],
)
def test_parse_settings_result_refuses(payload: bytes) -> None:
    assert parse_settings_result(payload) is None


@pytest.mark.parametrize(
    ("errors", "expected"),
    [
        ({"request": "busy"}, Outcome.BUSY),
        ({"request": "declined"}, Outcome.DECLINED),
        ({"request": "remote_disabled"}, Outcome.REMOTE_DISABLED),
        ({"request": "invalid"}, Outcome.INVALID),
        ({"revision": "stale"}, Outcome.STALE),
        ({"ha_discovery": "not_allowed"}, Outcome.NOT_ALLOWED),
        ({"ha_discovery": "invalid"}, Outcome.INVALID),
        ({"changes": "empty"}, Outcome.INVALID),
        ({"request": "declined", "revision": "stale"}, Outcome.DECLINED),
    ],
)
def test_outcome_of(errors: dict[str, str], expected: Outcome) -> None:
    assert outcome_of(errors) is expected


# The client.


async def test_nothing_is_asked_without_a_reason(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock)
    # No state seen: the app is offline or too old.
    assert await client.async_request_discovery_off() is Outcome.NO_STATE
    async_fire_mqtt_message(hass, f"{BASE}/state", state(remote=False))
    await hass.async_block_till_done()
    assert await client.async_request_discovery_off() is Outcome.REMOTE_DISABLED
    async_fire_mqtt_message(hass, f"{BASE}/state", state(5, discovery=False))
    await hass.async_block_till_done()
    assert await client.async_request_discovery_off() is Outcome.OK
    assert app.requests == []


async def test_pending_then_ok_checks_the_state(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(
        ("result", result(4, request="pending")),
        ("result", result(5)),
        ("state", state(5, discovery=False)),
    )
    assert await client.async_request_discovery_off() is Outcome.OK
    assert app.requests == [{"revision": 4, "changes": {"ha_discovery": False}}]
    # Not retained, QoS 0: a duplicate would be a second question.
    assert app.publishes[0][2:] == (0, False)
    assert client.state == SettingsState(5, True, False)
    await _reloaded(hass, pc_entry, client)


async def test_ok_without_the_state_is_not_applied(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(("result", result(4, request="pending")), ("result", result(5)))
    assert await client.async_request_discovery_off() is Outcome.NOT_APPLIED


async def test_stale_is_retried_once_with_the_new_revision(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(("result", result(6, revision="stale")), ("state", state(6)))
    app.answer(
        ("result", result(6, request="pending")),
        ("result", result(7)),
        ("state", state(7, discovery=False)),
    )
    assert await client.async_request_discovery_off() is Outcome.OK
    assert [r["revision"] for r in app.requests] == [4, 6]
    await _reloaded(hass, pc_entry, client)


async def test_stale_twice_gives_up(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(("result", result(6, revision="stale")), ("state", state(6)))
    app.answer(("result", result(8, revision="stale")), ("state", state(8)))
    assert await client.async_request_discovery_off() is Outcome.STALE
    assert len(app.requests) == 2


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        (
            [
                ("result", result(4, request="pending")),
                ("result", result(4, request="declined")),
            ],
            Outcome.DECLINED,
        ),
        ([("result", result(4, request="remote_disabled"))], Outcome.REMOTE_DISABLED),
        ([("result", result(4, ha_discovery="not_allowed"))], Outcome.NOT_ALLOWED),
        ([("result", result(4, request="invalid"))], Outcome.INVALID),
        # Nothing at all, or `pending` without a final answer: the app or broker is gone.
        ([], Outcome.NO_ANSWER),
        ([("result", result(4, request="pending"))], Outcome.NO_ANSWER),
        # Unreadable answers are ignored, not taken as a refusal.
        ([("result", "garbage")], Outcome.NO_ANSWER),
    ],
)
async def test_refusals(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
    answers: list[tuple[str, str]],
    expected: Outcome,
) -> None:
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(*answers)
    assert await client.async_request_discovery_off() is expected
    assert len(app.requests) == 1


async def test_busy_waits_for_the_open_question(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(("result", result(4, request="busy")))
    assert await client.async_request_discovery_off() is Outcome.BUSY
    # Still open: not asked again.
    assert await client.async_request_discovery_off() is Outcome.BUSY
    assert len(app.requests) == 1
    # A final answer to the other request ends the open question.
    async_fire_mqtt_message(hass, f"{BASE}/result", result(4, request="declined"))
    await hass.async_block_till_done()
    app.answer(("result", result(4, request="busy")))
    assert await client.async_request_discovery_off() is Outcome.BUSY
    assert len(app.requests) == 2
    # So does a change of the state.
    async_fire_mqtt_message(hass, f"{BASE}/state", state(5))
    await hass.async_block_till_done()
    app.answer(
        ("result", result(5, request="pending")),
        ("result", result(6)),
        ("state", state(6, discovery=False)),
    )
    assert await client.async_request_discovery_off() is Outcome.OK
    assert len(app.requests) == 3
    await _reloaded(hass, pc_entry, client)


async def test_one_request_at_a_time(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(("result", result(4, request="pending")))
    first = hass.async_create_background_task(
        client.async_request_discovery_off(), "first"
    )
    await asyncio.sleep(0.01)
    assert client.asking
    assert await client.async_request_discovery_off() is Outcome.BUSY
    async_fire_mqtt_message(hass, f"{BASE}/result", result(4, request="declined"))
    assert await first is Outcome.DECLINED
    assert len(app.requests) == 1


async def test_state_messages(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    # Unreadable is not "no": the last state stays.
    async_fire_mqtt_message(hass, f"{BASE}/state", '{"revision": "x"}')
    await hass.async_block_till_done()
    assert client.state == SettingsState(4, True, True)
    # Cleared (Remove app data): nothing is known.
    async_fire_mqtt_message(hass, f"{BASE}/state", "")
    await hass.async_block_till_done()
    assert client.state is None
    # Another PC's state is not ours.
    async_fire_mqtt_message(hass, "teamshalink/other/settings/state", state(9))
    await hass.async_block_till_done()
    assert client.state is None


# Repairs.


async def test_no_migration_repair_with_the_gate_off(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """The gate (on since part C) still hides the migration repairs when off."""
    with patch("custom_components.teams_ha_link.issues.MIGRATION_OFFERED", False):
        await _setup(hass, pc_entry, aioclient_mock, settings=state())
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, MIGRATE) is None
    assert issues.async_get_issue(DOMAIN, REMOTE) is None


@pytest.fixture
def offered() -> Any:
    with patch("custom_components.teams_ha_link.issues.MIGRATION_OFFERED", True):
        yield


@pytest.mark.usefixtures("offered")
async def test_migration_repairs_follow_the_state(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    issues = ir.async_get(hass)
    # MQTT entities exist, so discovery off below does not make the PC owned.
    add_mqtt_device(hass)
    await _setup(hass, pc_entry, aioclient_mock, settings=state())
    issue = issues.async_get_issue(DOMAIN, MIGRATE)
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_placeholders == {"title": TITLE}
    assert issue.data == {"entry_id": pc_entry.entry_id}

    # Remote management off in the app: explain, nothing to click.
    async_fire_mqtt_message(hass, f"{BASE}/state", state(5, remote=False))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, MIGRATE) is None
    assert not issues.async_get_issue(DOMAIN, REMOTE).is_fixable

    # Unknown is not "no": a cleared state keeps what is shown.
    async_fire_mqtt_message(hass, f"{BASE}/state", "")
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, REMOTE) is not None

    # Discovery off (asked by another Home Assistant, or set in the app): nothing.
    async_fire_mqtt_message(hass, f"{BASE}/state", state(6, discovery=False))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, MIGRATE) is None
    assert issues.async_get_issue(DOMAIN, REMOTE) is None

    # An app without the capabilities gets no repair.
    async_fire_mqtt_message(hass, f"{BASE}/state", state(7))
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=["in_meeting"]))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, MIGRATE) is None

    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=CAPS))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, MIGRATE) is not None
    # Unload keeps it (an ignored repair stays ignored); removing the entry deletes it.
    assert await hass.config_entries.async_unload(pc_entry.entry_id)
    assert issues.async_get_issue(DOMAIN, MIGRATE) is not None
    assert await hass.config_entries.async_remove(pc_entry.entry_id)
    assert issues.async_get_issue(DOMAIN, MIGRATE) is None


async def test_discovery_back_on_repair(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    owned = MockConfigEntry(
        domain=DOMAIN,
        title=TITLE,
        unique_id=DEVICE_ID,
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_PC,
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_OWNS_ENTITIES: True,
        },
    )
    issues = ir.async_get(hass)
    await _setup(hass, owned, aioclient_mock, settings=state(discovery=False))
    assert issues.async_get_issue(DOMAIN, BACK_ON) is None
    async_fire_mqtt_message(hass, f"{BASE}/state", state(5))
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, BACK_ON)
    assert issue is not None
    assert issue.is_fixable
    # Never the migration repair for a migrated PC, and never asked by itself.
    assert issues.async_get_issue(DOMAIN, MIGRATE) is None
    mqtt_mock.async_publish.assert_not_called()
    async_fire_mqtt_message(hass, f"{BASE}/state", state(6, discovery=False))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, BACK_ON) is None


async def _start_fix(client: Any, issue_id: str) -> dict[str, Any]:
    resp = await client.post(
        "/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id}
    )
    assert resp.status == 200
    return await resp.json()


async def _wait_for(hass: HomeAssistant, settings: ManagedSettings) -> None:
    for _ in range(100):
        await asyncio.sleep(0.01)
        if not settings.asking:
            break
    await hass.async_block_till_done()


@pytest.mark.usefixtures("offered")
async def test_fix_flow_asks_only_after_submit(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    assert await async_setup_component(hass, "repairs", {})
    app = FakeApp(hass, mqtt_mock)
    settings = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    client = await hass_client()

    step = await _start_fix(client, MIGRATE)
    assert step["type"] == "form"
    assert step["step_id"] == "confirm"
    assert step["description_placeholders"] == {"title": TITLE, "automations": "-"}
    assert app.requests == []

    # First try: declined on the PC. The form comes back with the reason.
    app.answer(
        ("result", result(4, request="pending")),
        ("result", result(4, request="declined")),
    )
    flow_id = step["flow_id"]
    resp = await client.post(f"/api/repairs/issues/fix/{flow_id}", json={})
    step = await resp.json()
    assert step["type"] == "progress"
    assert step["progress_action"] == "wait_for_pc_and_move"
    assert step["description_placeholders"] == {"title": TITLE, "automations": "-"}
    await _wait_for(hass, settings)
    resp = await client.get(f"/api/repairs/issues/fix/{flow_id}")
    step = await resp.json()
    assert step["type"] == "form"
    assert step["step_id"] == "confirm"
    assert step["errors"] == {"base": "declined"}
    assert len(app.requests) == 1

    # Second try, after a new click: allowed.
    app.answer(
        ("result", result(4, request="pending")),
        ("result", result(5)),
        ("state", state(5, discovery=False)),
    )
    resp = await client.post(f"/api/repairs/issues/fix/{flow_id}", json={})
    assert (await resp.json())["type"] == "progress"
    await _wait_for(hass, settings)
    resp = await client.get(f"/api/repairs/issues/fix/{flow_id}")
    step = await resp.json()
    assert step["type"] == "create_entry"
    assert len(app.requests) == 2
    assert ir.async_get(hass).async_get_issue(DOMAIN, MIGRATE) is None


@pytest.mark.usefixtures("offered")
async def test_fix_flow_without_a_loaded_entry(hass: HomeAssistant) -> None:
    flow = await async_create_fix_flow(hass, MIGRATE, {"entry_id": "missing"})
    flow.hass = hass
    flow.handler = DOMAIN
    flow.context = {"issue_id": MIGRATE}
    result = await flow.async_step_init()
    assert result["type"] == "form"
    result = await flow.async_step_confirm({})
    assert result["type"] == "abort"
    assert result["reason"] == "pc_not_loaded"


# Review fixes (#27).


async def test_foreign_answers_after_pending_are_ignored(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """After `pending`, `busy`, `invalid` and a `stale` at our revision are not ours."""
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(
        ("result", result(4, request="pending")),
        ("result", result(4, request="busy")),
        ("result", result(4, ha_discovery="not_allowed")),
        ("result", result(4, revision="stale")),
        ("result", result(5)),
        ("state", state(5, discovery=False)),
    )
    assert await client.async_request_discovery_off() is Outcome.OK
    # The foreign `stale` caused no second request.
    assert len(app.requests) == 1
    await _reloaded(hass, pc_entry, client)


async def test_stale_after_pending_when_the_window_changed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """The user changed the setting in the app while the question was open."""
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(
        ("result", result(4, request="pending")),
        ("state", state(5)),
        ("result", result(5, revision="stale")),
    )
    app.answer(
        ("result", result(5, request="pending")),
        ("result", result(6)),
        ("state", state(6, discovery=False)),
    )
    assert await client.async_request_discovery_off() is Outcome.OK
    assert [r["revision"] for r in app.requests] == [4, 5]
    await _reloaded(hass, pc_entry, client)


async def test_publish_error_is_not_connected(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    mqtt_mock.async_publish.side_effect = HomeAssistantError("no broker")
    assert await client.async_request_discovery_off() is Outcome.NOT_CONNECTED
    assert not client.asking


async def test_retained_result_is_ignored(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer()

    async def retained() -> None:
        await asyncio.sleep(0.01)
        async_fire_mqtt_message(hass, f"{BASE}/result", result(5), retain=True)

    hass.async_create_background_task(retained(), "retained")
    assert await client.async_request_discovery_off() is Outcome.NO_ANSWER


async def test_dont_ask_again_is_recognised(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(
        ("result", result(4, request="pending")),
        ("result", result(4, request="declined")),
        ("state", state(5, remote=False)),
    )
    assert await client.async_request_discovery_off() is Outcome.REMOTE_TURNED_OFF


async def test_quick_clicks_after_declined_ask_nothing(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """The app rate-limits answers; a quick second click is answered here."""
    app = FakeApp(hass, mqtt_mock)
    client = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    app.answer(("result", result(4, request="declined")))
    with patch.object(managed, "DECLINED_HOLD", 60.0):
        assert await client.async_request_discovery_off() is Outcome.DECLINED
        assert await client.async_request_discovery_off() is Outcome.DECLINED
    assert len(app.requests) == 1


async def test_fix_flow_is_gated(hass: HomeAssistant) -> None:
    """With the gate off the flow refuses, even if an issue were there."""
    with patch("custom_components.teams_ha_link.issues.MIGRATION_OFFERED", False):
        flow = await async_create_fix_flow(hass, MIGRATE, {"entry_id": "x"})
    flow.hass = hass
    flow.handler = DOMAIN
    flow.context = {"issue_id": MIGRATE}
    step = await flow.async_step_init()
    assert step["type"] == "abort"
    assert step["reason"] == "not_offered"


@pytest.mark.usefixtures("offered")
async def test_ignored_repair_stays_ignored_after_a_reload(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    issues = ir.async_get(hass)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    ir.async_ignore_issue(hass, DOMAIN, MIGRATE, True)
    assert issues.async_get_issue(DOMAIN, MIGRATE).dismissed_version is not None
    assert await hass.config_entries.async_reload(pc_entry.entry_id)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, INFO_TOPIC, info_payload(features=CAPS))
    async_fire_mqtt_message(hass, f"{BASE}/state", state(4), retain=True)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, MIGRATE).dismissed_version is not None


@pytest.mark.usefixtures("offered")
async def test_fix_flow_survives_an_unexpected_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    assert await async_setup_component(hass, "repairs", {})
    settings = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    client = await hass_client()
    step = await _start_fix(client, MIGRATE)
    flow_id = step["flow_id"]
    with patch.object(
        ManagedSettings,
        "async_request_discovery_off",
        side_effect=RuntimeError("boom"),
    ):
        resp = await client.post(f"/api/repairs/issues/fix/{flow_id}", json={})
        assert (await resp.json())["type"] == "progress"
        await _wait_for(hass, settings)
    resp = await client.get(f"/api/repairs/issues/fix/{flow_id}")
    step = await resp.json()
    assert step["type"] == "form"
    # Honest: not "no answer" from the app, but an unfinished migration.
    assert step["errors"] == {"base": "migration_incomplete"}


@pytest.mark.usefixtures("offered")
async def test_fix_flow_never_asks_without_the_migration(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """While the entry is still setting up, "Migrate now" must not just turn it off."""
    assert await async_setup_component(hass, "repairs", {})
    app = FakeApp(hass, mqtt_mock)
    await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    client = await hass_client()
    step = await _start_fix(client, MIGRATE)
    pc_entry.runtime_data.migration = None
    resp = await client.post(f"/api/repairs/issues/fix/{step['flow_id']}", json={})
    step = await resp.json()
    assert step["type"] == "abort"
    assert step["reason"] == "pc_not_loaded"
    await hass.async_block_till_done()
    assert app.requests == []


@pytest.mark.usefixtures("offered")
async def test_closing_the_dialog_cancels_the_request(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    assert await async_setup_component(hass, "repairs", {})
    app = FakeApp(hass, mqtt_mock)
    settings = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    client = await hass_client()
    step = await _start_fix(client, MIGRATE)
    flow_id = step["flow_id"]
    app.answer(("result", result(4, request="pending")))
    with patch.object(managed, "FINAL_ANSWER_TIMEOUT", 30.0):
        resp = await client.post(f"/api/repairs/issues/fix/{flow_id}", json={})
        assert (await resp.json())["type"] == "progress"
        await asyncio.sleep(0.05)
        assert settings.asking
        resp = await client.delete(f"/api/repairs/issues/fix/{flow_id}")
        assert resp.status == 200
        await asyncio.sleep(0.01)
        assert not settings.asking


@pytest.mark.usefixtures("offered")
async def test_fix_flow_with_an_immediate_refusal(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """An answer without asking the app (here: no broker) does not loop the flow."""
    assert await async_setup_component(hass, "repairs", {})
    settings = await _setup(hass, pc_entry, aioclient_mock, settings=state(4))
    client = await hass_client()
    step = await _start_fix(client, MIGRATE)
    flow_id = step["flow_id"]
    mqtt_mock.async_publish.side_effect = HomeAssistantError("no broker")
    resp = await client.post(f"/api/repairs/issues/fix/{flow_id}", json={})
    assert (await resp.json())["type"] == "progress"
    await _wait_for(hass, settings)
    resp = await client.get(f"/api/repairs/issues/fix/{flow_id}")
    step = await resp.json()
    assert step["errors"] == {"base": "not_connected"}
    assert mqtt_mock.async_publish.call_count == 1
