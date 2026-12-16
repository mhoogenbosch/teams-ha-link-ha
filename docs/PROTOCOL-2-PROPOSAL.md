# Protocol 2 proposal

Status: proposal, not implemented. Phase 1 of this integration uses only what the app's
info protocol 1 publishes. The features below need new topics in the app first. Everything
stays under the app's own namespace `teamshalink/<device_id>/…`, every inbound payload
keeps a size limit and exact validation in the app, and the app still opens no ports and
holds no Home Assistant token.

The info message would announce protocol 2 and list the new capabilities in `features`,
so this integration can switch each one on only when the app supports it. Protocol 1
fields stay as they are.

## 1. Statistics backfill

Goal: meeting minutes and counts appear at the right hour in long-term statistics, also for
days the laptop was away, instead of as one jump at reconnect.

| Topic | Direction | Retained | Payload |
|---|---|---|---|
| `teamshalink/<id>/stats/hourly` | app → HA | yes | `{"from": "<ISO date>", "to": "<ISO date>", "hours": [{"start": "<ISO hour, UTC>", "minutes": n, "meetings": n}]}` covering the last 14 days, in chunks of at most 32 KiB |
| `teamshalink/<id>/stats/request` | HA → app | no | `{"since": "<ISO hour, UTC>"}`; the app answers on `stats/hourly` |

The integration imports the hours with `async_import_statistics` under its own statistic
ids, so the app's `total_increasing` sensors are left alone. A reset in the app is sent as
a `reset_at` field so the import can start a new series.

## 2. Toast with a camera image and buttons

Goal: `teams_ha_link.send_toast` with a title, message, optional camera snapshot and up to
three buttons, returning the chosen button as response data.

| Topic | Direction | Retained | Payload |
|---|---|---|---|
| `teamshalink/<id>/toast/rich` | HA → app | no | `{"id": "<uuid>", "title": "...", "message": "...", "image": "<base64 PNG/JPEG>", "buttons": [{"id": "open", "title": "Open door"}], "timeout": 30}`; at most 512 KiB, at most 3 buttons |
| `teamshalink/<id>/toast/result` | app → HA | no | `{"id": "<uuid>", "button": "open" \| null, "reason": "clicked" \| "dismissed" \| "timeout" \| "suppressed"}` |

The integration fetches the camera snapshot inside Home Assistant and sends bytes, never a
URL. The app decodes the image with a memory-safe decoder, runs nothing on a click, and
may answer `suppressed` while the screen is shared.

## 3. Managing app settings from Home Assistant

Goal: one options flow for home gateway MACs, auto-mute on lock, toast behaviour while
sharing and similar settings, for all PCs.

| Topic | Direction | Retained | Payload |
|---|---|---|---|
| `teamshalink/<id>/settings/state` | app → HA | yes | the current managed settings, never secrets: `{"revision": n, "home_gateways": [...], "auto_mute_on_lock": bool, ...}` |
| `teamshalink/<id>/settings/set` | HA → app | no | `{"revision": n, "changes": {...}}`, at most 4 KiB; the app validates every field and applies only a whitelist |
| `teamshalink/<id>/settings/result` | app → HA | no | `{"revision": n, "ok": bool, "errors": {"field": "reason"}}` |

The app shows a setting that is managed from Home Assistant as such in its own window and
lets the user turn remote management off. Broker credentials and TLS settings are never
remotely manageable.

## 4. Assist intents

Goal: "Zit Martijn in een meeting?" / "Is anyone in a call?".

No new app topic is strictly needed: the intents can answer from the existing
`in_meeting` entities and the person sensors. One optional addition makes the answers
richer:

| Topic | Direction | Retained | Payload |
|---|---|---|---|
| `teamshalink/<id>/meeting` | app → HA | yes | `{"since": "<ISO time>", "camera": bool, "muted": bool}` while in a meeting, empty when not |

With it, Assist can say how long a meeting has been going on.
