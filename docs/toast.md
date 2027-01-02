# Toast with a camera picture and buttons

[← Back to the README](../README.md)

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
> reach these topics. See [Broker security](broker-security.md), which has such an ACL.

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
| `too_late` | `null` | It was clicked, but the click reached Home Assistant too late to count. Needs app 0.7.3 and integration 0.7.1, or newer. See [A click that comes too late](#a-click-that-comes-too-late). |
| `dismissed` | `null` | Closed with the X. |
| `timeout` | `null` | Nobody reacted in time. With Do not disturb on, the toast goes straight to the notification centre, and a click from there may not reach the app: then this is `timeout` too. |
| `suppressed` | `null` | Not shown: notifications off for the app, its limits reached, Windows refused it, the picture check took too long, the app quit while it waited, or you shared your screen in Teams (dropped, pushed out of the queue by newer toasts, too many waiting, or expired before sharing ended; see [Screen sharing](sensors.md#screen-sharing)). |
| `invalid` | `null` | The app refused the request. |
| `no_answer` | `null` | No answer in time (the app drops requests above its rate limit without answering, or the PC or broker went away), or the entry was unloaded. "In time" is the timeout plus 15 seconds, or plus 45 seconds with a picture: the app checks pictures one at a time, a check may take up to 30 seconds, and the toast's own timeout only starts once it is shown. The 45 seconds cover one toast with a picture; a second one queued behind it only runs over if the app's check hangs (it normally takes milliseconds). |

Without `response_variable` the action returns at once. Either way, the same answer also
fires the event **`teams_ha_link_toast_result`** with `device_id` (the PC's device), `id`,
`button` and `reason`, exactly once per toast. Use it to react in another automation, or
with `wait_for_trigger`, without keeping a script busy. Stopping the script that waits
does not end the toast: its answer still fires the event.

### A click that comes too late

When the network of the PC drops out for a moment, a click can arrive up to about a minute
later. A door must not open by then. So app 0.7.3 and newer say with every click how long after
the request it was made, and the integration (0.7.1 or newer) refuses a click that was more than
**10 seconds** on its way, the same as [in a camera
popup](camera-popup.md#a-click-that-comes-too-late): the answer is `too_late`, without a button,
and the log of Home Assistant says so. This goes for every button and for a click on the toast
itself.

- How long the toast waited before the click does not matter: on the screen, in the notification
  centre, held back while the screen was shared, or while the PC slept.
- A toast that reached the PC late counts as well, and a click with a time that makes no sense is
  refused.
- **An older app or integration does not have this protection**: after a network dropout the
  click can still count, until the action stops waiting (see `no_answer` above).

The toast is gone after the click, so the user sees nothing of a refusal. To tell them, add this
after `send_toast` (with `response_variable: toast`):

```yaml
  - if:
      - condition: template
        value_template: "{{ toast.reason == 'too_late' }}"
    then:
      - action: teams_ha_link.send_toast
        data:
          device_id: 0123456789abcdef0123456789abcdef  # the same PC
          title: Front door
          message: Your click came too late, nothing was done.
```

**Privacy.** The picture also shows while the screen is shared, and possibly on the lock
screen. Leave the camera out during a meeting or while the PC is locked, as below.

**Example: the doorbell.** A toast with the camera picture and *Open door* / *Ignore*.
The door opens only on *Open door*, and only while the PC is unlocked and you are home:
a click on a locked PC's lock screen, or while you are away, does not open it. Use this
only with the broker ACL from [Broker security](broker-security.md) (see the warning
above), and only on a PC you trust with the door: anyone at that PC can click.
A click that [comes too late](#a-click-that-comes-too-late) is refused, but only with app 0.7.3
and integration 0.7.1, or newer. For a door a [camera popup](camera-popup.md#buttons-and-pages) is
the better choice: its button can ask for a second click (`confirm`), a toast button cannot.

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
