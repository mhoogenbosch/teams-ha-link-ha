"""Device conditions built on the app's MQTT Discovery entities.

Like the triggers, a condition stores only the device and the type; the entity is found by
its unique_id. An `unknown` or `unavailable` sensor matches neither "is" nor "is not".
"""

from __future__ import annotations

from typing import Final

import probatio as vol

from homeassistant.components.device_automation.exceptions import (
    InvalidDeviceAutomationConfig,
)
from homeassistant.const import (
    CONF_CONDITION,
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_TYPE,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import condition
from homeassistant.helpers.config_validation import DEVICE_CONDITION_BASE_SCHEMA
from homeassistant.helpers.typing import ConfigType, TemplateVarsType

from .const import DOMAIN, KEY_IN_MEETING, KEY_TEAMS_MIC_MUTED, KEY_VIDEO_ON
from .helpers import app_device_id_for_ha_device, mqtt_entity_id

# condition type -> (entity key, required state)
CONDITIONS: Final[dict[str, tuple[str, str]]] = {
    "is_in_meeting": (KEY_IN_MEETING, STATE_ON),
    "is_not_in_meeting": (KEY_IN_MEETING, STATE_OFF),
    "is_camera_on": (KEY_VIDEO_ON, STATE_ON),
    "is_camera_off": (KEY_VIDEO_ON, STATE_OFF),
    "is_muted": (KEY_TEAMS_MIC_MUTED, STATE_ON),
    "is_unmuted": (KEY_TEAMS_MIC_MUTED, STATE_OFF),
}

CONDITION_SCHEMA = DEVICE_CONDITION_BASE_SCHEMA.extend(
    {vol.Required(CONF_TYPE): vol.In(CONDITIONS)}
)


def _entity_for(
    hass: HomeAssistant, ha_device_id: str, condition_type: str
) -> str | None:
    device_id = app_device_id_for_ha_device(hass, ha_device_id)
    if device_id is None:
        return None
    return mqtt_entity_id(
        hass, "binary_sensor", device_id, CONDITIONS[condition_type][0]
    )


async def async_validate_condition_config(
    hass: HomeAssistant, config: ConfigType
) -> ConfigType:
    """Validate the config and check that the device still has the entity."""
    config = CONDITION_SCHEMA(config)
    if _entity_for(hass, config[CONF_DEVICE_ID], config[CONF_TYPE]) is None:
        raise InvalidDeviceAutomationConfig(
            f"Device {config[CONF_DEVICE_ID]} has no entity for {config[CONF_TYPE]}"
        )
    return config


async def async_get_conditions(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, str]]:
    """List the conditions of a Teams HA Link device."""
    return [
        {
            CONF_CONDITION: "device",
            CONF_DEVICE_ID: device_id,
            CONF_DOMAIN: DOMAIN,
            CONF_TYPE: condition_type,
        }
        for condition_type in CONDITIONS
        if _entity_for(hass, device_id, condition_type) is not None
    ]


@callback
def async_condition_from_config(
    hass: HomeAssistant, config: ConfigType
) -> condition.ConditionCheckerType:
    """Create a function that tests the condition."""
    device_id: str = config[CONF_DEVICE_ID]
    condition_type: str = config[CONF_TYPE]
    wanted = CONDITIONS[condition_type][1]

    def test(hass: HomeAssistant, variables: TemplateVarsType = None) -> bool:
        # Resolved on every check, so an entity rename is picked up without a reload.
        entity_id = _entity_for(hass, device_id, condition_type)
        return entity_id is not None and condition.state(hass, entity_id, wanted)

    return test
