"""Assist: who is in a meeting (#15)."""

from __future__ import annotations

from datetime import timedelta
import os
from pathlib import Path
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MqttMockHAClient
import yaml

from custom_components.teams_ha_link.assist import INTENT_IN_MEETING, TEXTS
from custom_components.teams_ha_link.const import (
    CONF_DEVICE_ID,
    CONF_DEVICES,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    DOMAIN,
    ENTRY_TYPE_PC,
    ENTRY_TYPE_PERSON,
)
from custom_components.teams_ha_link.meeting import MAX_MEETING_PAYLOAD, parse_since
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er, intent, llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import DEVICE_ID, RELEASES_URL, release

SENTENCES = Path(__file__).parents[1] / "docs" / "custom_sentences"
OTHER = "other_pc"
ASSISTANT = "conversation"


def _sensor(slug: str) -> str:
    return f"binary_sensor.{slug}_in_meeting_on_any_device"


async def _add_person(
    hass: HomeAssistant,
    slug: str,
    name: str,
    devices: list[str],
    *,
    expose: bool = True,
) -> None:
    er.async_get(hass).async_get_or_create(
        "person", "person", slug, suggested_object_id=slug
    )
    hass.states.async_set(f"person.{slug}", "home", {"friendly_name": name})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=name,
        unique_id=f"person_{slug}",
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PERSON, CONF_PERSON: f"person.{slug}"},
        options={CONF_DEVICES: devices},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    async_expose_entity(hass, ASSISTANT, _sensor(slug), expose)


@pytest.fixture
async def house(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    aioclient_mock: AiohttpClientMocker,
    pc_entry: MockConfigEntry,
) -> None:
    """Two persons, each with one PC."""
    aioclient_mock.get(RELEASES_URL, json=[release("v0.1.0")])
    assert await async_setup_component(hass, "homeassistant", {})
    pc_entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        unique_id=OTHER,
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_PC, CONF_DEVICE_ID: OTHER},
    ).add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    await _add_person(hass, "sam", "Sam de Vries", [DEVICE_ID])
    await _add_person(hass, "alex", "Alex", [OTHER])


async def _meeting(
    hass: HomeAssistant, device_id: str, state: str, minutes: int | None = None
) -> None:
    hass.states.async_set(f"binary_sensor.teamshalink_{device_id}_in_meeting", state)
    payload = ""
    if minutes is not None:
        since = dt_util.utcnow() - timedelta(minutes=minutes)
        payload = f'{{"since": "{since.isoformat()}", "camera": null, "muted": true}}'
    async_fire_mqtt_message(hass, f"teamshalink/{device_id}/meeting", payload)
    async_fire_mqtt_message(hass, f"teamshalink/{device_id}/availability", "online")
    await hass.async_block_till_done()


async def _ask(
    hass: HomeAssistant,
    person: str | None = None,
    language: str = "en",
    assistant: str | None = ASSISTANT,
) -> intent.IntentResponse:
    slots: dict[str, Any] = {} if person is None else {"person": {"value": person}}
    return await intent.async_handle(
        hass, "test", INTENT_IN_MEETING, slots, language=language, assistant=assistant
    )


def _text(response: intent.IntentResponse) -> str:
    return response.speech["plain"]["speech"]


@pytest.mark.parametrize(
    ("minutes", "english", "dutch"),
    [
        (
            None,
            "Yes, Sam de Vries is in a meeting.",
            "Ja, Sam de Vries zit in een meeting.",
        ),
        (
            0,
            "Yes, Sam de Vries is in a meeting.",
            "Ja, Sam de Vries zit in een meeting.",
        ),
        (
            1,
            "Sam de Vries has been in a meeting for 1 minute.",
            "Sam de Vries zit al 1 minuut in een meeting.",
        ),
        (
            125,
            "Sam de Vries has been in a meeting for 2 hours and 5 minutes.",
            "Sam de Vries zit al 2 uur en 5 minuten in een meeting.",
        ),
        (
            60,
            "Sam de Vries has been in a meeting for 1 hour.",
            "Sam de Vries zit al 1 uur in een meeting.",
        ),
    ],
)
async def test_one_person(
    hass: HomeAssistant,
    house: None,
    freezer: FrozenDateTimeFactory,
    minutes: int | None,
    english: str,
    dutch: str,
) -> None:
    await _meeting(hass, DEVICE_ID, "on", minutes)
    response = await _ask(hass, "sam de vries")
    assert _text(response) == english
    assert response.response_type is intent.IntentResponseType.QUERY_ANSWER
    # The first name is enough, and an unknown language is answered in English.
    assert _text(await _ask(hass, " Sam ", "nl-NL")) == dutch
    assert _text(await _ask(hass, "Sam", "fr")) == english


async def test_no_and_unknown_differ(hass: HomeAssistant, house: None) -> None:
    await _meeting(hass, DEVICE_ID, "off")
    assert _text(await _ask(hass, "Sam")) == "No, Sam de Vries is not in a meeting."
    await _meeting(hass, DEVICE_ID, "unavailable")
    assert (
        _text(await _ask(hass, "Sam"))
        == "I don't know whether Sam de Vries is in a meeting."
    )


async def test_an_old_start_does_not_count(hass: HomeAssistant, house: None) -> None:
    """After a crash the last start stays on the broker; and a clock can be ahead."""
    await _meeting(hass, DEVICE_ID, "on", 30)
    async_fire_mqtt_message(hass, f"teamshalink/{DEVICE_ID}/availability", "offline")
    await hass.async_block_till_done()
    assert _text(await _ask(hass, "Sam")) == "Yes, Sam de Vries is in a meeting."
    await _meeting(hass, DEVICE_ID, "on", -30)
    assert _text(await _ask(hass, "Sam")) == "Yes, Sam de Vries is in a meeting."


async def test_anyone(hass: HomeAssistant, house: None) -> None:
    await _meeting(hass, DEVICE_ID, "off")
    await _meeting(hass, OTHER, "off")
    assert _text(await _ask(hass)) == "Nobody is in a meeting, as far as I can see."
    await _meeting(hass, OTHER, "unavailable")
    assert (
        _text(await _ask(hass)) == "Nobody that I know of, but I can't tell for Alex."
    )
    await _meeting(hass, DEVICE_ID, "on")
    assert _text(await _ask(hass)) == "Sam de Vries is in a meeting."
    await _meeting(hass, OTHER, "on")
    assert _text(await _ask(hass)) == "Alex and Sam de Vries are in a meeting."
    assert (
        _text(await _ask(hass, language="nl"))
        == "Alex en Sam de Vries zitten in een meeting."
    )


async def test_alias(hass: HomeAssistant, house: None) -> None:
    er.async_get(hass).async_update_entity("person.sam", aliases=["Sammy"])
    await _meeting(hass, DEVICE_ID, "off")
    assert _text(await _ask(hass, "sammy")) == "No, Sam de Vries is not in a meeting."


async def test_only_exposed_persons(hass: HomeAssistant, house: None) -> None:
    await _meeting(hass, DEVICE_ID, "on")
    await _meeting(hass, OTHER, "off")
    async_expose_entity(hass, ASSISTANT, _sensor("sam"), False)
    assert _text(await _ask(hass)) == "Nobody is in a meeting, as far as I can see."
    response = await _ask(hass, "Sam")
    assert response.error_code is intent.IntentResponseErrorCode.NO_VALID_TARGETS
    assert _text(response) == "I don't know anyone called Sam with a Teams PC."
    async_expose_entity(hass, ASSISTANT, _sensor("alex"), False)
    response = await _ask(hass)
    assert response.error_code is intent.IntentResponseErrorCode.NO_VALID_TARGETS
    # A caller that is no voice assistant sees everyone.
    assert _text(await _ask(hass, assistant=None)) == "Sam de Vries is in a meeting."


async def test_two_persons_with_the_same_first_name(
    hass: HomeAssistant, house: None
) -> None:
    await _add_person(hass, "sam2", "Sam Jansen", [OTHER])
    response = await _ask(hass, "Sam")
    assert response.error_code is intent.IntentResponseErrorCode.NO_VALID_TARGETS


async def test_llm_tool(hass: HomeAssistant, house: None) -> None:
    assert await async_setup_component(hass, "llm", {})
    context = llm.LLMContext(
        platform="test",
        context=Context(),
        language="nl",
        assistant=ASSISTANT,
        device_id=None,
    )

    async def tool() -> llm.Tool | None:
        api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, context)
        return next(
            (t for t in api.tools if t.name == "teams_ha_link__in_meeting"), None
        )

    await _meeting(hass, DEVICE_ID, "on", 5)
    found = await tool()
    assert found is not None
    result = await found.async_call(
        hass, llm.ToolInput(tool_name=found.name, tool_args={"person": "Sam"}), context
    )
    assert (
        result.data["speech"]["plain"]["speech"]
        == "Sam de Vries zit al 5 minuten in een meeting."
    )
    # Nobody exposed: no tool.
    async_expose_entity(hass, ASSISTANT, _sensor("sam"), False)
    async_expose_entity(hass, ASSISTANT, _sensor("alex"), False)
    assert await tool() is None


@pytest.mark.parametrize(
    ("language", "sentence", "answer"),
    [
        ("en", "Is Sam in a meeting?", "Yes, Sam de Vries is in a meeting."),
        (
            "en",
            "How long has Sam been in a call?",
            "Yes, Sam de Vries is in a meeting.",
        ),
        ("en", "Is anyone in a call?", "Sam de Vries is in a meeting."),
        ("en", "Who's in a meeting?", "Sam de Vries is in a meeting."),
        ("en", "Is Alex in a meeting?", "No, Alex is not in a meeting."),
        ("nl", "Zit Sam in een meeting?", "Ja, Sam de Vries zit in een meeting."),
        ("nl", "Is Alex in gesprek?", "Nee, Alex zit niet in een meeting."),
        (
            "nl",
            "Hoelang zit Sam al in een vergadering?",
            "Ja, Sam de Vries zit in een meeting.",
        ),
        ("nl", "Zit er iemand in een meeting?", "Sam de Vries zit in een meeting."),
        ("nl", "Wie zit er in een vergadering?", "Sam de Vries zit in een meeting."),
    ],
)
async def test_sentences_with_the_local_agent(
    hass: HomeAssistant,
    house: None,
    tmp_path: Path,
    language: str,
    sentence: str,
    answer: str,
) -> None:
    """The files in docs/ work with Home Assistant's own agent."""
    if "CI" not in os.environ:
        # CI installs these (.github/conversation_requirements.py) and may not skip.
        pytest.importorskip("hassil")
        pytest.importorskip("home_assistant_intents")
    from homeassistant.components import conversation  # noqa: PLC0415

    target = tmp_path / "custom_sentences"
    for source in SENTENCES.glob("*/*.yaml"):
        copy = target / source.relative_to(SENTENCES)
        copy.parent.mkdir(parents=True)
        copy.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    hass.config.config_dir = str(tmp_path)
    assert await async_setup_component(hass, "conversation", {})
    await _meeting(hass, DEVICE_ID, "on")
    await _meeting(hass, OTHER, "off")
    result = await conversation.async_converse(
        hass, sentence, None, Context(), language=language
    )
    assert result.response.speech["plain"]["speech"] == answer


def test_sentence_files_and_texts_match() -> None:
    assert TEXTS["en"].keys() == TEXTS["nl"].keys()
    for language in TEXTS:
        data = yaml.safe_load(
            (SENTENCES / language / "teams_ha_link.yaml").read_text(encoding="utf-8")
        )
        assert data["language"] == language
        assert list(data["intents"]) == [INTENT_IN_MEETING]


def test_parse_since() -> None:
    assert parse_since(b'{"since": "2030-01-07T09:02:13Z"}') is not None
    for payload in (
        b"",
        b"[]",
        b"{}",
        b"\xff",
        b"[" * 1000,
        b'{"since": 5}',
        b'{"since": "2030-01-07T09:02:13"}',
        b'{"since": "2030-13-07T09:02:13Z"}',
        b'{"since": "0001-01-01T00:00:00+14:00"}',
        b'{"since": "2030-01-07T09:02:13Z"}' + b" " * MAX_MEETING_PAYLOAD,
    ):
        assert parse_since(payload) is None
