# Camera popup

[← Back to the README](../README.md)

The action **`teams_ha_link.show_popup`** (*Camerapopup tonen* in Dutch) shows a window
with a large camera picture in the bottom-right corner of one PC's main screen, above
the taskbar: larger than a toast, for example when the doorbell rings. The window never
takes the focus (what you are typing keeps going) and closes after its timeout or when you
click it. It can have [buttons, and open a page](#buttons-and-pages) of Home Assistant. One popup at a time: a new one takes the place of the
current one. It needs an app that announces `popup_image` (app 0.3.2 or newer); with an older app, or
one that is offline, the action stops with a clear error instead of sending.

| Field | | |
|---|---|---|
| `device_id` | required | The PC: its Teams HA Link device (the one with the triggers). |
| `title` | optional | One line above the picture; longer than 120 characters is cut. |
| `camera` | required | A camera entity. Home Assistant takes the snapshot itself and sends the picture, never a link: turned upright (EXIF), as a JPEG whose longest side is at most twice `width` (at most 1920 px) and of at most 768 KiB, so the message stays within the app's 1.5 MiB limit. The same limits as for a toast keep huge snapshots out. A camera entity that does not exist, or a camera that gives no usable picture, stops the action with an error: a popup without its picture has nothing to show. |
| `timeout` | optional | Seconds the popup stays on the screen, 5-120, default 15. |
| `width` | optional | Width of the picture in pixels at 100 % display scale, 240-1600, default 640; the height follows from the picture. At 150 % scale 640 becomes 960 screen pixels. The app always keeps the popup within 90 % of the width and height of the main screen's work area (a value larger than the screen gives the largest popup that fits), and enlarges a small picture at most twice: beyond that it only gets blurrier. A value outside 240-1600 is refused. |
| `path` | optional | The Home Assistant page a click on the picture opens in the PC's browser, such as `/lovelace/door`. See [Buttons and pages](#buttons-and-pages). |
| `buttons` | optional | Up to three buttons below the picture. See [Buttons and pages](#buttons-and-pages). |
| `refresh` | optional | `true`: a new picture about every second while the popup is open. Default `false`. See [A picture that refreshes](#a-picture-that-refreshes). |

**The answer.** Called with `response_variable`, the action waits for the popup to end and
returns `{"id", "reason"}`, and for a popup with buttons `{"id", "button", "reason"}`. The
same answer also fires the event **`teams_ha_link_popup_result`** with `device_id` and those
fields, exactly once per popup; without `response_variable` the action returns at once. Stopping the script that
waits does not end the popup.

| `reason` | Meaning |
|---|---|
| `clicked` | You clicked the popup, or one of its buttons: then `button` has the id of that button (`null` for the popup itself). |
| `timeout` | It closed after its timeout. |
| `replaced` | A newer popup took its place. A popup on the screen stays until the newer picture passed the app's checks; a broken newer picture only answers `invalid` itself. |
| `suppressed` | Not shown, or taken away: you share your screen in Teams (as far as the app can see that: best effort), the PC is locked or another user is signed in, a Focus session is on, a full-screen app or game runs (also a slide show or a full-screen video), presentation mode is on, or you are in a call and turned **Show camera popups** off in the app (page **Notifications**, *During a call*). A packaged app in a window (Settings, the new Teams) or an open Start menu does not count; Do not disturb turned on by hand without a Focus session is not seen. Also: the app's limits reached, the picture could not be read in time, the app quit, or Windows refused the window. The app never queues a popup for later: an old doorbell picture has no use; see the toast fallback below. |
| `invalid` | The app refused the request. |
| `no_answer` | No answer in time (the app drops requests above its rate limit without answering, or the PC or broker went away), or the entry was unloaded. "In time" is the timeout plus 20 seconds: the timeout starts once the popup is on the screen, after the app has read the picture (at most 10 seconds) and, during a call, looked at Teams again (at most 3 seconds). |

## A picture that refreshes

With `refresh: true` Home Assistant takes a new picture of the camera about every second and
sends it to the popup that is open. This is a slow slide show, not video, and it has no
sound: use a [page](#buttons-and-pages) with a camera card to really watch or talk. It needs
an app that announces `popup_refresh` (app 0.5.0 or newer); with an older app the action stops
with a clear error.

- A new picture changes only the picture: the size of the popup, its timeout, and a button
  that waits for its second click stay as they are.
- The pictures come one at a time. A camera that needs three seconds for a snapshot gives a
  picture every three seconds; nothing waits in a queue, and a picture that is the same as
  the last one is not sent.
- A picture that fails is skipped and the last good one stays. After five failures in a row
  Home Assistant stops trying for this popup.
- It stops as soon as the popup has its answer or its time is over, the PC goes offline, a
  newer popup is sent to that PC, or the integration is reloaded. That does not depend on
  `response_variable`.
- **What it costs.** Every picture is a JPEG of at most 1280 px and 192 KiB, so at most about
  260 KB per second over the broker, plus a snapshot from the camera and shrinking it in Home
  Assistant. Every PC with an open popup that refreshes has its own: two PCs ask the camera
  for two snapshots per second. With a `timeout` of 20 seconds that is about 5 MB per popup at most. Some cameras,
  such as battery cameras, do not like a request every second: leave it off for those.
- A popup wider than 1280 screen pixels gets a little less sharp from the second picture on.

## Buttons and pages

These need an app that announces `popup_actions` (app 0.5.0 or newer). With an older app the
action stops with a clear error when you use them; without them nothing changes.

Each button is a title, or a set of these fields:

| Field | | |
|---|---|---|
| `title` | required | The text on the button; longer than 40 characters is cut. |
| `id` | optional | 1-32 of `a-z 0-9 _`, returned as `button`. Without one it is made from the title: "Open door" becomes `open_door`. |
| `confirm` | optional | `true`: the first click turns the button orange with "Click again: ...", and only a second click within 5 seconds counts. A double click or a series of fast clicks does not count as two. |
| `path` | optional | A Home Assistant page that opens as well. |

- **A page is a path, never an address.** The user of the PC types the address of Home
  Assistant in the app (page **Connection**, *Home Assistant address*); it stays on that PC,
  and while it is empty nothing opens. The app opens the page in the default browser, only
  after a real click. The browser asks for your Home Assistant login when it does not have
  one yet.
- A path starts with one `/`, has at most 256 characters, and holds only letters, digits and
  `- . _ ~ /`, with `= & : , +` too after a `?` or `#`. Refused are the
  pages of Home Assistant that we know can hand out access or prepare a change from a link:
  everything under `/auth`, `/api`, `/config` (the settings, with the developer tools),
  `/hassio`, `/developer-tools`, `/marketplace` and `/hacs`, and every `_my_redirect` link.
  Another address (`//`) after the `?` or `#` is refused too. The action and the app both
  check this. What the link of a custom panel does is up to that panel.
- Clicks in the first 0.7 seconds do not count, so a click you were just making elsewhere
  does nothing; every click that comes too soon starts that time again. A click counts when the mouse button goes down and comes up on the same
  button; between the buttons nothing happens. Another mouse button closes the popup and
  opens nothing.
- The buttons work only while the popup is on the screen, and every popup has one answer.

**Example: the doorbell with *Talk* and *Open door*.** A click on the picture or on *Talk*
opens the page with the live camera. The door opens only on *Open door* with a second click.

> [!WARNING]
> A button may open a lock, a gate or anything like it only when all of these are true:
>
> - an active broker ACL lets only Home Assistant and this PC's own MQTT user reach
>   `popup/show`, `popup/update` and `popup/result` of this PC
>   ([Broker security](broker-security.md)). Without it, whoever can read the first and write
>   the last can open the door, and whoever can write one of the first two can put another
>   picture above the real button, so that you open the door for somebody else;
> - `confirm: true` is on;
> - the automation acts on the answer of *this* request (`response_variable`), not on the
>   event: the action stops waiting soon after the popup's timeout, so an answer that comes
>   later does nothing. Keep `timeout` short (20 seconds in the example);
> - you treat the MQTT password of this PC as a key to the door: it may write the answer;
> - you trust everybody who can use this PC while it is unlocked with the door.

```yaml
alias: Doorbell popup with buttons
mode: parallel  # a second ring gets its own popup and answer
max: 3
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
      width: 1000
      path: /lovelace/front-door
      buttons:
        - title: Talk
          id: talk
          path: /lovelace/front-door
        - title: Open door
          id: open
          confirm: true
        - title: Ignore
          id: ignore
    response_variable: popup
  - if:
      - condition: template
        value_template: "{{ popup.reason == 'clicked' and popup.button == 'open' }}"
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

With `mode: parallel` every ring waits for the answer of its own popup: the newer popup takes
the place of the older one, which answers `replaced`, so that run does nothing. Do not use
`mode: restart` here: a second ring would throw away the answer to the popup you are just
clicking.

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
