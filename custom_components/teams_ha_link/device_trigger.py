"""Device triggers built on the app's MQTT Discovery entities.

The trigger stores only the device and the trigger type. The entity is looked up by its
unique_id when the trigger is attached, and the trigger follows the entity when it is
renamed later, so renaming the entity does not break automations.
Triggers fire only on a real on/off change: a sensor coming back from `unknown` or
`unavailable` (for example after a Home Assistant restart) does not count as a meeting
starting or ending.

So "Meeting ended" does not fire when the PC goes offline during a meeting: on, then
unavailable, then off is not an on -> off change. The same holds for "Camera switched off"
and "Unmuted".
"""

from __future__ import annotations

from typing import Final

import probatio as vol

from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.components.device_automation.exceptions import (
    InvalidDeviceAutomationConfig,
)
from homeassistant.components.homeassistant.triggers import state as state_trigger
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_ENTITY_ID,
    CONF_PLATFORM,
    CONF_TYPE,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, KEY_IN_MEETING, KEY_TEAMS_MIC_MUTED, KEY_VIDEO_ON
from .helpers import app_device_id_for_ha_device, mqtt_entity_id

# trigger type -> (entity key, from state, to state)
TRIGGERS: Final[dict[str, tuple[str, str, str]]] = {
    "meeting_started": (KEY_IN_MEETING, STATE_OFF, STATE_ON),
    "meeting_ended": (KEY_IN_MEETING, STATE_ON, STATE_OFF),
    "camera_on": (KEY_VIDEO_ON, STATE_OFF, STATE_ON),
    "camera_off": (KEY_VIDEO_ON, STATE_ON, STATE_OFF),
    "muted": (KEY_TEAMS_MIC_MUTED, STATE_OFF, STATE_ON),
    "unmuted": (KEY_TEAMS_MIC_MUTED, STATE_ON, STATE_OFF),
}

TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {vol.Required(CONF_TYPE): vol.In(TRIGGERS)}
)


def _entity_for(
    hass: HomeAssistant, ha_device_id: str, trigger_type: str
) -> str | None:
    device_id = app_device_id_for_ha_device(hass, ha_device_id)
    if device_id is None:
        return None
    return mqtt_entity_id(hass, "binary_sensor", device_id, TRIGGERS[trigger_type][0])


async def async_validate_trigger_config(
    hass: HomeAssistant, config: ConfigType
) -> ConfigType:
    """Validate the config and check that the device still has the entity."""
    config = TRIGGER_SCHEMA(config)
    if _entity_for(hass, config[CONF_DEVICE_ID], config[CONF_TYPE]) is None:
        raise InvalidDeviceAutomationConfig(
            f"Device {config[CONF_DEVICE_ID]} has no entity for {config[CONF_TYPE]}"
        )
    return config


async def async_get_triggers(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, str]]:
    """List the triggers of a Teams HA Link device."""
    return [
        {
            CONF_PLATFORM: "device",
            CONF_DEVICE_ID: device_id,
            CONF_DOMAIN: DOMAIN,
            CONF_TYPE: trigger_type,
        }
        for trigger_type in TRIGGERS
        if _entity_for(hass, device_id, trigger_type) is not None
    ]


async def async_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Attach a trigger as a state trigger on the matching entity.

    When the entity is renamed while the trigger is attached, the state trigger is
    moved to the new entity_id.
    """
    entity_id = _entity_for(hass, config[CONF_DEVICE_ID], config[CONF_TYPE])
    if entity_id is None:
        raise InvalidDeviceAutomationConfig(
            f"Device {config[CONF_DEVICE_ID]} has no entity for {config[CONF_TYPE]}"
        )
    _, from_state, to_state = TRIGGERS[config[CONF_TYPE]]

    async def attach(target: str) -> CALLBACK_TYPE:
        state_config = await state_trigger.async_validate_trigger_config(
            hass,
            {
                CONF_PLATFORM: "state",
                CONF_ENTITY_ID: target,
                state_trigger.CONF_FROM: from_state,
                state_trigger.CONF_TO: to_state,
            },
        )
        return await state_trigger.async_attach_trigger(
            hass, state_config, action, trigger_info, platform_type="device"
        )

    current = entity_id
    detach_state: CALLBACK_TYPE | None = await attach(entity_id)
    removed = False

    async def reattach(target: str) -> None:
        nonlocal detach_state
        new_detach = await attach(target)
        if removed or current != target:
            new_detach()
            return
        detach_state = new_detach

    @callback
    def entity_renamed(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        nonlocal current, detach_state
        data = event.data
        if data.get("old_entity_id") != current:
            return
        current = data["entity_id"]
        if detach_state is not None:
            detach_state()
            detach_state = None
        hass.async_create_task(reattach(current), eager_start=True)

    unsub_registry = hass.bus.async_listen(
        er.EVENT_ENTITY_REGISTRY_UPDATED, entity_renamed, event_filter=_is_rename
    )

    @callback
    def detach() -> None:
        nonlocal removed, detach_state
        removed = True
        unsub_registry()
        if detach_state is not None:
            detach_state()
            detach_state = None

    return detach


@callback
def _is_rename(event_data: er.EventEntityRegistryUpdatedData) -> bool:
    """Only entity_id changes: every other registry update is skipped cheaply."""
    return event_data["action"] == "update" and "entity_id" in event_data.get(
        "changes", {}
    )
