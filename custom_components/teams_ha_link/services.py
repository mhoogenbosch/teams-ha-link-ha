"""Actions of the integration: `send_toast` (#12), `show_popup` and `update_popup` (#101).

The target is one PC, picked as its device (this integration's device of the PC, the
same one that carries the device triggers). A device and not a config entry: a PC is a
device to the user, and the person entries of this integration would also show up in a
config entry picker. One PC and not a `target`: the action answers with the one button
that was clicked (or why the popup ended), which has no meaning for an area or several
PCs.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from functools import partial
import logging
from typing import Any, Final

import voluptuous as vol

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import slugify

from .const import CONF_DEVICE_ID, CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_PERSON
from .helpers import app_device_id_for_ha_device
from .popup import (
    CAP_POPUP_ACTIONS,
    CAP_POPUP_IMAGE,
    CAP_POPUP_KEEP_OPEN,
    CAP_POPUP_REFRESH,
    DEFAULT_KEEP_OPEN_TIME,
    DEFAULT_TIMEOUT as POPUP_DEFAULT_TIMEOUT,
    DEFAULT_WIDTH,
    IMAGE_BUDGET as POPUP_IMAGE_BUDGET,
    MAX_KEEP_OPEN_TIME,
    MAX_TIMEOUT as POPUP_MAX_TIMEOUT,
    MAX_WIDTH,
    MIN_KEEP_OPEN_TIME,
    MIN_TIMEOUT as POPUP_MIN_TIMEOUT,
    MIN_WIDTH,
    REFRESH_BUDGET,
    PopupButton,
    Popups,
    image_max_side,
    refresh_max_side,
    valid_path,
)
from .toast import (
    BUTTON_ID_RE,
    CAP_TOAST_RICH,
    DEFAULT_TIMEOUT,
    MAX_BUTTON_TITLE,
    MAX_BUTTONS,
    MAX_TIMEOUT,
    MIN_TIMEOUT,
    RichToasts,
    ToastButton,
    async_camera_snapshot,
)

_LOGGER = logging.getLogger(__name__)

SERVICE_SEND_TOAST: Final = "send_toast"
SERVICE_SHOW_POPUP: Final = "show_popup"
SERVICE_UPDATE_POPUP: Final = "update_popup"
ATTR_DEVICE_ID: Final = "device_id"
ATTR_MESSAGE: Final = "message"
ATTR_TITLE: Final = "title"
ATTR_CAMERA: Final = "camera"
ATTR_BUTTONS: Final = "buttons"
ATTR_TIMEOUT: Final = "timeout"
ATTR_WIDTH: Final = "width"
ATTR_PATH: Final = "path"
ATTR_CONFIRM: Final = "confirm"
ATTR_REFRESH: Final = "refresh"
ATTR_KEEP_OPEN: Final = "keep_open"
ATTR_KEEP_OPEN_TIME: Final = "keep_open_time"
ATTR_POPUP_ID: Final = "popup_id"
ATTR_BUTTON: Final = "button"
ATTR_SUCCESS: Final = "success"


def _button(value: Any, schema: vol.Schema | None = None) -> dict[str, Any]:
    """Accept a button as a plain title, or as `{"title", "id"?}`.

    An empty, blank or null id counts as no id: the id is then made from the title. The
    editor leaves a cleared field out, but YAML or a template may still send `""`.
    """
    if isinstance(value, str):
        value = {"title": value}
    if isinstance(value, dict) and "id" in value:
        button_id = value["id"]
        if button_id is None or (isinstance(button_id, str) and not button_id.strip()):
            value = {k: v for k, v in value.items() if k != "id"}
    return (schema or _BUTTON_SCHEMA)(value)


def _popup_button(value: Any) -> dict[str, Any]:
    """Accept a button of a popup: like a toast's, with `confirm`, `path`, `keep_open`."""
    return _button(value, _POPUP_BUTTON_SCHEMA)


def _path(value: Any) -> str | None:
    """Accept the path of a Home Assistant page; empty or null means none."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or not valid_path(value):
        raise vol.Invalid(
            "a page is a path in Home Assistant such as /lovelace/door, not an address"
        )
    return value


def _button_title(value: Any) -> str:
    """Return the title on one line, cut to what the app shows.

    Like the title and the message of the toast (and like the app itself), a text that
    is too long is cut, not refused. Only an empty title is refused.
    """
    title = " ".join(cv.string(value).split())[:MAX_BUTTON_TITLE].rstrip()
    if not title:
        raise vol.Invalid("a button needs a title")
    return title


def _button_id(value: Any) -> str:
    value = cv.string(value)
    if not BUTTON_ID_RE.fullmatch(value):
        raise vol.Invalid("a button id is 1-32 of a-z, 0-9 and _")
    return value


def _camera(value: Any) -> str | None:
    """Accept a camera entity; empty or `none` (from a template) means no picture."""
    if value is None or (
        isinstance(value, str) and value.strip().lower() in ("", "none")
    ):
        return None
    return cv.entity_domain("camera")(value)


_BUTTON_SCHEMA = vol.Schema(
    {vol.Required("title"): _button_title, vol.Optional("id"): _button_id}
)
_POPUP_BUTTON_SCHEMA = _BUTTON_SCHEMA.extend(
    {
        vol.Optional(ATTR_CONFIRM, default=False): cv.boolean,
        vol.Optional(ATTR_PATH): _path,
        vol.Optional(ATTR_KEEP_OPEN, default=False): cv.boolean,
    }
)

SEND_TOAST_SCHEMA: Final = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required(ATTR_MESSAGE): cv.string,
        vol.Optional(ATTR_TITLE): cv.string,
        vol.Optional(ATTR_CAMERA): _camera,
        vol.Optional(ATTR_BUTTONS, default=list): vol.All(
            cv.ensure_list, vol.Length(max=MAX_BUTTONS), [_button]
        ),
        vol.Optional(ATTR_TIMEOUT, default=DEFAULT_TIMEOUT): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_TIMEOUT, max=MAX_TIMEOUT)
        ),
    }
)


SHOW_POPUP_SCHEMA: Final = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Optional(ATTR_TITLE): cv.string,
        # Required: a popup without a picture has no use (a toast does that).
        vol.Required(ATTR_CAMERA): cv.entity_domain("camera"),
        vol.Optional(ATTR_TIMEOUT, default=POPUP_DEFAULT_TIMEOUT): vol.All(
            vol.Coerce(int), vol.Range(min=POPUP_MIN_TIMEOUT, max=POPUP_MAX_TIMEOUT)
        ),
        vol.Optional(ATTR_WIDTH, default=DEFAULT_WIDTH): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_WIDTH, max=MAX_WIDTH)
        ),
        vol.Optional(ATTR_PATH): _path,
        vol.Optional(ATTR_BUTTONS, default=list): vol.All(
            cv.ensure_list, vol.Length(max=MAX_BUTTONS), [_popup_button]
        ),
        vol.Optional(ATTR_REFRESH, default=False): cv.boolean,
        vol.Optional(ATTR_KEEP_OPEN_TIME, default=DEFAULT_KEEP_OPEN_TIME): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_KEEP_OPEN_TIME, max=MAX_KEEP_OPEN_TIME)
        ),
    }
)


UPDATE_POPUP_SCHEMA: Final = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required(ATTR_POPUP_ID): cv.string,
        vol.Required(ATTR_SUCCESS): cv.boolean,
        vol.Optional(ATTR_MESSAGE): vol.Any(None, cv.string),
        vol.Optional(ATTR_BUTTON): vol.Any(None, _button_id),
    }
)


def toast_buttons(raw: list[dict[str, Any]]) -> list[ToastButton]:
    """Return the buttons with an id each: the given one, else made from the title.

    "Open door" becomes `open_door`; a title without letters or digits becomes
    `button_<n>`. A made id that is already taken gets `_2`, `_3`. Two equal given ids
    are refused.
    """
    given = [b["id"] for b in raw if "id" in b]
    if len(given) != len(set(given)):
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="duplicate_button_id"
        )
    taken = set(given)
    buttons: list[ToastButton] = []
    for number, item in enumerate(raw, start=1):
        button_id = item.get("id")
        if button_id is None:
            # slugify gives "unknown" for a title without letters or digits.
            title = item["title"]
            base = (
                slugify(title)[:28].strip("_") if any(map(str.isalnum, title)) else ""
            )
            if not BUTTON_ID_RE.fullmatch(base):
                base = f"button_{number}"
            button_id, suffix = base, 2
            while button_id in taken:
                button_id = f"{base}_{suffix}"
                suffix += 1
            taken.add(button_id)
        buttons.append(ToastButton(button_id, item["title"]))
    return buttons


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions (once, in async_setup)."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_SEND_TOAST,
        _async_send_toast,
        schema=SEND_TOAST_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SHOW_POPUP,
        _async_show_popup,
        schema=SHOW_POPUP_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_UPDATE_POPUP, _async_update_popup, schema=UPDATE_POPUP_SCHEMA
    )


def _toasts_for_device(
    hass: HomeAssistant, ha_device_id: str, *, before: RichToasts | None = None
) -> tuple[str, RichToasts]:
    """Return the PC's title and its rich toasts, or raise a translated error."""
    return _listener_for_device(
        hass,
        ha_device_id,
        attr="toasts",
        capability=CAP_TOAST_RICH,
        unsupported_key="toast_rich_unsupported",
        before=before,
    )


def _popups_for_device(
    hass: HomeAssistant,
    ha_device_id: str,
    *,
    actions: bool = False,
    refresh: bool = False,
    before: Popups | None = None,
) -> tuple[str, Popups]:
    """Return the PC's title and its camera popups, or raise a translated error.

    `actions`: the popup has buttons or a page, which an older app would refuse.
    `refresh`: it gets newer pictures, which an older app would ignore.
    """
    found = _listener_for_device(
        hass,
        ha_device_id,
        attr="popups",
        capability=CAP_POPUP_IMAGE,
        unsupported_key="popup_image_unsupported",
        before=before,
    )
    for wanted, capability, unsupported_key in (
        (actions, CAP_POPUP_ACTIONS, "popup_actions_unsupported"),
        (refresh, CAP_POPUP_REFRESH, "popup_refresh_unsupported"),
    ):
        if wanted:
            found = _listener_for_device(
                hass,
                ha_device_id,
                attr="popups",
                capability=capability,
                unsupported_key=unsupported_key,
                before=before,
            )
    return found


def _keeps_popups_open(hass: HomeAssistant, ha_device_id: str, before: Popups) -> bool:
    """Return whether the PC's app can leave a popup open after a click."""
    try:
        _listener_for_device(
            hass,
            ha_device_id,
            attr="popups",
            capability=CAP_POPUP_KEEP_OPEN,
            unsupported_key="popup_actions_unsupported",
            before=before,
        )
    except ServiceValidationError:
        return False
    return True


def _listener_for_device[T: (RichToasts, Popups)](
    hass: HomeAssistant,
    ha_device_id: str,
    *,
    attr: str,
    capability: str,
    unsupported_key: str,
    before: T | None,
) -> tuple[str, T]:
    """Return the PC's title and its listener `attr`, or raise a translated error.

    `before`: the listener found before the snapshot. If the entry was reloaded meanwhile,
    the new one may not have the app's info yet; that is no proof of an old app.
    """
    device_id = app_device_id_for_ha_device(hass, ha_device_id)
    if device_id is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="unknown_pc"
        )
    for entry in hass.config_entries.async_entries(DOMAIN):
        if (
            entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_PERSON
            or entry.data.get(CONF_DEVICE_ID) != device_id
        ):
            continue
        data = entry.runtime_data if entry.state is ConfigEntryState.LOADED else None
        listener: T | None = getattr(data, attr) if data is not None else None
        if data is None or listener is None:
            break
        if data.info is None and before is not None and listener is not before:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pc_reloaded",
                translation_placeholders={"pc": entry.title},
            )
        if data.info is None or capability not in data.info.features:
            # No info yet (app never seen since the start, or cleared), or an app without
            # the capability: it would ignore the topic, and the action would only time
            # out.
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=unsupported_key,
                translation_placeholders={"pc": entry.title},
            )
        if listener.online is False:
            # A state of the PC, not a mistake in the call.
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pc_offline",
                translation_placeholders={"pc": entry.title},
            )
        return entry.title, listener
    # A state of the entry, not a mistake in the call; the same type as the refusal of a
    # stopped listener in RichToasts.async_send.
    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="pc_not_loaded")


async def _async_send_toast(call: ServiceCall) -> ServiceResponse:
    """Send a rich toast; with response data, wait for its one answer."""
    hass = call.hass
    message: str = call.data[ATTR_MESSAGE]
    if not message.strip():
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="empty_toast_message"
        )
    buttons = toast_buttons(call.data[ATTR_BUTTONS])
    title, toasts = _toasts_for_device(hass, call.data[ATTR_DEVICE_ID])
    if not mqtt.is_connected(hass):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="mqtt_not_connected"
        )

    image: bytes | None = None
    if camera := call.data.get(ATTR_CAMERA):
        if (
            hass.states.get(camera) is None
            and er.async_get(hass).async_get(camera) is None
        ):
            # A typo or a removed camera: say so instead of a toast without picture. A
            # camera that exists but fails still gets the toast without picture.
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="camera_not_found",
                translation_placeholders={"camera": camera},
            )
        try:
            image = await async_camera_snapshot(hass, camera)
        except HomeAssistantError as err:
            # A doorbell toast without the picture beats no toast at all.
            _LOGGER.warning(
                "No image from %s for the toast on %s, sending it without: %s",
                camera,
                title,
                err,
            )
        # The entry may have been unloaded or reloaded during the snapshot: look the PC
        # up again, so the toast goes through the listener that is loaded now.
        title, toasts = _toasts_for_device(
            hass, call.data[ATTR_DEVICE_ID], before=toasts
        )

    future = await toasts.async_send(
        message,
        call.data.get(ATTR_TITLE),
        buttons,
        call.data[ATTR_TIMEOUT],
        image,
    )
    # The picture is in the published payload now; do not keep it while waiting.
    del image
    if not call.return_response:
        # The answer still arrives as the event teams_ha_link_toast_result.
        return None
    # Shielded: a stopped script does not end the toast; its answer still fires the event.
    result = await asyncio.shield(future)
    return result.as_dict()


async def _async_show_popup(call: ServiceCall) -> ServiceResponse:
    """Show a camera popup; with response data, wait for its one answer."""
    hass = call.hass
    camera: str = call.data[ATTR_CAMERA]
    width: int = call.data[ATTR_WIDTH]
    path: str | None = call.data.get(ATTR_PATH)
    raw_buttons = call.data[ATTR_BUTTONS]
    buttons = [
        PopupButton(
            made.id,
            made.title,
            raw[ATTR_CONFIRM],
            raw.get(ATTR_PATH),
            raw[ATTR_KEEP_OPEN],
        )
        for made, raw in zip(toast_buttons(raw_buttons), raw_buttons, strict=True)
    ]
    actions = bool(buttons) or path is not None
    refresh: bool = call.data[ATTR_REFRESH]
    title, popups = _popups_for_device(
        hass, call.data[ATTR_DEVICE_ID], actions=actions, refresh=refresh
    )
    if not mqtt.is_connected(hass):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="mqtt_not_connected"
        )
    if hass.states.get(camera) is None and er.async_get(hass).async_get(camera) is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="camera_not_found",
            translation_placeholders={"camera": camera},
        )
    try:
        image = await async_camera_snapshot(
            hass, camera, max_side=image_max_side(width), budget=POPUP_IMAGE_BUDGET
        )
    except HomeAssistantError as err:
        # Unlike a toast, a popup without its picture has nothing to show.
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="popup_no_image",
            translation_placeholders={"camera": camera, "pc": title},
        ) from err
    # The entry may have been unloaded or reloaded during the snapshot: look the PC up
    # again, so the popup goes through the listener that is loaded now.
    title, popups = _popups_for_device(
        hass,
        call.data[ATTR_DEVICE_ID],
        actions=actions,
        refresh=refresh,
        before=popups,
    )
    if any(button.keep_open for button in buttons) and not _keeps_popups_open(
        hass, call.data[ATTR_DEVICE_ID], popups
    ):
        # An older app refuses the field. The click matters more than what comes after it:
        # the popup closes then, as it always did.
        _LOGGER.debug("The app on %s cannot leave a popup open after a click", title)
        buttons = [replace(button, keep_open=False) for button in buttons]

    future = await popups.async_send(
        call.data.get(ATTR_TITLE),
        image,
        call.data[ATTR_TIMEOUT],
        width,
        path=path,
        buttons=buttons,
        keep_open_time=call.data[ATTR_KEEP_OPEN_TIME],
        refresh=partial(
            async_camera_snapshot,
            hass,
            camera,
            max_side=refresh_max_side(width),
            budget=REFRESH_BUDGET,
        )
        if refresh
        else None,
    )
    # The picture is in the published payload now; do not keep it while waiting.
    del image
    if not call.return_response:
        # The answer still arrives as the event teams_ha_link_popup_result.
        return None
    # Shielded: a stopped script does not end the popup; its answer still fires the event.
    result = await asyncio.shield(future)
    return result.as_dict()


async def _async_update_popup(call: ServiceCall) -> None:
    """Show on an open popup what came of a clicked button (`keep_open`).

    A popup that closed meanwhile is normal (the user closed it, a newer one came, an older
    app closed it at the click), so that is no error: the automation goes on.
    """
    hass = call.hass
    device_id = app_device_id_for_ha_device(hass, call.data[ATTR_DEVICE_ID])
    if device_id is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="unknown_pc"
        )
    popups: Popups | None = next(
        (
            entry.runtime_data.popups
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_PERSON
            and entry.data.get(CONF_DEVICE_ID) == device_id
            and entry.state is ConfigEntryState.LOADED
        ),
        None,
    )
    sent = popups is not None and await popups.async_feedback(
        call.data[ATTR_POPUP_ID],
        call.data.get(ATTR_BUTTON),
        call.data[ATTR_SUCCESS],
        call.data.get(ATTR_MESSAGE),
    )
    if not sent:
        _LOGGER.debug("No open popup with a clicked button to update")
