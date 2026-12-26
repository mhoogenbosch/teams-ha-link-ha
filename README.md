# Teams HA Link for Home Assistant

A small companion integration for the Windows tray app
[Teams HA Link](https://github.com/mhoogenbosch/teams-ha-link).

How it fits together: the app on the PC → your MQTT broker → this integration in Home
Assistant. MQTT stays the transport between the app and the broker. The app also works
without this integration: then Home Assistant picks up its entities through MQTT Discovery
(the app's setting **Create the entities with MQTT discovery**, on by default). This
integration adds the features below, and with app 0.2.0 or newer it can take over the
PC's entities as one device per PC, keeping every entity_id, its history and statistics
(see [One device per PC](#one-device-per-pc-migration)). The app's manual explains the PC
side: [English](https://github.com/mhoogenbosch/teams-ha-link/blob/main/docs/manual.en.md) ·
[Nederlands](https://github.com/mhoogenbosch/teams-ha-link/blob/main/docs/handleiding.nl.md).

> Teams HA Link is not affiliated with, endorsed by or sponsored by Microsoft.
> "Microsoft Teams" is a trademark of Microsoft Corporation.

## What it adds

- **Automatic discovery.** Every PC running the app announces itself on MQTT. Home
  Assistant shows it under *Discovered*; one click adds it. You can also add a PC by hand
  and pick it from the list of PCs seen on MQTT.
- **Update check.** An update entity per PC shows the installed app version next to the
  latest release on GitHub. It checks GitHub at most every six hours, without an account
  or token. Drafts and pre-releases are ignored. The app updates itself: from version 0.2.2
  on (install 0.2.2 once by hand if the PC runs 0.2.1 or older), the installed app installs
  signed releases on its own, never during a meeting or call, or asks first, as set on the
  PC (see the app's manual, "Updating"). With an app that offers it (capability
  `update_install`, only its installed copy), the entity also gets **Install**: see
  [Install from Home Assistant](#install-from-home-assistant).
- **Repairs.** Home Assistant raises a repair issue when a PC runs an app that is a minor
  version (or more) behind (it points to the app's own updater: the **Install** button of
  the update entity when the app offers it, otherwise one manual install of the latest
  release, after which the app updates itself), and when the app speaks a newer protocol than this
  integration understands. When a PC removes the app (**Remove app data** clears its
  info message on MQTT and nothing new arrives within 45 seconds), a repair offers to
  remove that PC's integration entry; it asks for confirmation first and clears itself if
  the PC comes back. A PC that is merely offline, or one whose info message is missing at
  startup, never raises it. A PC that was never added disappears from *Discovered*, as
  long as Home Assistant is connected to the broker when the PC clears its info.
- **Automation triggers and conditions.** In the automation editor, pick the PC's
  companion device and choose *Meeting started*, *Meeting ended*, *Camera switched
  on/off*, *Muted* or *Unmuted*, or the matching conditions. Triggers fire only on a
  real change between on and off. A sensor coming back from `unknown` (for example after
  a restart) does not count as a meeting starting, and *Meeting ended* does not fire when
  the PC goes offline during a meeting (on, then unavailable, then off).
- **"In a meeting on any device" per person.** Add a person, choose their PCs (say a work
  laptop and a home desktop) and you get
  `binary_sensor.<person>_in_meeting_on_any_device`. It is on when any of those PCs is in
  a meeting, off when at least one PC says no and none says yes, and unknown only when
  none of the PCs gives an answer. Unknown is not the same as "no".
- **Diagnostics.** The *Download diagnostics* button gives the app's info message (its
  checked fields only), the latest release and the state of all the PC's entities. PC
  names, device names (also the sound device's `device_name`), person names and device ids
  are removed, also inside entity ids
  (values of one or two characters are only removed from name fields, not from other text).
- **Toast with a camera picture and buttons.** The action `teams_ha_link.send_toast`
  shows a toast with an optional camera snapshot and up to three buttons, and returns the
  clicked button (app 0.2.0 or newer); see
  [Toast with a camera picture and buttons](#toast-with-a-camera-picture-and-buttons).
- **Camera popup.** The action `teams_ha_link.show_popup` shows a window with a large
  camera picture in the bottom-right corner of the PC (app #101), in a width you choose; it
  never takes the focus and the app keeps it away while you share your screen in Teams (as
  far as it can see that); see
  [Camera popup](#camera-popup).
- **Audio output.** With an app that has it (app #4), the PC's sensor *Audio output*
  says where the sound of calls goes: `headset`, `speakers`, `other` or `unknown`, and,
  only when turned on in the app (off by default), the sound device's name as the
  attribute `device_name`; see
  [Audio output](#audio-output).
- **Idle minutes.** With an app that has it (app #5), the PC's sensor *Idle minutes* counts
  the whole minutes since the last keyboard, mouse, touch or pen input; see
  [Idle minutes](#idle-minutes).
- **Screen sharing.** With an app that has it (app #3), the PC's sensor *Screen sharing*
  is on while you share your screen in Teams; meanwhile the app holds toasts back, see
  [Screen sharing](#screen-sharing).
- **Blueprints.** Two ready-made automation blueprints (do-not-disturb lamp, lower media
  volume during meetings) to import with one click; see [Blueprints](#blueprints).
- **Brand images.** The integration ships its own icon and logo in
  `custom_components/teams_ha_link/brand/` (supported since Home Assistant 2026.3), so it
  shows up with the right artwork without an entry in the brands repository. The images
  are rendered from the app's artwork with `scripts/render_brand.py`.
- Dutch and English throughout.

### Devices

Since Home Assistant 2026.10 a device can belong to only one integration. The device that
MQTT Discovery creates for the app belongs to the MQTT integration, so this integration
adds a small **companion device** per PC, called "Teams HA Link (*PC name*) companion".
It holds the update entity and the automation triggers and conditions, and it is linked to
the app's MQTT device ("connected via"). Its device page shows the app version as the
software version and the architecture as the hardware version. The app's own entities
stay on the MQTT device.

### One device per PC (migration)

With an app that supports it (protocol 2, managed settings), the integration can own the
PC's entities itself, so the PC becomes **one device** under Teams HA Link instead of an
MQTT device plus a companion device.

- **Only on your click.** A repair "Move the entities of *PC* to this integration" appears.
  Nothing changes until you click **Submit** there. Make a backup of Home Assistant first.
- **Allow it on the PC.** Home Assistant then asks the app to turn its MQTT discovery
  off. Go to the PC right away and click **Allow** in the notification; it waits about 25
  seconds. After a refusal, or no answer in time, the app asks nothing for 10 minutes;
  after three refusals not until it restarts, or until you turn *Home Assistant may turn
  MQTT discovery on or off* off and on again in the app's window.
- **What stays the same.** Every entity keeps its entity_id and its registry entry, so
  history, long-term statistics, dashboards, and automations on the entities keep
  working. Names, icons, areas, labels, categories, aliases, voice assistant exposure,
  display precision, and entities you disabled or hid stay as they were. The companion
  device becomes the PC's device and keeps its id; it takes over the area, name and labels
  of the MQTT device (an area or label you removed meanwhile is skipped). A name you gave
  the companion device itself stays if the MQTT device had none. A PC device you disabled
  stays disabled.
- **What changes.** The MQTT device goes away. **Automations and scripts with a device
  trigger, condition or action on that old MQTT device stop working**; the repair lists
  the ones it finds. Pick the PC's device (or its entities) again in those. Entity names
  you did not change follow the integration's translations (for example Dutch).
- An interrupted migration (a restart, a late answer of the app, an error) continues by
  itself: on the next message of the app, after a minute and then less often (up to once
  an hour), or on the next start. Nothing is removed or moved while the app's MQTT
  discovery is on.
- **A migration that keeps waiting.** Entities that MQTT still has loaded are never
  removed. If the app has discovery off but MQTT keeps entities of the PC loaded for
  more than about a quarter of an hour, the repair "Moving the entities of *PC* waits
  for MQTT" lists them. Usually a retained discovery config of the app was not cleared
  on the broker (see the `write` rule under [Broker security](#broker-security)), or a
  second app publishes with the same device id. The way out: turn **Create the entities with MQTT
  discovery** on and off again in the app's window, so the app clears its discovery configs once more; or
  clear the leftover retained configs
  (`homeassistant/<component>/teamshalink_<device_id>/<key>/config`) on the broker
  yourself, for example with MQTT Explorer. The migration then continues by itself, at
  the latest within an hour.
- A PC whose app has MQTT discovery already off gets its entities from this integration
  right away, without a question. Its earlier MQTT entities keep their entity_id,
  registry id and settings here too, as long as Home Assistant still knows them as
  removed entities.
- **Do not turn MQTT discovery off in the app's window yourself; use the repair.** If it
  happens while Home Assistant runs, MQTT removes the app's device before the
  integration can read it: the device's area, name, labels and "disabled" are lost
  (entities that were only disabled through the device come back enabled). The
  entities themselves keep their entity_id, registry id and settings. Set the device's
  area, name and labels again on the PC's device afterwards.
- No migration is offered while the app lists entities this version does not know:
  update the integration first, or they would be lost.
- **Back to MQTT.** If MQTT discovery is turned back on in the app, the PC has its
  entities twice; a repair explains it and offers to ask the app again. Removing the PC's
  integration entry asks the app to turn MQTT discovery back on (allow it on the PC), so
  the PC does not end up without entities; otherwise turn it on in the app's window.
  MQTT then creates **new** entities: with the app's entity_ids, but without the old
  registry ids and without your settings (names, areas, labels, exposure). To get
  everything back as it was, restore the backup you made before the migration instead.
- **Unknown values.** An entity of this integration shows `unknown` for a value it cannot
  read. The app's MQTT binary sensors kept their previous state in that case.

## Requirements

- Home Assistant 2026.10 or newer, with the MQTT integration set up.
- Teams HA Link 0.1 or newer on each PC, connected to the same MQTT broker. The newest
  features need app 0.3.0 or newer: the sensors [Audio output](#audio-output),
  [Idle minutes](#idle-minutes) and [Screen sharing](#screen-sharing), the
  [Camera popup](#camera-popup) and [Install from Home Assistant](#install-from-home-assistant).
  With an older app they are simply not there (the popup action stops with a clear error).

## Installation (HACS custom repository)

1. In Home Assistant, open **HACS**.
2. Open the menu (three dots, top right) and choose **Custom repositories**.
3. Add `https://github.com/mhoogenbosch/teams-ha-link-ha` with type **Integration**.
4. Search for **Teams HA Link** in HACS, open it and choose **Download**.
5. Restart Home Assistant.
6. Running PCs now appear under **Settings → Devices & services → Discovered**. Or choose
   **Add integration → Teams HA Link → A PC running Teams HA Link**.

To add a person: **Add integration → Teams HA Link → A person**. Change their PCs later
with **Configure** on that entry.

## Protocol compatibility

The app publishes a retained `teamshalink/<device_id>/info` message with a `protocol`
number. This integration reads it to stay compatible across versions.

| Info protocol | App versions | This integration | What happens |
|---|---|---|---|
| 1 | 0.1 and newer | 0.1 and newer | Everything works. |
| 2 or higher | future | 0.1 | A new PC cannot be added. An existing PC keeps working with what protocol 1 offers, and a repair issue asks you to update the integration. |
| missing or invalid | — | 0.1 | Same as above. |

The app's plain MQTT entities keep working whatever the protocol.
[docs/PROTOCOL-2-PROPOSAL.md](docs/PROTOCOL-2-PROPOSAL.md) sketches what protocol 2
could add.

## Blueprints

Two automation blueprints live in this repository (not inside the integration). Import them with the button, or paste the raw URL under **Settings → Automations & scenes → Blueprints → Import blueprint**. Both work with a PC's "In meeting" sensor and with a person's "in a meeting on any device" sensor, and both leave things alone while that sensor is unknown or unavailable. They
only undo their change on a real "in a meeting" to "not in a meeting" change: if the PC
goes offline during a meeting, the lamp stays on and the volume stays low until you
change it.

### Do-not-disturb lamp

Turns a lamp on in a colour during a meeting and off afterwards.

[![Import blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fmhoogenbosch%2Fteams-ha-link-ha%2Fmain%2Fblueprints%2Fautomation%2Fteams_ha_link%2Fdo_not_disturb_lamp.yaml)

Raw URL: `https://raw.githubusercontent.com/mhoogenbosch/teams-ha-link-ha/main/blueprints/automation/teams_ha_link/do_not_disturb_lamp.yaml`

### Lower media volume during meetings

Lowers chosen media players during a meeting and raises them again afterwards, unless someone changed the volume in between.

[![Import blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fmhoogenbosch%2Fteams-ha-link-ha%2Fmain%2Fblueprints%2Fautomation%2Fteams_ha_link%2Flower_media_volume_during_meetings.yaml)

Raw URL: `https://raw.githubusercontent.com/mhoogenbosch/teams-ha-link-ha/main/blueprints/automation/teams_ha_link/lower_media_volume_during_meetings.yaml`

## Audio output

With an app that announces the entity `audio_output` (app 0.3.0 or newer, PR #106), the PC gets the
sensor **Audio output** (*Audio-uitvoer* in Dutch). It is the kind of the PC's default
**communications** playback device in Windows (if you pick another speaker in Teams under
Settings → Devices, the sensor can differ from what Teams plays on):

| State | Meaning |
|---|---|
| `headset` | A headset, headphones or a handset: the sound stays at your ears |
| `speakers` | Speakers, also a monitor or TV over HDMI or DisplayPort: the call is audible in the room. A headphone jack on such a monitor cannot be told apart and counts as `speakers` too |
| `other` | Another kind, for example a line out or S/PDIF |
| `unknown` | No such device, or Windows does not say |

The attribute `device_name` holds the device's name as Windows shows it, for example
"Headset (Jabra Evolve2 65)", only when the user turns on **Send the name of the sound
device to Home Assistant** in the app; that is off by default, and then it is `null`. A state that a later app adds shows as unknown
here until you update the integration. With an older app the sensor is not created; with an
older integration the app's newer entity is skipped (and no migration is offered until you
update).

### Lower the speakers only when the call plays through the PC speakers

With a headset on, the music in the room can stay; when the call comes out of the PC's
speakers, it goes down. Change the entity ids and volumes to your own.

```yaml
alias: Office speakers down while the call plays through the PC speakers
mode: restart
triggers:
  - trigger: state
    entity_id:
      - binary_sensor.office_pc_in_meeting
      - sensor.office_pc_audio_output
    not_to: [unavailable, unknown]
actions:
  - choose:
      - conditions:
          - condition: state
            entity_id: binary_sensor.office_pc_in_meeting
            state: "on"
          - condition: state
            entity_id: sensor.office_pc_audio_output
            state: speakers
        sequence:
          - action: media_player.volume_set
            target:
              entity_id: media_player.office
            data:
              volume_level: 0.05
      - conditions:
          - condition: or
            conditions:
              - condition: state
                entity_id: binary_sensor.office_pc_in_meeting
                state: "off"
              - condition: state
                entity_id: sensor.office_pc_audio_output
                state: headset
        sequence:
          - action: media_player.volume_set
            target:
              entity_id: media_player.office
            data:
              volume_level: 0.3
```

Unknown or unavailable changes nothing: the speakers stay as they are. There is no
`not_from` on purpose: the change from `unknown` to `speakers` (for example right after the
app starts) must still lower them.

## Idle minutes

With an app that announces the entity `idle_minutes` (app 0.3.0 or newer, PR #108), the PC gets the
sensor **Idle minutes** (*Inactieve minuten* in Dutch): the whole minutes since the last
keyboard, mouse, touch or pen input in the Windows session, rounded down (unit `min`, device class
duration, state class measurement). The app asks Windows only *when* the last input was
(`GetLastInputInfo`), with no hooks; it never sees which key or button. It goes up at most
once a minute and back to 0 at the next input.

- It keeps counting while the screen is locked or over Remote Desktop, and also while the
  PC sleeps or hibernates (after waking it shows, for example, 480 until the first input).
  Input from a tool in the session (a mouse jiggler, remote-control software) counts as
  input.
- `unknown` when Windows does not say, and for any value the app would never send (not a
  plain whole number, or above 71581: a 32-bit millisecond counter wraps after about
  49.7 days, and the app reads its last minute as 0).
- Privacy: it is one number, sent only to your own broker, but its history in the recorder
  does show when someone is active at the PC (an activity profile). Turn it off in the app
  if you do not want that.
- It is on by default in the app (**Send the idle minutes to Home Assistant**). When the
  user turns it off, the app leaves it out of its `info`: the integration then does not
  create it, and shows an existing one as unavailable (delete it if you do not want it
  back). A cleared or missing `info` does not count as off.
- With an older app the sensor is not created; with an older integration the app's newer
  entity is skipped.

### Desk lamp off when you are away from the PC

After ten minutes without input, and not in a meeting (listening without typing is not
away), the desk lamp goes off. Change the entity ids to your own.

```yaml
alias: Desk lamp off after 10 minutes without input
mode: single
triggers:
  - trigger: numeric_state
    entity_id: sensor.office_pc_idle_minutes
    above: 9
  - trigger: state
    entity_id: binary_sensor.office_pc_in_meeting
    to: "off"
conditions:
  - condition: numeric_state
    entity_id: sensor.office_pc_idle_minutes
    above: 9
  - condition: state
    entity_id: binary_sensor.office_pc_in_meeting
    state: "off"
actions:
  - action: light.turn_off
    target:
      entity_id: light.desk_lamp
```

The second trigger turns the lamp off when a meeting ends after you sat still in it. There
is no `not_from` on purpose: the change from `unknown` to a number above 9 (right after
the app starts) must still turn the lamp off. Unknown or unavailable does not match
`above: 9`, so then nothing happens.

## Screen sharing

With an app that announces the entity `screen_sharing` (app 0.3.0 or newer, PR #109), the PC gets the
binary sensor **Screen sharing** (*Scherm delen* in Dutch, icon `mdi:monitor-share`, no
device class): on while you share your screen, a window or PowerPoint in a Teams call.
The app sees that from Teams' own **Stop sharing** button (read with UI Automation, like
the mute button); it never captures the screen.

- A best effort, not a guarantee: a share that just began can take up to about 15 seconds
  to be noticed, and when the app cannot tell, toasts are shown.
- The app looks during a call, also one joined without audio. `off` outside a call;
  `unknown` during a call when the app cannot read the Teams window (for example Teams in
  another language than English or Dutch).
- Once `on` in a call, it stays `on` until Teams shows for at least 5 seconds that sharing
  stopped, or the call ends; a moment in which the Teams window cannot be read keeps it
  `on` (and toasts held).
- Not seen: sharing from other apps (Zoom, a browser, OBS), Teams in a browser, and
  projecting a display (Win+P).
- **Toasts while sharing.** While you share, the app holds toasts from Home Assistant back
  (`teams_ha_link.send_toast` and the notify entity): by default it shows them when sharing
  ends, but only within their own `timeout` (60 seconds for a plain toast), or, set in the
  app, drops them. A toast that is not shown answers `suppressed` (see
  [the answer](#toast-with-a-camera-picture-and-buttons)), so the action returns normally.
  Toasts of the app that are on screen when sharing starts are taken away (also
  `suppressed`). An unknown state does not hold toasts back, except right after sharing was
  seen in the same call (see above). During a call a toast can be up to 3 seconds late: the
  app first takes a fresh look at the Teams window.
- It is on by default in the app (**Detect screen sharing in Teams**). When the user turns
  it off, the app holds nothing back and leaves the entity out of its `info`: the
  integration then does not create it, and shows an existing one as unavailable.

### A sign while you share your screen

The office door lamp turns orange while you share your screen, and white afterwards.

```yaml
alias: Door lamp orange while sharing the screen
mode: restart
triggers:
  - trigger: state
    entity_id: binary_sensor.office_pc_screen_sharing
    to:
      - "on"
      - "off"
actions:
  - if:
      - condition: state
        entity_id: binary_sensor.office_pc_screen_sharing
        state: "on"
    then:
      - action: light.turn_on
        target:
          entity_id: light.office_door
        data:
          color_name: orange
    else:
      - action: light.turn_on
        target:
          entity_id: light.office_door
        data:
          color_name: white
```

There is no `not_from` on purpose: the change from `unknown` to `on` (the app starts while
you share) must still turn the lamp orange.

## Toast with a camera picture and buttons

The action **`teams_ha_link.send_toast`** shows a toast on one PC, with an optional
camera picture and up to three buttons, and answers with the button that was clicked.
It needs app 0.2.0 or newer (the app announces `toast_rich`); with an older app, or one
that is offline, the action stops with a clear error instead of sending.

> [!WARNING]
> **The answer is only as trustworthy as your MQTT broker.** The request, with its id
> and the camera picture, travels over the broker. Any MQTT client that may read
> `teamshalink/<id>/toast/rich` sees the picture and the id, and if it may also write
> `teamshalink/<id>/toast/result` it can answer "clicked *Open door*" before you do.
> Nothing in the message can prevent that. **Do not let a toast answer open a lock, a
> gate or anything like it** unless an active broker ACL lets only the PC's own MQTT
> user and Home Assistant (which writes `toast/rich` and could also write `toast/result`)
> reach these topics. See [Broker security](#broker-security), which has such an ACL.

| Field | | |
|---|---|---|
| `device_id` | required | The PC: its Teams HA Link device (the one with the triggers). |
| `message` | required | The text; longer than 1000 characters is cut. |
| `title` | optional | The title; longer than 120 characters is cut. |
| `camera` | optional | A camera entity. Home Assistant takes the snapshot itself and sends the picture, never a link. It is turned upright (EXIF), put on white where it is transparent, and scaled to at most 768 px as a JPEG of at most 256 KiB, so the message stays far below the app's 512 KiB limit. A snapshot above 40 megapixels (baseline JPEG) or 9 megapixels (progressive JPEG, PNG, WebP, GIF, BMP) is refused unread; other formats are not opened. Pictures are shrunk one at a time. Empty or `none` means no picture. A camera entity that does not exist is an error; if an existing camera gives no usable picture, the toast is sent without one and a warning is logged. |
| `buttons` | optional | Up to three buttons: a plain list of titles, or `{title, id}` pairs. A title longer than 40 characters is cut, like the title and message (the app does the same); an empty one is refused. An id is 1-32 of `a-z 0-9 _`. Without an id (or with an empty one) it is made from the title: "Open door" becomes `open_door`. |
| `timeout` | optional | Seconds the toast waits for a click, 5-300, default 30. |

**The answer.** Called with `response_variable`, the action waits for the toast to end and
returns `{"id", "button", "reason"}`:

| `reason` | `button` | Meaning |
|---|---|---|
| `clicked` | a button id | That button was clicked. |
| `clicked` | `null` | The toast itself was clicked. |
| `dismissed` | `null` | Closed with the X. |
| `timeout` | `null` | Nobody reacted in time. With Do not disturb on, the toast goes straight to the notification centre, and a click from there may not reach the app: then this is `timeout` too. |
| `suppressed` | `null` | Not shown: notifications off for the app, its limits reached, Windows refused it, the picture check took too long, the app quit while it waited, or you shared your screen in Teams (dropped, pushed out of the queue by newer toasts, too many waiting, or expired before sharing ended; see [Screen sharing](#screen-sharing)). |
| `invalid` | `null` | The app refused the request. |
| `no_answer` | `null` | No answer in time (the app drops requests above its rate limit without answering, or the PC or broker went away), or the entry was unloaded. "In time" is the timeout plus 15 seconds, or plus 45 seconds with a picture: the app checks pictures one at a time, a check may take up to 30 seconds, and the toast's own timeout only starts once it is shown. The 45 seconds cover one toast with a picture; a second one queued behind it only runs over if the app's check hangs (it normally takes milliseconds). |

Without `response_variable` the action returns at once. Either way, the same answer also
fires the event **`teams_ha_link_toast_result`** with `device_id` (the PC's device), `id`,
`button` and `reason`, exactly once per toast. Use it to react in another automation, or
with `wait_for_trigger`, without keeping a script busy. Stopping the script that waits
does not end the toast: its answer still fires the event.

**Privacy.** The picture also shows while the screen is shared, and possibly on the lock
screen. Leave the camera out during a meeting or while the PC is locked, as below.

**Example: the doorbell.** A toast with the camera picture and *Open door* / *Ignore*.
The door opens only on *Open door*, and only while the PC is unlocked and you are home:
a click on a locked PC's lock screen, or while you are away, does not open it. Use this
only with the broker ACL from [Broker security](#broker-security) (see the warning
above), and only on a PC you trust with the door: anyone at that PC can click.

```yaml
alias: Doorbell toast on the office PC
mode: single
triggers:
  - trigger: state
    entity_id: binary_sensor.front_door_ding
    to: "on"
actions:
  - action: teams_ha_link.send_toast
    data:
      device_id: 0123456789abcdef0123456789abcdef  # pick the PC in the editor
      title: Doorbell
      message: Someone is at the front door
      # No picture while in a meeting (screen sharing) or locked.
      camera: >-
        {{ 'camera.front_door'
           if is_state('binary_sensor.office_pc_in_meeting', 'off')
           and is_state('binary_sensor.office_pc_session_locked', 'off')
           else none }}
      buttons:
        - title: Open door
          id: open
        - title: Ignore
          id: ignore
      timeout: 30
    response_variable: toast
  - if:
      - condition: template
        value_template: "{{ toast.reason == 'clicked' and toast.button == 'open' }}"
      # Extra safety: the PC is unlocked and you are home right now.
      - condition: state
        entity_id: binary_sensor.office_pc_session_locked
        state: "off"
      - condition: state
        entity_id: person.me
        state: home
    then:
      - action: lock.unlock
        target:
          entity_id: lock.front_door
```

## Camera popup

The action **`teams_ha_link.show_popup`** (*Camerapopup tonen* in Dutch) shows a window
with a large camera picture in the bottom-right corner of one PC's main screen, above
the taskbar: larger than a toast, for example when the doorbell rings. The window never
takes the focus (what you are typing keeps going), has no buttons, and closes after its
timeout or when you click it. One popup at a time: a new one takes the place of the
current one. It needs an app that announces `popup_image` (app 0.3.0 or newer, PR
[#110](https://github.com/mhoogenbosch/teams-ha-link/pull/110)); with an older app, or
one that is offline, the action stops with a clear error instead of sending.

| Field | | |
|---|---|---|
| `device_id` | required | The PC: its Teams HA Link device (the one with the triggers). |
| `title` | optional | One line above the picture; longer than 120 characters is cut. |
| `camera` | required | A camera entity. Home Assistant takes the snapshot itself and sends the picture, never a link: turned upright (EXIF), as a JPEG whose longest side is at most twice `width` (at most 1920 px) and of at most 768 KiB, so the message stays within the app's 1.5 MiB limit. The same limits as for a toast keep huge snapshots out. A camera entity that does not exist, or a camera that gives no usable picture, stops the action with an error: a popup without its picture has nothing to show. |
| `timeout` | optional | Seconds the popup stays on the screen, 5-120, default 15. |
| `width` | optional | Width of the picture in pixels at 100 % display scale, 240-1600, default 640; the height follows from the picture. At 150 % scale 640 becomes 960 screen pixels. The app always keeps the popup within 90 % of the width and height of the main screen's work area (a value larger than the screen gives the largest popup that fits), and enlarges a small picture at most twice: beyond that it only gets blurrier. A value outside 240-1600 is refused. |

**The answer.** Called with `response_variable`, the action waits for the popup to end and
returns `{"id", "reason"}`. The same answer also fires the event
**`teams_ha_link_popup_result`** with `device_id`, `id` and `reason`, exactly once per
popup; without `response_variable` the action returns at once. Stopping the script that
waits does not end the popup.

| `reason` | Meaning |
|---|---|
| `clicked` | You clicked the popup. |
| `timeout` | It closed after its timeout. |
| `replaced` | A newer popup took its place. A popup on the screen stays until the newer picture passed the app's checks; a broken newer picture only answers `invalid` itself. |
| `suppressed` | Not shown, or taken away: you share your screen in Teams (as far as the app can see that: best effort), the PC is locked or another user is signed in, a Focus session is on, a full-screen app or game runs (also a slide show or a full-screen video), presentation mode is on, or you are in a call and turned **Show camera popups during a call** off in the app. A packaged app in a window (Settings, the new Teams) or an open Start menu does not count; Do not disturb turned on by hand without a Focus session is not seen. Also: the app's limits reached, the picture could not be read in time, the app quit, or Windows refused the window. The app never queues a popup for later: an old doorbell picture has no use; see the toast fallback below. |
| `invalid` | The app refused the request. |
| `no_answer` | No answer in time (the app drops requests above its rate limit without answering, or the PC or broker went away), or the entry was unloaded. "In time" is the timeout plus 20 seconds: the timeout starts once the popup is on the screen, after the app has read the picture (at most 10 seconds) and, during a call, looked at Teams again (at most 3 seconds). |

**Privacy.** The app keeps the picture in memory only, never on disk or in its log, and
does not show it while you share your screen in Teams (as far as it can see that), while
the PC is locked or during a Focus session; the window is also left out of screen
recordings where Windows allows it. A Do not disturb that you turn on by hand without a Focus session has no public
Windows API, so the app cannot see it. The picture does travel over your MQTT broker: see
[Broker security](#broker-security).

**Example: the doorbell.** No conditions for screen sharing, a locked PC or meetings are
needed: the app checks those itself. `from: "off"` keeps a doorbell sensor that comes back
from `unavailable` or `unknown` from showing a popup.

```yaml
alias: Doorbell popup on the office PC
mode: single
triggers:
  - trigger: state
    entity_id: binary_sensor.front_door_ding
    from: "off"
    to: "on"
actions:
  - action: teams_ha_link.show_popup
    data:
      device_id: 0123456789abcdef0123456789abcdef  # pick the PC in the editor
      title: Front door
      camera: camera.front_door
      timeout: 20
      width: 800
```

**Falling back to a toast.** A popup that cannot show answers `suppressed` at once, so
the automation can send a plain toast instead (a toast follows its own rules while you
share, and has no picture here). `mode: restart` lets a second ring start over.
`continue_on_error: true` keeps the automation going when `show_popup` itself fails (the
camera gives no usable picture, the PC is offline or not loaded, MQTT is down): Home
Assistant then leaves `popup` unset, so the template checks `popup is not defined` first
and the toast follows too. The error still shows in the automation's trace and in the log.
Invalid data in the action (for example a `width` outside 240-1600) still stops the
automation. With the PC offline the toast fails as well; a notification to your phone
covers that case.

```yaml
alias: Doorbell on the PC, a toast when the popup cannot show
mode: restart
triggers:
  - trigger: state
    entity_id: binary_sensor.front_door_ding
    from: "off"
    to: "on"
actions:
  - action: teams_ha_link.show_popup
    data:
      device_id: 0123456789abcdef0123456789abcdef  # pick the PC in the editor
      title: Front door
      camera: camera.front_door
    response_variable: popup
    continue_on_error: true
  - if:
      - condition: template
        value_template: "{{ popup is not defined or popup.reason == 'suppressed' }}"
    then:
      - action: teams_ha_link.send_toast
        data:
          device_id: 0123456789abcdef0123456789abcdef
          title: Front door
          message: Someone is at the front door
```

The event `teams_ha_link_popup_result` works too, in another automation.

## Install from Home Assistant

With an app whose installed copy announces `update_install` (app 0.3.0 or newer), the
update entity of the PC gets an **Install** button (and `update.install` works on it). It asks the app to look for
the update now. **It never installs by itself:** what happens is decided on the PC, by the
app's **Updates** setting, which Home Assistant cannot change:

| Updates on the PC | What Install does | Answer |
|---|---|---|
| Install automatically | The app looks now, downloads and checks the update, and installs it at the next quiet moment (not in a meeting or call, camera and microphone off) | `waiting` |
| Ask before installing | The app looks now and shows its Install/Later question on the PC; only the user's Install installs | `asked` |
| Do not check | Refused | `disabled` (error) |

Home Assistant sends no download link, file or version: the app asks GitHub itself and
checks the download with its own signature checks. The action ends when the app has the
update waiting or the question on the PC; the new version shows up in the entity once the
app has restarted with it. The attribute `install_result` keeps the last answer:
`checking`, `waiting`, `asked`, `up_to_date`, `failed`, `disabled`, `busy`, `rate_limited`,
`not_available`, `version_refused` or `no_answer`. Every answer other than `waiting` and
`asked` is also an error of the action, with the reason:

- `up_to_date`: the app found no newer version (GitHub and the app may differ for a few
  minutes after a release);
- `failed`: the check, download or verification failed, or GitHub asked the app to wait
  before it looks again; the app's log says why;
- `busy`: the app is checking, downloading or installing right now; it answers this at
  once, so try again in a few minutes;
- `rate_limited`: more than 3 requests, then more than one per 10 minutes;
- `not_available`: the running app is not the installed copy;
- `version_refused`: this version failed a check or did not start before; the app tries
  it again after a restart, or with **Check for updates** on the PC;
- `no_answer`: no answer within 30 seconds, or no final answer within 10 minutes after
  the app started looking. A later answer still updates `install_result`.

An offline PC, a broker that is not connected, or a second request while one waits are
errors right away. See [Broker security](#broker-security) for who may send these
requests.

## Dashboard card example

A card with the person sensor, one PC's details and a two-week bar chart of meeting
minutes. Replace the entity ids with your own; the app's entities are called
`teamshalink_<device_id>_<key>` unless you renamed them.

```yaml
type: vertical-stack
cards:
  - type: tile
    entity: binary_sensor.martijn_in_meeting_on_any_device
    name: In a meeting
  - type: entities
    title: Work laptop
    entities:
      - entity: sensor.teamshalink_work_laptop_presence
      - entity: binary_sensor.teamshalink_work_laptop_in_meeting
      - entity: binary_sensor.teamshalink_work_laptop_teams_mic_muted
      - entity: binary_sensor.teamshalink_work_laptop_video_on
      - entity: sensor.teamshalink_work_laptop_meeting_minutes_today
      - entity: sensor.teamshalink_work_laptop_meetings_today
      - entity: update.teams_ha_link_work_laptop_companion_app
  - type: statistics-graph
    title: Meeting minutes per day
    entities:
      - sensor.teamshalink_work_laptop_meeting_minutes_total
    stat_types:
      - change
    period: day
    chart_type: bar
    days_to_show: 14
```

The chart uses `meeting_minutes_total`, a lifetime counter, so days spent away from home
are counted correctly once the laptop reconnects.

## Broker security

The integration trusts what arrives on `teamshalink/#`, like any MQTT integration trusts
its topics. Without access control on the broker, every MQTT client that can connect can
publish there and pose as a PC: its states, its `info`, and its managed settings
(`settings/state`, `settings/result`). That client can then add a PC to *Discovered*,
create entities, raise false repairs, and make the migration run without a click (a
forged state that says MQTT discovery is off). It cannot remove your data, and it does
not reach other integrations: the worst case is wrong values and entities to clean up.

Give each PC its own broker user that can only write to its own topics. For example,
with Mosquitto, add these rules to your existing ACL:

```text
# Add these to your existing ACL; other clients keep their own rules.
user homeassistant
topic readwrite teamshalink/#
topic readwrite homeassistant/#

user teams-pc-my_pc
topic readwrite teamshalink/my_pc/#
topic write homeassistant/+/teamshalink_my_pc/#
topic read homeassistant/status
```

- These rules are an addition, not a whole ACL. With an `acl_file`, Mosquitto denies
  everything to users without rules, so an ACL with only these lines breaks other
  clients such as zigbee2mqtt.
- Keep the `write` rule on `homeassistant/...`, also after the migration: with
  discovery off, the app clears its discovery configs there at every (re)connect, and
  **Remove app data** clears them too. Without the rule a migration keeps waiting for
  the configs to go, and with MQTT 5 the broker refuses the publish.
- If the app uses another discovery prefix, replace `homeassistant` in the last two
  lines of the PC's user.
- Without `read homeassistant/status` the app does not publish again when Home
  Assistant comes back online.

Home Assistant's own user keeps access to all of `teamshalink/#`: it reads every PC and
sends the settings requests.

**Toast answers** ([send_toast](#toast-with-a-camera-picture-and-buttons)). Whoever can
read `teamshalink/my_pc/toast/rich` sees the id and the camera picture, and whoever can
also write `teamshalink/my_pc/toast/result` can answer a toast in your place. Before a
toast answer unlocks anything, check:

- The ACL is really active. Without an `acl_file` every logged-in user may use every
  topic. With the official Mosquitto add-on that means every Home Assistant user; turn
  it on with the add-on's `customize` option and an `acl_file`.
- No other user has a `topic` or `pattern` rule that covers these topics, such as
  `topic read #`, `topic readwrite teamshalink/#` or `pattern readwrite teamshalink/%u/#`
  for an MQTT explorer, a bridge or another tool, and anonymous access is off
  (`allow_anonymous false`).
- The Mosquitto add-on requires full access (`readwrite #`) for its users
  `homeassistant` and `addons`. Every add-on that uses the MQTT service credentials can
  therefore read the picture and answer: trust those add-ons like Home Assistant itself.

If you cannot meet these points, do not let a toast answer unlock anything.

**Camera popups** ([show_popup](#camera-popup)). Whoever can read
`teamshalink/my_pc/popup/show` sees the camera picture, and whoever can write it can show
a picture of their choice on the PC (at most one at a time, within the app's rate limits).
Whoever can write `teamshalink/my_pc/popup/result` can make the action return a wrong
reason. The ACL above already limits these topics to Home Assistant and the PC's own user;
the points under toast answers apply here too.

**Install requests** ([Install from Home Assistant](#install-from-home-assistant)).
Whoever can write `teamshalink/my_pc/update/install` can make the app look for an update
now (at most 3 times, then once per 10 minutes) and, with "Ask before installing", show
its question on the PC. After Later the app throws the download away, so every new request
downloads the update again (about 13 MB) and shows the question again: up to about 3 plus
6 per hour. Installing still needs a quiet moment or the user's Install on the PC, and
only a signed release that passes its checks is installed. Whoever can
write `teamshalink/my_pc/update/result` can make the update entity show a wrong answer.
The ACL above already limits both topics to Home Assistant and the PC's own user.

## Privacy

The integration only listens to MQTT through Home Assistant's own MQTT integration. It
holds no tokens and opens no connections to your PCs. The app never sends sound; the
sensor *Audio output* only carries the kind of the sound device and, only when turned on in
the app (off by default), its name (at most 64 characters), which diagnostics remove. The
sensor *Idle minutes* is only a number of minutes since the last input: no keys, no hooks;
its history does show when someone is active at the PC. The sensor *Screen sharing* is
only on, off or unknown: the app reads a button label in Teams, never the screen. Camera
pictures for a toast or popup are sent by Home Assistant over your broker; the app keeps
them in memory only. The only
outside call is the
public GitHub API for the latest release.

## Licence

MIT, see [LICENSE](LICENSE).
