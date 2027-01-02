# Protocol 2 proposal

Status: designed here, built in the Teams HA Link app release after v0.1.4 (app issue #59).
The integration recognises it by the capabilities in `info.features`, not by a version
number. Phase 1 of this integration (v0.1.2) uses only what
the app's info protocol 1 publishes. Everything stays under the app's own namespace
`teamshalink/<device_id>/…`, every inbound payload keeps a size limit and exact validation
in the app, and the app still opens no ports and holds no Home Assistant token.

Each section below gives the design, then **As built** with the places where the app
differs from it. The app is leading; this document follows it.

## 0. Versioning: capabilities, not a protocol number

The original idea was that the info message announces protocol 2. **As built:** `protocol`
stays `1`. The integration v0.1.2 accepts only `protocol == 1` and would otherwise create
the repair "unsupported protocol" and stop discovering new PCs. The layout of `info` does
not change; the new functions are announced as capabilities in `features`, after the entity
keys: `stats_hourly`, `toast_rich`, `managed_settings`, `ha_discovery_setting`, `meeting`,
and (only from the app's installed copy) `update_install` (section 5).
The integration switches each function on only when its capability is listed. Protocol 1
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

**As built** (capability `stats_hourly`):

- One message, no chunks: a retained topic keeps only its last message. The fullest window
  fits in 32 KiB.
- `from` and `to` are whole UTC hours, not dates, and only finished hours are sent (`to` =
  start of the hour in progress). An hour in `from..to` that is not listed had no meeting
  time.
- `minutes` is rounded per hour; a meeting counts in the hour in which it reaches 60 s.
- `since` narrows the window of the answer, which is retained too; `from` says what it
  covers.
- The integration (`history.py`, issue #11) stores the hours as external statistics
  (`async_add_external_statistics`), and only ever appends hours after the last stored one.
  So a reset or a new installation of the app cannot wipe history and `reset_at` is not
  needed. It does not send `stats/request`: the app publishes the full window after every
  connect and every hour.
- `stats/request` is exactly `{"since": "<RFC 3339 on a whole UTC hour>"}`, at most 256
  bytes, rate limited.

## 2. Toast with a camera image and buttons

Goal: `teams_ha_link.send_toast` with a title, message, optional camera snapshot and up to
three buttons, returning the chosen button as response data.

| Topic | Direction | Retained | Payload |
|---|---|---|---|
| `teamshalink/<id>/toast/rich` | HA → app | no | `{"id": "<uuid>", "title": "...", "message": "...", "image": "<base64 PNG/JPEG>", "buttons": [{"id": "open", "title": "Open door"}], "timeout": 30}`; at most 512 KiB, at most 3 buttons |
| `teamshalink/<id>/toast/result` | app → HA | no | `{"id": "<uuid>", "button": "open" \| null, "reason": "clicked" \| "dismissed" \| "timeout" \| "suppressed"}` |

The integration fetches the camera snapshot inside Home Assistant and sends bytes, never a
URL. The app decodes the image with a memory-safe decoder and runs nothing on a click.

**As built** (capability `toast_rich`):

- Limits:
  - `id` is 1–64 of `A-Z a-z 0-9 _ -`;
  - button ids are 1–32 of `a-z 0-9 _`, unique;
  - button titles are at most 40 characters;
  - `timeout` is 5–300 s, default 30;
  - the image is at most 384 KiB decoded, 4096 × 4096 and 4 megapixels. The app scales it
    to at most 768 px and shows a fresh PNG.
- Reasons:
  - **`invalid`**: a request with a readable `id` was refused.
  - **`duplicate`**: a toast with this `id` is still waiting. **The integration ignores
    this answer**, because the waiting toast answers for itself.
  - **`clicked`** with `button: null` is a click on the toast itself.
  - **`suppressed`** is anything not shown: notifications off for the app, the rate limit,
    5 toasts already waiting, Windows refused it, or the app quit while it waited. The app
    cannot detect screen sharing, so it does not suppress then.
- Answers without a shown toast are rate limited. `toast/result` is not retained, so an
  answer is lost while Home Assistant is offline.
- Since app 0.7.3 an answer `clicked` also has `elapsed_ms`, so a click that arrives late can be
  refused ([toast.md](toast.md#a-click-that-comes-too-late)). It needs no capability.
- Every rich toast uses the long Windows duration (`duration="long"`, about 25 s as a
  banner), also one with buttons. The app deliberately does not use `scenario="reminder"`:
  that breaks through Do not disturb, also while presenting or sharing the screen. With Do
  not disturb on, the toast goes straight to the notification centre. A click from the
  notification centre may not reach the app, so the answer is then more often `timeout`.
- A repeated `id` that is still waiting is `duplicate` also when the rate limit is reached.
- **Privacy:** the picture also appears while the screen is shared, and possibly on the
  lock screen. The integration should advise (or offer) a check on `in_meeting` and
  `session_locked` before it sends a camera picture.

**Integration side as built** (#12): the action `teams_ha_link.send_toast` with
`device_id`, `message`, `title`, `camera`, `buttons` and `timeout`. Each call gets a
fresh id (32 hex characters) and waits at most the toast's timeout plus 15 s (45 s with
a picture: the app's image check), then answers `no_answer`: a request over the app's
pre-limit gets no answer at all. The answer is only as trustworthy as the broker's ACL. The
snapshot is re-encoded as a JPEG of at most 768 px and 256 KiB. Every toast ends in one
answer, returned as response data and fired as the event `teams_ha_link_toast_result`;
`duplicate` is ignored and a late answer is dropped. See the README.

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

**As built** (capabilities `managed_settings` and `ha_discovery_setting`):

- **Only `ha_discovery` is managed** (app issue #70). With it off, the app publishes no MQTT
  discovery configs and clears its own, so this integration can own the entities (#23).
  Everything else is refused as `not_allowed`:
  - `home_gateways` (the home networks stay local, and their MAC addresses are not in the
    state, so they never go to the broker);
  - `auto_mute_on_lock` (does not exist in the app);
  - broker, credential and TLS settings.
- `settings/state` is `{"revision", "remote_allowed", "ha_discovery"}`. `remote_allowed` is
  false when the user turned remote management off; requests then get `remote_disabled`.
- **Every change is confirmed on the PC.** The app shows a notification (`duration="long"`,
  no reminder) with Allow / Decline / Don't ask again, one question at a time. The question
  waits about 25 seconds, as long as the banner: a click from the notification centre may
  not reach the app, so a later click must not count as a refusal.
  - It answers `pending` at once. `pending` means: this request is being asked and gets a
    final answer.
  - Another request while a question is open gets **`busy`** and no later answer. The
    integration learns that the open question is over from the final answer to the first
    request, or from a change of `settings/state`.
  - After Allow it answers `ok: true` with the new revision.
  - Decline, closing the notification (the X) or the timeout give `declined`.
  - A click on the notification itself (not on a button) is not a refusal: the question
    ends as `declined` without counting for the cool-down or the limit. The same holds when
    the app quits while a question is open.
  - **Don't ask again** gives `declined` and turns remote management off
    (`remote_allowed: false` in the state).
  - **Cool-down:** after a question that was declined, closed with the X or not answered,
    every valid change is `declined` at once, without a notification, for 10 minutes.
    Invalid requests still get their field errors, and a request that changes nothing still
    gets `ok`. After 3 such questions (Decline, X and time-outs all count; a click on the
    notification itself and quitting the app do not) the app asks nothing more until it
    restarts, or until the user turns "Home Assistant may turn MQTT discovery on or off" off
    and on again in the app's window. This protects the user against a stream of questions
    (prompt fatigue).
  - A change of MQTT discovery or of remote management in the app's window closes an open
    question at once: `revision: stale` or `request: remote_disabled`.
- A request is applied completely or not at all, and only at the current `revision`, which
  is checked again at Allow.
- Reasons in `errors`:
  - `revision: stale`;
  - `changes: empty`;
  - `changes: invalid` (a key that is not a setting name);
  - `<field>: invalid` (wrong type);
  - `<field>: not_allowed`;
  - `request: invalid`, `request: pending`, `request: busy`, `request: declined`,
    `request: remote_disabled`.
- `revision` in the result is the current revision after the request.
- **Agreement for this integration:**
  - It asks for `ha_discovery: false` only to take over the entities, and expects
    `pending` first.
  - After `ok: true` it checks `settings/state` (`ha_discovery: false`) before it acts on
    the change.
  - After `declined` it does not ask again at once, and after `busy` it waits for the open
    question to end. With `remote_allowed: false` it stops asking.
  - If the state later says `ha_discovery: true` (the user turned it back on in the app),
    the integration **respects** that: it shows a repair that explains the double entities.
  - It **never** turns it off again on its own.

## 4. Assist intents

Goal: "Zit Martijn in een meeting?" / "Is anyone in a call?".

No new app topic is strictly needed: the intents can answer from the existing
`in_meeting` entities and the person sensors. One optional addition makes the answers
richer:

| Topic | Direction | Retained | Payload |
|---|---|---|---|
| `teamshalink/<id>/meeting` | app → HA | yes | `{"since": "<ISO time>", "camera": bool \| null, "muted": bool \| null}` while in a meeting, empty when not |

With it, Assist can say how long a meeting has been going on.

**As built** (capability `meeting`):

- `since` is the wall-clock time in UTC (RFC 3339, whole seconds) at which the app
  confirmed the meeting: a few seconds after the real start (the debounce of about 2 s plus
  up to one sample interval). It is fixed for the whole meeting, so the time since then
  includes sleep of the PC.
- `camera` and `muted` are **nullable**: `null` while Teams does not show them.
- The topic is empty outside a meeting and after a normal quit. After a crash or power loss
  the last message stays retained until the next connect. **`meeting` is therefore only
  valid while `availability` is `online`.**
- No title and no participants.
- The integration (`assist.py`, `llm.py`, issue #15) answers the intent
  `TeamsHaLinkInMeeting` from the person sensors, with the duration from `since`. An
  integration cannot bring its own sentences; see [Assist](assist.md).

## 5. Install requests from the update entity

Goal: the companion's update entity gets an **Install** button that asks the app to look for
the update now (app issue #94). Home Assistant can never install by itself.

**As built** (capability `update_install`, app PR #103):

| Topic | Direction | Retained | Payload |
|---|---|---|---|
| `teamshalink/<id>/update/install` | HA → app | no (retained is ignored) | `{"id": "<1-64 of A-Za-z0-9_->"}`, at most 256 bytes, nothing else |
| `teamshalink/<id>/update/result` | app → HA | no | `{"id", "result", "reason", "version"}` |

- Only the app's installed copy announces the capability; any other copy answers a request
  with `refused` / `not_available`.
- No URL, file or version in the request: the app asks GitHub itself and verifies the
  download through its own chain.
- What follows depends on the app's **Updates** setting (`update_mode`, not changeable over
  MQTT): `auto` checks now and installs the verified update at the next quiet moment
  (`waiting`); `ask` checks now and shows the Install/Later question on the PC (`asked`);
  `off` refuses (`disabled`).
- Answers: `checking` first when the check starts (another answer follows), then one final
  `result`: `up_to_date`, `waiting` (+ `version`), `asked` (+ `version`), `failed`,
  `disabled`, or `refused` with `reason` `busy`, `rate_limited`, `not_available` or
  `version_refused`. `reason` and `version` are `null` otherwise.
- Rate limit in the app: 3 requests, then one per 10 minutes.
- The integration (`install.py`) sends one request at a time per PC, waits 30 s for the
  first answer and 600 s for the final one after `checking`, and shows the last answer in
  the entity attribute `install_result`. `waiting` and `asked` end the action normally;
  every other answer, an offline PC and no answer are translated errors.
