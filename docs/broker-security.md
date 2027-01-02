# Broker security

[← Back to the README](../README.md)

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

**Toast answers** ([send_toast](toast.md)). Whoever can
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

If you cannot meet these points, do not let a toast answer unlock anything. That the integration
refuses a [click that comes too late](toast.md#a-click-that-comes-too-late) (app 0.7.3 and
integration 0.7.1, or newer) helps against a bad network, not against somebody on the broker, who
can write any time there.

**Camera popups** ([show_popup](camera-popup.md)). Whoever can read
`teamshalink/my_pc/popup/show` sees the camera picture, and whoever can write it can show
a picture of their choice on the PC (at most one at a time, within the app's rate limits).
Whoever can write `teamshalink/my_pc/popup/result` can make the action return a wrong
reason. The ACL above already limits these topics to Home Assistant and the PC's own user;
the points under toast answers apply here too. With
[refresh](camera-popup.md#a-picture-that-refreshes) the newer pictures go over
`teamshalink/my_pc/popup/update`, which the same ACL lines cover: whoever can read it sees
about a picture per second while a popup is open, and whoever knows the id of the open popup
can change its picture, not its text or its buttons. With a button for a door that is enough
to mislead: somebody else's picture above the real *Open door*. The result of a button that
[leaves the popup open](camera-popup.md#a-button-that-leaves-the-popup-open) goes over
`teamshalink/my_pc/popup/feedback`, also covered by the same ACL lines: whoever can write it and
knows the id can make the popup say that a door opened, but cannot click or open anything.
If your ACL lists the topics one by one instead of with `#`, add `popup/feedback`
(new in app 0.7.1 and integration 0.7.0): Home Assistant writes it and the PC reads it.

With [buttons](camera-popup.md#buttons-and-pages) that matters more: whoever can read
`popup/show` and write `popup/result` can answer "clicked *Open door*" without anybody at
the PC. The second click (`confirm`) protects against a mistake at the PC, not against
somebody on the broker. So let a button open a lock, a gate or anything like it only when:

- the ACL is active and meets all the points under toast answers, for `popup/show`,
  `popup/update`, `popup/feedback` and `popup/result`: nobody else can read or write them;
- the button has `confirm: true`;
- the automation uses the answer of its own request (`response_variable`) and the popup has a
  short `timeout`, so the door only opens shortly after the bell. That the integration refuses a
  [click that comes too late](camera-popup.md#a-click-that-comes-too-late) (app 0.7.1 and
  integration 0.7.0, or newer) helps against a bad network, not against somebody on the broker,
  who can write any time there;
- you accept that the MQTT password of that PC is in effect a key to the door. The PC must be
  able to write `popup/result`, so whoever has its password can read the request and answer it
  from any device that reaches the broker, without the PC. Give every PC its own user and
  password, use TLS, and change the password when the PC leaves the house for good.

If you cannot meet these points, leave that button out. *Talk* or another button that only
opens a page is a smaller risk: whoever can write `popup/show` can choose a path on the Home
Assistant address that the user set on the PC, and the text of the popup. The pages listed in
[Buttons and pages](camera-popup.md#buttons-and-pages) that can hand out access or prepare a
change are refused. That address is never sent over MQTT, and nothing opens without a click on
the PC.

**Install requests** ([Install from Home Assistant](install-from-home-assistant.md)).
Whoever can write `teamshalink/my_pc/update/install` can make the app look for an update
now (at most 3 times, then once per 10 minutes) and, with "Ask before installing", show
its question on the PC. After Later the app throws the download away, so every new request
downloads the update again (about 13 MB) and shows the question again: up to about 3 plus
6 per hour. Installing still needs a quiet moment or the user's Install on the PC, and
only a signed release that passes its checks is installed. Whoever can
write `teamshalink/my_pc/update/result` can make the update entity show a wrong answer.
The ACL above already limits both topics to Home Assistant and the PC's own user.
