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
| `keep_open_time` | optional | Seconds the popup stays after a click on a button with `keep_open`, 10-60, default 20. See [A button that leaves the popup open](#a-button-that-leaves-the-popup-open). |

**The answer.** Called with `response_variable`, the action waits for the popup to end and
returns `{"id", "reason"}`, and for a popup with buttons `{"id", "button", "reason"}`. The
same answer also fires the event **`teams_ha_link_popup_result`** with `device_id` and those
fields, once per popup (only a popup that [stays open](#a-button-that-leaves-the-popup-open)
can give more events); without `response_variable` the action returns at once. Stopping the script that
waits does not end the popup.

| `reason` | Meaning |
|---|---|
| `clicked` | You clicked the popup, or one of its buttons: then `button` has the id of that button (`null` for the popup itself). |
| `too_late` | You clicked, but the click reached Home Assistant too late to count; `button` is `null`. Needs app 0.7.1 and integration 0.7.0, or newer. See [A click that comes too late](#a-click-that-comes-too-late). |
| `timeout` | It closed after its timeout. |
| `replaced` | A newer popup took its place. A popup on the screen stays until the newer picture passed the app's checks; a broken newer picture only answers `invalid` itself. |
| `suppressed` | Not shown, or taken away: you share your screen in Teams (as far as the app can see that: best effort), the PC is locked or another user is signed in, a Focus session is on, a full-screen app or game runs (also a slide show or a full-screen video), presentation mode is on, or you are in a call and turned **Show camera popups** off in the app (page **Notifications**, *During a call*). A packaged app in a window (Settings, the new Teams) or an open Start menu does not count; Do not disturb turned on by hand without a Focus session is not seen. Also: the app's limits reached, the picture could not be read in time, the app quit, or Windows refused the window. The app never queues a popup for later: an old doorbell picture has no use; see the toast fallback below. |
| `invalid` | The app refused the request. |
| `no_answer` | No answer in time (the app drops requests above its rate limit without answering, or the PC or broker went away), or the entry was unloaded. "In time" is the timeout plus 20 seconds: the timeout starts once the popup is on the screen, after the app has read the picture (at most 10 seconds) and, during a call, looked at Teams again (at most 3 seconds). |

### A click that comes too late

When the network of the PC drops out for a moment, a click can arrive up to about a minute
later. A door must not open by then. So app 0.7.1 and newer say with every click how long
after the request it was made (`elapsed_ms`), and the integration (0.7.0 or newer) compares
that with its own time since it sent the request. The difference is how long the two were on
their way; the clocks of the PC and Home Assistant do not have to agree. Above **10 seconds** the click does
not count: the answer is `too_late`, without a button, and the log of Home Assistant says so.
This goes for every button and for a click on the picture; with a `keep_open_time` below 20 the
limit for a button that leaves the popup open is lower (3.3 seconds at 10).

- How long you wait before you click does not matter, only how long the message took.
- A request that reached the PC late counts as well: you were then looking at an old picture.
- A click with a time that makes no sense is refused too. An older app does not send the time:
  its clicks count as before.
- The page of a button (`path`) is opened by the app itself, at the click.
- A suspend of the machine that runs Home Assistant counts as time (since integration 0.7.1). A
  pause of the virtual machine that Home Assistant runs in does not: its clock stands still then.
  Paused between the request and the click, a click that came in time can be refused; paused just
  after the click, a late click can still count.

A button that leaves the popup open says "Failed" by itself. After any other click the popup is
already gone, so the user sees nothing. To tell them, add this after `show_popup` (with
`response_variable: popup`), here as a toast on the same PC:

```yaml
  - if:
      - condition: template
        value_template: "{{ popup.reason == 'too_late' }}"
    then:
      - action: teams_ha_link.send_toast
        data:
          device_id: 0123456789abcdef0123456789abcdef  # the same PC
          title: Front door
          message: Your click came too late, nothing was done.
```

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
- It stops as soon as the popup is closed or its time is over (a popup that
  [stays open](#a-button-that-leaves-the-popup-open) after a click keeps getting pictures), the PC goes offline, a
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
| `keep_open` | optional | `true`: the popup stays after the click and shows what came of it. See [A button that leaves the popup open](#a-button-that-leaves-the-popup-open). |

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
- The buttons work only while the popup is on the screen, and `show_popup` returns one answer.

**Example: the doorbell with *Talk* and *Open door*.** A click on the picture or on *Talk*
opens the page with the live camera. The door opens only on *Open door* with a second click.

> [!WARNING]
> A button may open a lock, a gate or anything like it only when all of these are true:
>
> - an active broker ACL lets only Home Assistant and this PC's own MQTT user reach
>   `popup/show`, `popup/update`, `popup/feedback` and `popup/result` of this PC
>   ([Broker security](broker-security.md)). Without it, whoever can read the first and write
>   the last can open the door, and whoever can write one of the first two can put another
>   picture above the real button, so that you open the door for somebody else;
> - `confirm: true` is on;
> - the automation acts on the answer of *this* request (`response_variable`), not on the
>   event: the action stops waiting soon after the popup's timeout, so an answer that comes
>   later does nothing. Keep `timeout` short (20 seconds in the example);
> - the PC runs app 0.7.1 or newer, with this integration at 0.7.0 or newer: then a click
>   that was more than 10 seconds on its way is
>   [refused](#a-click-that-comes-too-late). **An app older than 0.7.1 does not have this
>   protection**: after a network dropout its click can still open the door, until the action
>   stops waiting (20 seconds after the popup's timeout);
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

## A button that leaves the popup open

Normally a click closes the popup. With a button for a door that is just when you want to see
who comes in, and whether it opened. Give that button `keep_open: true`. It needs
app 0.7.1 or newer (`popup_keep_open`) and integration 0.7.0 or newer. With an older app nothing
goes wrong: the click works, the popup closes as before, and `update_popup` does nothing.

1. After the click (with `confirm`: the second one) `show_popup` returns its answer at once, so
   the automation goes on. The popup stays and its picture keeps refreshing (with
   `refresh: true`). The button says "Busy..." and is off, so it runs once per popup. The other
   buttons keep working.
2. The automation says what came of it with **`teams_ha_link.update_popup`** (*Camerapopup
   bijwerken* in Dutch), and the button shows it, in green or red.
3. Without that the button says "No answer from Home Assistant" after 15 seconds (sooner when
   `keep_open_time` is below 20). The app never says by itself that something worked.
   A click that came [too late](#a-click-that-comes-too-late) is answered `too_late`, and the
   integration itself makes the button say "Failed"; `update_popup` then does nothing.
4. The popup closes `keep_open_time` seconds after the click, whatever was left of `timeout`.
   The user can close it sooner, and it still goes away at once for a shared screen or a locked
   PC.

| Field of `update_popup` | | |
|---|---|---|
| `device_id` | required | The same PC as in `show_popup`. |
| `popup_id` | required | `popup.id` from the answer of `show_popup`. |
| `success` | required | `true` or `false`; a template may give it. |
| `message` | optional | A few words for on the button, on one line, cut at 40 characters. Without it: "Done" or "Failed" in the language of the app. |
| `button` | optional | The id of the button. Without it the button from the answer; only needed when more than one button has `keep_open`. |

Only the first result for a button counts. When the popup is closed by then, or was replaced by
a newer one, nothing happens and there is no error (a line in the debug log says so): a result
never shows up on another popup.

**Example: open the door and see it happen.** This is the example above with `refresh`,
`keep_open` and the result. `continue_on_error` lets the automation get to `update_popup` when
the lock gives an error too.

```yaml
alias: Doorbell popup that shows whether the door opened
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
      refresh: true
      buttons:
        - title: Open door
          id: open
          confirm: true
          keep_open: true
        - title: Ignore
          id: ignore
    response_variable: popup
  - if:
      - condition: template
        value_template: "{{ popup.reason == 'clicked' and popup.button == 'open' }}"
    then:
      - action: lock.unlock
        target:
          entity_id: lock.front_door
        continue_on_error: true
      - wait_template: "{{ is_state('lock.front_door', 'unlocked') }}"
        timeout: 10  # below the 15 seconds the popup waits
      - action: teams_ha_link.update_popup
        data:
          device_id: 0123456789abcdef0123456789abcdef
          popup_id: "{{ popup.id }}"
          success: "{{ wait.completed }}"
          message: "{{ 'Unlocked' if wait.completed else 'Not unlocked' }}"
```

- Wait for something that really proves it: the state of the lock, or better a contact on the
  door. A lock that was already unlocked makes this template true at once. For `lock.open`, look
  in **Developer tools > States** which states your lock goes through (`opening`, `open` or
  only `unlocked`) and wait for those.
- Extra conditions, such as somebody being home, go inside `then` with their own `else` that
  calls `update_popup` with `success: false`. Otherwise the button only says that there was no
  answer.
- When more than one button has `keep_open`, the answer of `show_popup` holds only the first
  one that was clicked. Every click also fires `teams_ha_link_popup_result`, with the same `id`.
  For a lock, act on the answer and not on the event (see the warning above).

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
