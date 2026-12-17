"""Fix flow for the "PC removed" repair: confirm, then remove the config entry (issue #7)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult


class RemovePcRepairFlow(RepairsFlow):
    """Ask once, then remove the entry of a PC that removed the app."""

    def __init__(self, entry_id: str | None) -> None:
        """Remember which entry to remove."""
        self._entry_id = entry_id

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Start with the confirmation."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Remove the entry once the user confirms."""
        entry = (
            self.hass.config_entries.async_get_entry(self._entry_id)
            if self._entry_id
            else None
        )
        if user_input is not None:
            if entry is not None:
                await self.hass.config_entries.async_remove(entry.entry_id)
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            description_placeholders={"title": entry.title if entry else "?"},
        )


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    """Create the fix flow for a fixable issue of this integration."""
    entry_id = data.get("entry_id") if data else None
    return RemovePcRepairFlow(entry_id if isinstance(entry_id, str) else None)
