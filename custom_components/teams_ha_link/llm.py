"""The meeting question as a tool for AI conversation agents (#15).

Loaded by Home Assistant's `llm` integration, only when an AI agent is in use.
"""

from __future__ import annotations

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import intent
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    IntentTool,
    LLMContext,
    ToolAnnotations,
)

from .assist import INTENT_IN_MEETING, async_person_statuses
from .const import DOMAIN


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Offer the tool only while someone's sensor is exposed to this assistant."""
    if api_id != LLM_API_ASSIST or not async_person_statuses(
        hass, llm_context.assistant
    ):
        return None
    return LLMTools(
        tools=[
            IntentTool(
                f"{DOMAIN}__in_meeting",
                handler,
                title="Who is in a meeting",
                integration=DOMAIN,
                annotations=ToolAnnotations(read_only=True, open_world=False),
            )
            for handler in intent.async_get(hass)
            if handler.intent_type == INTENT_IN_MEETING
        ]
    )
