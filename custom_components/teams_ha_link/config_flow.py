"""Config flow for Teams HA Link.

Two kinds of config entries:
* a PC: one entry per app install (`device_id`), found through MQTT discovery of the
  retained `teamshalink/<device_id>/info` topic, or picked by hand from the PCs seen on MQTT;
* a person: a helper that combines the "In meeting" sensors of one or more PCs into
  `binary_sensor.<person>_in_meeting_on_any_device`. Its PCs are changed in the options flow.
"""

from __future__ import annotations

import asyncio
from typing import Any

import probatio as vol

from homeassistant.components import mqtt
from homeassistant.config_entries import (
    SOURCE_MQTT,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import HomeAssistant, callback, split_entity_id
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.service_info.mqtt import MqttServiceInfo

from .const import (
    CONF_DEVICE_ID,
    CONF_DEVICES,
    CONF_ENTRY_TYPE,
    CONF_PERSON,
    DOMAIN,
    ENTRY_TYPE_PC,
    ENTRY_TYPE_PERSON,
    INFO_TOPIC_WILDCARD,
    MAX_DISCOVERY_FLOWS,
    SCAN_SECONDS,
    SUPPORTED_PROTOCOL,
)
from .issues import async_delete_pc_removed_issue, info_shows_pc_is_back
from .models import AppInfo, device_id_from_topic, info_from_dict, parse_info
from .seen import async_remember_info, async_seen_infos


async def async_scan_for_apps(
    hass: HomeAssistant, timeout: float = SCAN_SECONDS
) -> dict[str, AppInfo]:
    """Listen briefly for retained `info` messages and return them by device id."""
    found: dict[str, AppInfo] = {}

    @callback
    def message_received(msg: mqtt.ReceiveMessage) -> None:
        device_id = device_id_from_topic(msg.topic)
        info = parse_info(msg.payload)
        if device_id is None or info is None:
            return
        if info.device_id not in (None, device_id):
            return
        found[device_id] = info

    unsubscribe = await mqtt.async_subscribe(
        hass, INFO_TOPIC_WILDCARD, message_received
    )
    try:
        await asyncio.sleep(timeout)
    finally:
        unsubscribe()
    return found


# Flow context key holding a discovered PC's info payload.
CONTEXT_APP_INFO = "app_info"


def _pc_title(device_id: str, info: AppInfo) -> str:
    return info.name or f"Teams HA Link ({device_id})"


class TeamsHaLinkConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Teams HA Link."""

    VERSION = 1
    MINOR_VERSION = 1

    def __init__(self) -> None:
        """Initialise the flow."""
        self._device_id: str | None = None
        self._info: AppInfo | None = None
        self._found: dict[str, AppInfo] = {}
        # PCs of `_found` that only the live scan saw (not in the info cache).
        self._scanned: set[str] = set()

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> PersonOptionsFlow:
        """Return the options flow (person entries only)."""
        return PersonOptionsFlow()

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Only person entries have options."""
        return config_entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PERSON

    # --- PC: automatic discovery -------------------------------------------------------

    async def async_step_mqtt(
        self, discovery_info: MqttServiceInfo
    ) -> ConfigFlowResult:
        """Handle a retained `info` message found by MQTT discovery."""
        device_id = device_id_from_topic(discovery_info.topic)
        if device_id is None:
            return self.async_abort(reason="invalid_discovery_info")
        info = parse_info(discovery_info.payload)
        if info is None or info.device_id not in (None, device_id):
            if not discovery_info.payload:
                # Cleared retained message: the app moved or was removed.
                async_remember_info(self.hass, device_id, None)
                self._async_abort_discovery_of(device_id)
            return self.async_abort(reason="invalid_discovery_info")
        # Remember first: when fake topics fill the flow limit, a real PC must still
        # show up in the manual list. The cache has its own cap (MAX_SEEN).
        async_remember_info(self.hass, device_id, info)
        if info_shows_pc_is_back(device_id, info):
            # Also when the PC's entry is disabled or not loaded: then no entry
            # subscription is there to clear the "PC removed" repair.
            async_delete_pc_removed_issue(self.hass, device_id)
        in_progress = [
            flow
            for flow in self._async_in_progress(include_uninitialized=True)
            if flow["context"].get("source") == SOURCE_MQTT
        ]
        if len(in_progress) >= MAX_DISCOVERY_FLOWS:
            return self.async_abort(reason="too_many_discoveries")

        await self.async_set_unique_id(device_id)
        self._abort_if_unique_id_configured()
        if (abort := self._abort_if_unsupported(info)) is not None:
            return abort

        self._device_id = device_id
        self._info = info
        self.context["title_placeholders"] = {"name": _pc_title(device_id, info)}
        # Lets the manual step list this PC too (see _async_known_apps). Only the
        # validated fields: the flow context is serialised for every integration's
        # flow list, so hostile JSON must never land here.
        self.context[CONTEXT_APP_INFO] = info.as_dict()
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask the user to confirm a discovered PC."""
        assert self._device_id is not None and self._info is not None
        if user_input is not None:
            return self._create_pc_entry(self._device_id, self._info)
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={
                "name": _pc_title(self._device_id, self._info),
                "version": self._info.version or "?",
            },
        )

    # --- Manual -------------------------------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose between adding a PC and a person."""
        return self.async_show_menu(step_id="user", menu_options=["pc", "person"])

    async def async_step_pc(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick one of the PCs that announce themselves on MQTT."""
        if user_input is not None:
            return await self._async_create_picked_pc(user_input[CONF_DEVICE_ID])

        if not await mqtt.async_wait_for_mqtt_client(self.hass):
            return self.async_abort(reason="mqtt_not_available")
        configured = self._async_current_ids(include_ignore=False)
        found = self._async_known_apps()
        self._found = {k: v for k, v in found.items() if k not in configured}
        if not self._found:
            # Fallback only, also when every known PC is already configured: a fresh
            # subscription gets retained messages just when no other subscriber (such
            # as MQTT discovery) already holds the topic.
            found = await async_scan_for_apps(self.hass)
            self._found = {k: v for k, v in found.items() if k not in configured}
            self._scanned = set(self._found)
        if not self._found:
            return self.async_abort(reason="no_devices_found")

        options = [
            SelectOptionDict(
                value=device_id,
                label=f"{_pc_title(device_id, info)} - {info.version or '?'}",
            )
            for device_id, info in sorted(self._found.items())
        ]
        return self.async_show_form(
            step_id="pc",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.LIST
                        )
                    )
                }
            ),
        )

    async def async_step_person(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a person aggregate over one or more PCs."""
        pcs = _pc_options(self.hass)
        if not pcs:
            return self.async_abort(reason="no_pcs_configured")
        errors: dict[str, str] = {}
        if user_input is not None:
            person: str = user_input[CONF_PERSON]
            devices: list[str] = user_input.get(CONF_DEVICES, [])
            if not devices:
                errors[CONF_DEVICES] = "no_devices_selected"
            else:
                await self.async_set_unique_id(f"person_{person}")
                self._abort_if_unique_id_configured()
                state = self.hass.states.get(person)
                title = state.name if state else split_entity_id(person)[1]
                return self.async_create_entry(
                    title=title,
                    data={CONF_ENTRY_TYPE: ENTRY_TYPE_PERSON, CONF_PERSON: person},
                    options={CONF_DEVICES: devices},
                )
        return self.async_show_form(
            step_id="person",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PERSON): EntitySelector(
                        EntitySelectorConfig(domain="person")
                    ),
                    vol.Required(CONF_DEVICES): _devices_selector(pcs),
                }
            ),
            errors=errors,
        )

    # --- Helpers ------------------------------------------------------------------------

    @callback
    def _async_known_apps(self) -> dict[str, AppInfo]:
        """PCs already seen: the info cache plus discovery flows in progress."""
        found = async_seen_infos(self.hass)
        for flow in self._async_in_progress(include_uninitialized=True):
            context = flow["context"]
            device_id = context.get("unique_id")
            if context.get("source") != SOURCE_MQTT or not isinstance(device_id, str):
                continue
            info = info_from_dict(context.get(CONTEXT_APP_INFO))
            if info is not None and device_id not in found:
                found[device_id] = info
        return found

    async def _async_create_picked_pc(self, device_id: str) -> ConfigFlowResult:
        """Add the PC picked in the manual step, if it is still there."""
        if device_id not in self._found:
            return self.async_abort(reason="no_devices_found")
        if (info := self._picked_info(device_id)) is None:
            return self.async_abort(reason="pc_gone")
        await self.async_set_unique_id(device_id, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        if (abort := self._abort_if_unsupported(info)) is not None:
            return abort
        return self._create_pc_entry(device_id, info)

    @callback
    def _picked_info(self, device_id: str) -> AppInfo | None:
        """Return the info of the picked PC at submit; None if it cleared it meanwhile.

        A PC from the info cache or a discovery flow must still be there: a cleared
        info message removes it from both (#19), also while the "pick a PC" dialog is
        open. A PC that only the live scan saw cannot be checked again (the scan has
        ended): it keeps the info it was offered with.
        """
        if (info := self._async_known_apps().get(device_id)) is not None:
            return info
        return self._found.get(device_id) if device_id in self._scanned else None

    @callback
    def _async_abort_discovery_of(self, device_id: str) -> None:
        """Abort the pending discovery flows of a PC that cleared its info (#19).

        HA's MQTT discovery starts a flow for the empty payload too, so this flow is
        the one place that sees it for a PC without an entry. A PC with an entry
        (also an ignored one) is left alone: its own subscription handles the cleared
        info with the "PC removed" repair, and it has no discovery flow to clean up.
        """
        hass = self.hass
        if hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, device_id):
            return
        for flow in hass.config_entries.flow.async_progress_by_handler(
            DOMAIN,
            include_uninitialized=True,
            match_context={"source": SOURCE_MQTT, "unique_id": device_id},
        ):
            if flow["flow_id"] != self.flow_id:
                hass.config_entries.flow.async_abort(flow["flow_id"])

    def _abort_if_unsupported(self, info: AppInfo) -> ConfigFlowResult | None:
        if info.protocol_supported:
            return None
        return self.async_abort(
            reason="unsupported_protocol",
            description_placeholders={
                "protocol": str(info.protocol) if info.protocol is not None else "?",
                "supported": str(SUPPORTED_PROTOCOL),
            },
        )

    def _create_pc_entry(self, device_id: str, info: AppInfo) -> ConfigFlowResult:
        return self.async_create_entry(
            title=_pc_title(device_id, info),
            data={CONF_ENTRY_TYPE: ENTRY_TYPE_PC, CONF_DEVICE_ID: device_id},
        )


def _pc_options(hass: HomeAssistant) -> list[SelectOptionDict]:
    """Return the configured PCs as select options."""
    return sorted(
        (
            SelectOptionDict(value=entry.data[CONF_DEVICE_ID], label=entry.title)
            for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
            if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PC
        ),
        key=lambda option: option["label"],
    )


def _devices_selector(options: list[SelectOptionDict]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=options, multiple=True, mode=SelectSelectorMode.LIST
        )
    )


class PersonOptionsFlow(OptionsFlowWithReload):
    """Change which PCs count for a person."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the PC list."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input.get(CONF_DEVICES):
                errors[CONF_DEVICES] = "no_devices_selected"
            else:
                return self.async_create_entry(
                    data={CONF_DEVICES: user_input[CONF_DEVICES]}
                )
        pcs = _pc_options(self.hass)
        known = {option["value"] for option in pcs}
        # Keep PCs that were removed since, so saving does not silently drop them.
        for device_id in self.config_entry.options.get(CONF_DEVICES, []):
            if device_id not in known:
                pcs.append(SelectOptionDict(value=device_id, label=device_id))
        schema = vol.Schema({vol.Required(CONF_DEVICES): _devices_selector(pcs)})
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, self.config_entry.options
            ),
            errors=errors,
        )
