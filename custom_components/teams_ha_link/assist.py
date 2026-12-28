"""Assist: "Is Martijn in a meeting?" and "Is anyone in a call?" (#15).

One intent, answered from the person sensors ("In meeting on any device"), and only from
those that are exposed to the assistant that asks. An integration cannot bring its own
sentences, so docs/assist.md has a file with them for Home Assistant's own (local) agent. An
AI agent gets the intent as a tool, see llm.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final, override

import probatio as vol

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er, intent
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DEVICE_ID,
    CONF_DEVICES,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    DOMAIN,
    ENTRY_TYPE_PERSON,
)

INTENT_IN_MEETING: Final = "TeamsHaLinkInMeeting"
SLOT_PERSON: Final = "person"

TEXTS: Final[dict[str, dict[str, str]]] = {
    "en": {
        "yes": "Yes, {name} is in a meeting.",
        "yes_for": "{name} has been in a meeting for {duration}.",
        "no": "No, {name} is not in a meeting.",
        "unknown": "I don't know whether {name} is in a meeting.",
        "anyone_one": "{names} is in a meeting.",
        "anyone_more": "{names} are in a meeting.",
        "nobody": "Nobody is in a meeting, as far as I can see.",
        "nobody_known": "Nobody that I know of, but I can't tell for {names}.",
        "no_such_person": "I don't know anyone called {name} with a Teams PC.",
        "nobody_set_up": "I can't see anyone's meetings.",
        "and": "and",
        "minute": "1 minute",
        "minutes": "{n} minutes",
        "hour": "1 hour",
        "hours": "{n} hours",
    },
    "nl": {
        "yes": "Ja, {name} zit in een meeting.",
        "yes_for": "{name} zit al {duration} in een meeting.",
        "no": "Nee, {name} zit niet in een meeting.",
        "unknown": "Ik weet niet of {name} in een meeting zit.",
        "anyone_one": "{names} zit in een meeting.",
        "anyone_more": "{names} zitten in een meeting.",
        "nobody": "Voor zover ik kan zien zit niemand in een meeting.",
        "nobody_known": "Voor zover ik weet niemand, maar van {names} weet ik het niet.",
        "no_such_person": "Ik ken niemand die {name} heet met een Teams-pc.",
        "nobody_set_up": "Ik kan van niemand zien of er een meeting is.",
        "and": "en",
        "minute": "1 minuut",
        "minutes": "{n} minuten",
        "hour": "1 uur",
        "hours": "{n} uur",
    },
}


@dataclass(frozen=True, slots=True)
class PersonStatus:
    """What Home Assistant knows about one person."""

    name: str
    # Every name the person answers to, casefolded.
    names: frozenset[str]
    in_meeting: bool | None
    since: datetime | None
    state: State | None


def _since(hass: HomeAssistant, devices: list[str]) -> datetime | None:
    """Return the earliest start of the current meetings on these PCs."""
    starts = [
        entry.runtime_data.meeting.since
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
        and entry.data.get(CONF_DEVICE_ID) in devices
        and entry.runtime_data is not None
        and entry.runtime_data.meeting is not None
    ]
    return min((s for s in starts if s is not None), default=None)


@callback
def async_person_statuses(
    hass: HomeAssistant, assistant: str | None
) -> list[PersonStatus]:
    """Return the persons this assistant may know about, by name."""
    ent_reg = er.async_get(hass)
    result = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if (
            entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_PERSON
            or entry.state is not ConfigEntryState.LOADED
        ):
            continue
        entity_id = ent_reg.async_get_entity_id(
            "binary_sensor", DOMAIN, f"{entry.entry_id}_in_meeting_on_any_device"
        )
        if entity_id is None or (
            assistant is not None
            and not async_should_expose(hass, assistant, entity_id)
        ):
            continue
        person_id: str = entry.data[CONF_PERSON]
        person = hass.states.get(person_id)
        name = person.name if person else entry.title
        registered = ent_reg.async_get(person_id)
        aliases = registered.aliases if registered else ()
        state = hass.states.get(entity_id)
        in_meeting = {STATE_ON: True, STATE_OFF: False}.get(
            state.state if state else ""
        )
        result.append(
            PersonStatus(
                name=name,
                names=frozenset(
                    n.strip().casefold() for n in (name, *aliases) if isinstance(n, str)
                ),
                in_meeting=in_meeting,
                since=_since(hass, entry.options.get(CONF_DEVICES, []))
                if in_meeting
                else None,
                state=state,
            )
        )
    return sorted(result, key=lambda p: p.name.casefold())


def _find(people: list[PersonStatus], name: str) -> PersonStatus | None:
    """Return the person with this name or alias, or the only one with this first name."""
    wanted = name.strip().casefold()
    exact = [p for p in people if wanted in p.names]
    if not exact:
        exact = [p for p in people if any(n.split()[:1] == [wanted] for n in p.names)]
    return exact[0] if len(exact) == 1 else None


def _duration(texts: dict[str, str], since: datetime | None) -> str | None:
    """Return "1 hour and 5 minutes", or None under a minute or when unknown."""
    if since is None:
        return None
    hours, minutes = divmod(int((dt_util.utcnow() - since).total_seconds()) // 60, 60)
    parts = [
        texts[one] if n == 1 else texts[more].format(n=n)
        for n, one, more in ((hours, "hour", "hours"), (minutes, "minute", "minutes"))
        if n
    ]
    return f" {texts['and']} ".join(parts) or None


def _join(texts: dict[str, str], people: list[PersonStatus]) -> str:
    names = [p.name for p in people]
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} {texts['and']} {names[-1]}"


def answer_person(texts: dict[str, str], person: PersonStatus) -> str:
    """Answer the question about one person."""
    if person.in_meeting is None:
        return texts["unknown"].format(name=person.name)
    if not person.in_meeting:
        return texts["no"].format(name=person.name)
    if duration := _duration(texts, person.since):
        return texts["yes_for"].format(name=person.name, duration=duration)
    return texts["yes"].format(name=person.name)


def answer_anyone(texts: dict[str, str], people: list[PersonStatus]) -> str:
    """Answer the question about everyone. Unknown is not "no"."""
    if busy := [p for p in people if p.in_meeting]:
        key = "anyone_one" if len(busy) == 1 else "anyone_more"
        return texts[key].format(names=_join(texts, busy))
    if unknown := [p for p in people if p.in_meeting is None]:
        return texts["nobody_known"].format(names=_join(texts, unknown))
    return texts["nobody"]


class InMeetingIntent(intent.IntentHandler):
    """Tells who is in a meeting."""

    intent_type = INTENT_IN_MEETING
    description = (
        "Tells whether a person is in a Microsoft Teams meeting or call right now, and "
        "for how long. Leave out the person to ask who is in a meeting."
    )

    @property
    @override
    def slot_schema(self) -> dict | None:
        """The person's name; without it the question is about everyone."""
        return {vol.Optional(SLOT_PERSON): intent.non_empty_string}

    @override
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Answer in the language of the question; English if we do not have it."""
        slots = self.async_validate_slots(intent_obj.slots)
        texts = TEXTS.get(intent_obj.language.split("-")[0].lower(), TEXTS["en"])
        response = intent_obj.create_response()
        people = async_person_statuses(intent_obj.hass, intent_obj.assistant)
        if not people:
            response.async_set_error(
                intent.IntentResponseErrorCode.NO_VALID_TARGETS, texts["nobody_set_up"]
            )
            return response
        if SLOT_PERSON in slots:
            name: str = slots[SLOT_PERSON]["value"]
            if (person := _find(people, name)) is None:
                response.async_set_error(
                    intent.IntentResponseErrorCode.NO_VALID_TARGETS,
                    texts["no_such_person"].format(name=name),
                )
                return response
            people = [person]
            speech = answer_person(texts, person)
        else:
            speech = answer_anyone(texts, people)
        response.response_type = intent.IntentResponseType.QUERY_ANSWER
        response.async_set_states([p.state for p in people if p.state is not None])
        response.async_set_speech(speech)
        return response


@callback
def async_setup_intents(hass: HomeAssistant) -> None:
    """Register the intent, once for all entries."""
    intent.async_register(hass, InMeetingIntent())
