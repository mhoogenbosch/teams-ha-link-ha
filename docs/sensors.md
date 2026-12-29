# Sensors and statistics

[← Back to the README](../README.md)

Audio output, Idle minutes and Screen sharing need app 0.3.2 or newer, and
[Displays and power](#displays-and-power) an app newer than 0.4.0; with an older app they
are not created. The
[statistics per hour](#statistics-per-hour) need app 0.2.0 or newer.

## Audio output

With an app that announces the entity `audio_output` (app 0.3.2 or newer), the PC gets the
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
device to Home Assistant** in the app (on the page **Sensors**); that is off by default, and then it is `null`. A state that a later app adds shows as unknown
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

With an app that announces the entity `idle_minutes` (app 0.3.2 or newer), the PC gets the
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
- It is on by default in the app (page **Sensors**, **Send the idle minutes to Home Assistant**). When the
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

With an app that announces the entity `screen_sharing` (app 0.3.2 or newer), the PC gets the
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
  [the answer](toast.md)), so the action returns normally.
  Toasts of the app that are on screen when sharing starts are taken away (also
  `suppressed`). An unknown state does not hold toasts back, except right after sharing was
  seen in the same call (see above). During a call a toast can be up to 3 seconds late: the
  app first takes a fresh look at the Teams window.
- It is on by default in the app (page **Sensors**, **Detect screen sharing in Teams**). When the user turns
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

## Displays and power

With an app that announces them (newer than 0.4.0), the PC gets three entities:

| Entity | Dutch name | Meaning |
|---|---|---|
| Sensor **Displays** (`display_count`) | *Beeldschermen* | How many displays show a picture, the built-in one included. The same picture on two displays counts as two |
| Binary sensor **External display** (`docked`) | *Extern beeldscherm* | At least one of them is an external display on a cable (HDMI, DisplayPort, USB-C, a dock or a USB display adapter) |
| Binary sensor **On AC power** (`on_ac_power`) | *Op netstroom* | Mains power (on) or battery (off) |

- A display that is connected but not used (Windows set to *PC screen only*) does not count. A
  wireless display (Miracast) and a virtual display count as a display, but are not an
  external display here.
- A desktop PC has no battery, so *On AC power* is on. Every monitor on it is external.
- When displays go to sleep, some drop their connection and then do not count until they
  wake up.
- *Displays* and *External display* are unknown when Windows does not let the app look; over
  Remote Desktop that can happen. While the PC is locked they keep their last value instead,
  so locking at your desk does not look like leaving it. If the number of monitors
  changes behind the lock screen, for example when you undock, they become unknown until
  Windows lets the app look again.
- A change shows after about 5 seconds, because a dock switches displays one by one and the
  power can come and go for a moment; for the displays up to about 20 seconds at worst.
- Privacy: only a number and on or off, never a name, serial number or resolution. Together
  with the home network, the history can show when someone was at the desk.
- With an older app they are not created.

### Desk light on when the laptop is docked

"Docked" here is an external display and mains power together, so a laptop on a projector
with its own battery does not count. Change the entity ids to your own.

```yaml
alias: Desk light follows the dock
mode: restart
triggers:
  - trigger: state
    entity_id:
      - binary_sensor.office_pc_external_display
      - binary_sensor.office_pc_on_ac_power
    to: "on"
conditions:
  - condition: state
    entity_id:
      - binary_sensor.office_pc_external_display
      - binary_sensor.office_pc_on_ac_power
    state: "on"
actions:
  - action: light.turn_on
    target:
      entity_id: light.desk_lamp
```

## Statistics per hour

With app 0.2.0 or newer, the integration stores every PC's meeting time in Home Assistant's
long-term statistics at the hour in which it took place. The app keeps those hours itself,
also without a connection, and sends the last 14 days. So a day at the office shows up on
that day, not as one jump when the laptop is back home.

| Statistic | Meaning |
|---|---|
| `teams_ha_link:<device id>_meeting_minutes` | Meeting minutes per hour |
| `teams_ha_link:<device id>_meetings` | Meetings per hour; a meeting counts from 60 seconds on |

These are statistics, not entities: you find them in a statistics graph card and under
**Developer tools → Statistics**, not in automations. The app's own sensors, such as
**Meeting minutes total**, stay as they are.

```yaml
type: statistics-graph
title: Meeting minutes per day
entities:
  - teams_ha_link:work_laptop_meeting_minutes
stat_types:
  - change
period: day
chart_type: bar
days_to_show: 14
```

Good to know:

- When a device id you set by hand has double, leading or trailing underscores, a short
  code is added to it in the name of the statistic.
- They start with the 14 days before the integration first gets them. Older history is not
  added.
- An hour appears after it has ended.
- When Home Assistant and the PC do not see each other for more than 14 days, the hours
  before that window are missing.
- **Reset statistics** in the app does not clear them: what is stored stays, and new hours
  are added to it. They also stay when you remove the PC from the integration.
- They need Home Assistant's recorder, which is on by default.
