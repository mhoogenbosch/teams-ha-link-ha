"""Fix flow for the "PC removed" repair: confirm, then remove the config entry (issue #7)."""

from __future__ import annotations

from typing import Any

import probatio as vol

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import ISSUE_PC_REMOVED
from .issues import info_shows_pc_is_back
from .seen import async_seen_infos


class RemovePcRepairFlow(RepairsFlow):
    """Ask once, then remove the entry of a PC that removed the app.

    The repairs manager sets `self.data` to the issue's data (it holds the entry id).
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Start with the confirmation."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Remove the entry once the user confirms."""
        if user_input is not None:
            if self._pc_is_back():
                # The PC sent its info again while this dialog was open.
                return self.async_abort(reason="pc_is_back")
            if (entry_id := self._entry_id()) is not None and (
                self.hass.config_entries.async_get_entry(entry_id) is not None
            ):
                await self.hass.config_entries.async_remove(entry_id)
            return self.async_create_entry(data={})
        # The same name as in the repairs list, also when the entry is already gone.
        issue = ir.async_get(self.hass).async_get_issue(self.handler, self.issue_id)
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            description_placeholders=issue.translation_placeholders if issue else None,
        )

    def _pc_is_back(self) -> bool:
        """Return True if the issue is gone or real info from the PC was seen since."""
        if ir.async_get(self.hass).async_get_issue(self.handler, self.issue_id) is None:
            return True
        device_id = self.issue_id.removeprefix(f"{ISSUE_PC_REMOVED}_")
        info = async_seen_infos(self.hass).get(device_id)
        return info_shows_pc_is_back(device_id, info)

    def _entry_id(self) -> str | None:
        entry_id = (getattr(self, "data", None) or {}).get("entry_id")
        return entry_id if isinstance(entry_id, str) else None


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    """Create the fix flow for a fixable issue of this integration."""
    return RemovePcRepairFlow()
