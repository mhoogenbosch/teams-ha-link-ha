"""Fix flows: "PC removed" (issue #7) and the managed-settings repairs of #23.

- "PC removed": confirm, then remove the config entry.
- "Migrate now" and "Discovery back on": after a click of the user, ask the app to turn
  its MQTT discovery off. The user then allows it on the PC within about 25 seconds.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import probatio as vol

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from . import PcData, issues
from .const import ISSUE_DISCOVERY_BACK_ON, ISSUE_MIGRATE, ISSUE_PC_REMOVED
from .issues import info_shows_pc_is_back
from .managed import ManagedSettings, Outcome
from .migration import automations_using_mqtt_device
from .seen import async_seen_infos

_LOGGER = logging.getLogger(__name__)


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


class AskDiscoveryOffRepairFlow(RepairsFlow):
    """Ask the app to turn its MQTT discovery off, only after the user clicks Submit.

    The answer comes after the user allows (or declines) it on the PC, so the request
    runs as a progress task. A refusal shows the form again with the reason, so the user
    can try again later; nothing is asked again without a click.
    """

    def __init__(self, entry_id: str | None, *, offered: bool, migrate: bool) -> None:
        """Initialise the flow for one PC entry.

        `migrate`: "Migrate now" (ask, then move the entities). Otherwise "Discovery
        back on" on a migrated PC: only ask the app again.
        """
        self._entry_id = entry_id
        self._offered = offered
        self._migrate = migrate
        self._task: asyncio.Task[Outcome] | None = None
        self._error: Outcome | None = None
        self._title = "?"

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Start with the explanation."""
        if not self._offered:
            # Defense in depth: the issue itself is not raised before the migration.
            return self.async_abort(reason="not_offered")
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Explain what happens; ask the app once the user submits."""
        if user_input is not None:
            if self._settings() is None:
                return self.async_abort(reason="pc_not_loaded")
            self._error = None
            return await self.async_step_ask()
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            errors={"base": str(self._error)} if self._error else None,
            description_placeholders=self._placeholders(),
        )

    async def async_step_ask(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Wait for the answer of the app; the user answers on the PC."""
        if self._task is None:
            settings = self._settings()
            if settings is None:
                return self.async_abort(reason="pc_not_loaded")
            data = self._data()
            if self._migrate:
                if data is None or data.migration is None:
                    # Still setting up: never ask without the migration behind it.
                    return self.async_abort(reason="pc_not_loaded")
                request = data.migration.async_migrate()
            else:
                request = settings.async_request_discovery_off()
            self._task = self.hass.async_create_background_task(
                request,
                f"teams_ha_link ha_discovery off {settings.device_id}",
            )
            # Always show the progress first, also when the task is already done (an
            # eager task that needed no answer): returning "progress done" from the
            # same call would make the flow manager run the next step with the same
            # user input, which would ask again.
            return self._show_progress()
        if not self._task.done():
            return self._show_progress()
        task, self._task = self._task, None
        try:
            outcome = task.result()
        except Exception:
            # Never leave the dialog on its spinner. An unexpected error during the
            # migration says so; it continues by itself or after another click.
            _LOGGER.exception("Asking the app to turn its MQTT discovery off failed")
            outcome = (
                Outcome.MIGRATION_INCOMPLETE if self._migrate else Outcome.NO_ANSWER
            )
        if outcome is Outcome.OK:
            return self.async_show_progress_done(next_step_id="done")
        self._error = outcome
        return self.async_show_progress_done(next_step_id="confirm")

    def _show_progress(self) -> RepairsFlowResult:
        assert self._task is not None
        return self.async_show_progress(
            step_id="ask",
            progress_action="wait_for_pc_and_move" if self._migrate else "wait_for_pc",
            progress_task=self._task,
            description_placeholders=self._placeholders(),
        )

    async def async_step_done(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Finish: the app turned its MQTT discovery off."""
        return self.async_create_entry(data={})

    def _placeholders(self) -> dict[str, str]:
        """Return the PC's title, also once the issue itself is gone.

        For "Migrate now" also the automations and scripts that use the app's MQTT
        device, which goes away (read only).
        """
        issue = ir.async_get(self.hass).async_get_issue(self.handler, self.issue_id)
        if issue is not None and issue.translation_placeholders:
            self._title = issue.translation_placeholders.get("title", self._title)
        placeholders = {"title": self._title}
        if self._migrate:
            data = self._data()
            using = (
                automations_using_mqtt_device(self.hass, data.device_id)
                if data is not None
                else []
            )
            placeholders["automations"] = (
                "\n".join(f"- `{entity_id}`" for entity_id in using) if using else "-"
            )
        return placeholders

    def _data(self) -> PcData | None:
        if self._entry_id is None:
            return None
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        data = getattr(entry, "runtime_data", None) if entry else None
        return data if isinstance(data, PcData) else None

    def _settings(self) -> ManagedSettings | None:
        data = self._data()
        return data.settings if data is not None else None


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    """Create the fix flow for a fixable issue of this integration."""
    if issue_id.startswith((f"{ISSUE_MIGRATE}_", f"{ISSUE_DISCOVERY_BACK_ON}_")):
        entry_id = (data or {}).get("entry_id")
        return AskDiscoveryOffRepairFlow(
            entry_id if isinstance(entry_id, str) else None,
            offered=issues.MIGRATION_OFFERED,
            migrate=issue_id.startswith(f"{ISSUE_MIGRATE}_"),
        )
    return RemovePcRepairFlow()
