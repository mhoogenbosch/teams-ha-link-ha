# Camera popup

[← Back to the README](../README.md)

The action **`teams_ha_link.show_popup`** (*Camerapopup tonen* in Dutch) shows a window
with a large camera picture in the bottom-right corner of one PC's main screen, above
the taskbar: larger than a toast, for example when the doorbell rings. The window never
takes the focus (what you are typing keeps going), has no buttons, and closes after its
timeout or when you click it. One popup at a time: a new one takes the place of the
current one. It needs an app that announces `popup_image` (app 0.3.2 or newer); with an older app, or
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
| `suppressed` | Not shown, or taken away: you share your screen in Teams (as far as the app can see that: best effort), the PC is locked or another user is signed in, a Focus session is on, a full-screen app or game runs (also a slide show or a full-screen video), presentation mode is on, or you are in a call and turned **Show camera popups** off in the app (page **Notifications**, *During a call*). A packaged app in a window (Settings, the new Teams) or an open Start menu does not count; Do not disturb turned on by hand without a Focus session is not seen. Also: the app's limits reached, the picture could not be read in time, the app quit, or Windows refused the window. The app never queues a popup for later: an old doorbell picture has no use; see the toast fallback below. |
| `invalid` | The app refused the request. |
| `no_answer` | No answer in time (the app drops requests above its rate limit without answering, or the PC or broker went away), or the entry was unloaded. "In time" is the timeout plus 20 seconds: the timeout starts once the popup is on the screen, after the app has read the picture (at most 10 seconds) and, during a call, looked at Teams again (at most 3 seconds). |

**Privacy.** The app keeps the picture in memory only, never on disk or in its log, and
does not show it while you share your screen in Teams (as far as it can see that), while
the PC is locked or during a Focus session; the window is also left out of screen
recordings where Windows allows it. A Do not disturb that you turn on by hand without a Focus session has no public
Windows API, so the app cannot see it. The picture does travel over your MQTT broker: see
[Broker security](broker-security.md).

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
