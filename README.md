# 💼 Teams HA Link for Home Assistant

The companion integration for the Windows tray app
[Teams HA Link](https://github.com/mhoogenbosch/teams-ha-link), which tells Home Assistant
whether you are in a Microsoft Teams meeting, muted or on camera.

```text
app on the PC → your MQTT broker → this integration in Home Assistant
```

The app also works without this integration, through MQTT discovery. The integration adds
one device per PC, automation triggers, camera pictures on the PC and more, as listed
below. The app's manual explains the PC side:
[English](https://github.com/mhoogenbosch/teams-ha-link/blob/main/docs/manual.en.md) ·
[Nederlands](https://github.com/mhoogenbosch/teams-ha-link/blob/main/docs/handleiding.nl.md).

> Teams HA Link is not affiliated with, endorsed by or sponsored by Microsoft.
> "Microsoft Teams" is a trademark of Microsoft Corporation.

<a id="requirements"></a>

## 📋 Requirements

- Home Assistant 2026.12 or newer, with the MQTT integration set up.
- Teams HA Link on each PC, connected to the same MQTT broker. Use the newest version;
  the table below shows what an older app lacks.

<a id="installation"></a>

## 📦 Installation

<a id="installation-hacs-custom-repository"></a>

The integration is a custom repository in the [Marketplace](https://www.home-assistant.io/integrations/marketplace/), which is part of Home
Assistant and replaces HACS.

1. In Home Assistant, open **Settings → Marketplace**.
2. Choose **Add from link** (upper right). The Marketplace asks you to connect GitHub for this.
3. Enter `https://github.com/mhoogenbosch/teams-ha-link-ha` and choose **Add**.
4. Open **Teams HA Link** and install it.
5. Restart Home Assistant.
6. Running PCs now appear under **Settings → Devices & services → Discovered**. Or choose
   **Add integration → Teams HA Link → A PC running Teams HA Link**.

To add a person: **Add integration → Teams HA Link → A person**. Change their PCs later
with **Configure** on that entry.

Does the PC already have entities from MQTT discovery? Read
[One device per PC](docs/one-device-per-pc.md) before you click the repair that moves them.

<a id="what-it-adds"></a>

## ✨ What it adds

| Feature | What you get | App version |
|---|---|---|
| Automatic discovery | Every PC running the app appears under *Discovered*; one click adds it | 0.1 |
| [One device per PC](docs/one-device-per-pc.md) | The integration takes over the PC's entities and keeps every entity_id, its history and statistics | 0.2.0 |
| [Triggers and conditions](#triggers-and-conditions) | *Meeting started*, *Camera switched on*, *Muted* and more in the automation editor | 0.1 |
| [A person in a meeting](#a-person-in-a-meeting) | One sensor per person over all their PCs | 0.1 |
| [Audio output](docs/sensors.md#audio-output) | Whether calls play on a headset or on speakers | 0.3.2 |
| [Idle minutes](docs/sensors.md#idle-minutes) | Minutes since the last keyboard, mouse, touch or pen input | 0.3.2 |
| [Screen sharing](docs/sensors.md#screen-sharing) | On while you share your screen in Teams; the app then holds toasts back | 0.3.2 |
| [Displays and power](docs/sensors.md#displays-and-power) | How many displays are active, whether an external one is connected, and mains power or battery | 0.5.0 |
| [Statistics per hour](docs/sensors.md#statistics-per-hour) | Meeting minutes and meetings at the hour they took place, also for days the PC was away | 0.2.0 |
| [Toast](docs/toast.md) | `teams_ha_link.send_toast`: a notification with a camera picture and up to three buttons, which returns the clicked button. A click that [comes too late](docs/toast.md#a-click-that-comes-too-late) does not count | 0.2.0, refusing late clicks 0.7.3 |
| [Camera popup](docs/camera-popup.md) | `teams_ha_link.show_popup`: a large camera picture in the corner of the screen, without taking the focus, with up to three buttons, a page to open, a picture that can refresh every second, and a button that leaves it open to show whether it worked (`teams_ha_link.update_popup`). A click that [comes too late](docs/camera-popup.md#a-click-that-comes-too-late) does not count | 0.3.2, buttons, page and refresh 0.5.0, leaving it open and refusing late clicks 0.7.1 |
| [Assist](docs/assist.md) | "Is Martijn in a meeting?", by voice or text, in English and Dutch | 0.1, how long 0.2.0 |
| [Updates](#updates) | The installed and the latest app version, with an [Install](docs/install-from-home-assistant.md) button | 0.1, Install 0.3.2 |
| [Repairs](#repairs-and-diagnostics) and diagnostics | A repair when something needs your attention; a diagnostics file without names | 0.1 |
| [Blueprints](#blueprints) | A do-not-disturb lamp, and lower media volume during meetings | 0.1 |

The integration is in Dutch and English. The linked pages have the details and example
automations.

<a id="triggers-and-conditions"></a>

### ⚡ Triggers and conditions

In the automation editor, pick the PC's Teams HA Link device and choose *Meeting started*,
*Meeting ended*, *Camera switched on/off*, *Muted* or *Unmuted*, or the matching
conditions. Triggers fire only on a real change between on and off:

- a sensor coming back from `unknown` (for example after a restart) does not count as a
  meeting starting;
- *Meeting ended* does not fire when the PC goes offline during a meeting (on, then
  unavailable, then off).

<a id="a-person-in-a-meeting"></a>

### 🧑‍💻 A person in a meeting

Add a person and choose their PCs, say a work laptop and a home desktop. You get
`binary_sensor.<person>_in_meeting_on_any_device`:

- **on** when any of those PCs is in a meeting;
- **off** when at least one PC says no and none says yes;
- **unknown** only when none of the PCs gives an answer. Unknown is not the same as "no".

<a id="updates"></a>

### 🔄 Updates

The update entity checks GitHub at most every six hours, without an account or token, and
ignores drafts and pre-releases. The app updates itself: from version 0.2.2 on, the
installed app installs signed releases on its own, never during a meeting or call, or asks
first, as set on the PC. Install the latest release once by hand if the PC runs 0.2.1 or
older. With app 0.3.2 or newer (its installed copy) the entity also gets **Install**: see
[Install from Home Assistant](docs/install-from-home-assistant.md).

<a id="repairs-and-diagnostics"></a>

### 🩺 Repairs and diagnostics

Home Assistant raises a repair when:

- a PC runs an app that is a minor version (or more) behind;
- the app speaks a newer protocol than this integration understands (or its protocol number
  is missing or invalid): update the integration. A PC you already added keeps working with what protocol 1 offers; a new PC
  cannot be added until then. All app versions so far use protocol 1.
  The app's plain MQTT entities keep working whatever the protocol;
- the app reports that it does not recognise the format of the Teams log any more, usually
  after a Teams update; it clears itself once the app can read the log again;
- a PC's entities can move to this integration, or that move waits (see
  [One device per PC](docs/one-device-per-pc.md));
- MQTT discovery was turned back on in the app after that move, or the app does not let
  Home Assistant change that setting;
- the app was removed from a PC with **Remove app data** and nothing new arrives within 45
  seconds. The repair offers to remove that PC's integration entry, asks for confirmation
  first, and clears itself if the PC comes back. A PC that is merely offline, or whose info
  message is missing at startup, never raises it. A PC that was never added disappears
  from *Discovered*, as long as Home Assistant is connected to the broker at that moment.

*Download diagnostics* gives the app's info message (its checked fields only), the latest
release and the state of all the PC's entities. PC names, device names (also the sound
device's `device_name`), person names and device ids are removed, also inside entity ids.
Values of one or two characters are only removed from name fields, not from other text.

<a id="the-companion-device"></a>

### 🔗 The companion device

Until you move a PC's entities to this integration, they stay on the device that MQTT
discovery made. Since Home Assistant 2026.10 a device can belong to only one integration,
so this integration adds a small device per PC next to it, called "Teams HA Link (*PC
name*) companion". It holds the update entity and the triggers and conditions, shows the
app version and architecture, and is linked to the MQTT device ("connected via"). After the
move there is one device.

<a id="blueprints"></a>

## 🧩 Blueprints

Two automation blueprints live in this repository (not inside the integration). Import them
with the button, or paste the raw URL under **Settings → Automations & scenes → Blueprints
→ Import blueprint**. Both work with a PC's "In meeting" sensor and with a person's "in a
meeting on any device" sensor, and both leave things alone while that sensor is unknown or
unavailable. They only undo their change on a real "in a meeting" to "not in a meeting"
change: if the PC goes offline during a meeting, the lamp stays on and the volume stays low
until you change it.

<a id="do-not-disturb-lamp"></a>

### 🚦 Do-not-disturb lamp

Turns a lamp on in a colour during a meeting and off afterwards.

[![Import blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fmhoogenbosch%2Fteams-ha-link-ha%2Fmain%2Fblueprints%2Fautomation%2Fteams_ha_link%2Fdo_not_disturb_lamp.yaml)

Raw URL: `https://raw.githubusercontent.com/mhoogenbosch/teams-ha-link-ha/main/blueprints/automation/teams_ha_link/do_not_disturb_lamp.yaml`

<a id="lower-media-volume-during-meetings"></a>

### 🔉 Lower media volume during meetings

Lowers chosen media players during a meeting and raises them again afterwards, unless someone changed the volume in between.

[![Import blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fmhoogenbosch%2Fteams-ha-link-ha%2Fmain%2Fblueprints%2Fautomation%2Fteams_ha_link%2Flower_media_volume_during_meetings.yaml)

Raw URL: `https://raw.githubusercontent.com/mhoogenbosch/teams-ha-link-ha/main/blueprints/automation/teams_ha_link/lower_media_volume_during_meetings.yaml`

<a id="dashboard-card-example"></a>

## 📊 Dashboard card example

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
are counted correctly once the laptop reconnects, but they all land on the day of the
reconnect. To see them on the right day, use the
[statistics per hour](docs/sensors.md#statistics-per-hour) instead.

<a id="broker-security"></a>

## 🔒 Broker security

The integration trusts what arrives on `teamshalink/#`. Without access control on the
broker, every MQTT client that can connect can pose as a PC, see the camera pictures and
answer a toast in your place. Give each PC its own broker user that can only reach its own
topics.

> [!WARNING]
> **Do not let a toast answer open a lock, a gate or anything like it** unless
> your broker passes every check under *Toast answers* in
> [Broker security](docs/broker-security.md). Pasting the example rules alone is not enough.

<a id="privacy"></a>

## 🕵️ Privacy

- The integration only listens to MQTT through Home Assistant's own MQTT integration. It
  holds no tokens and opens no connections to your PCs. The only outside call is the public
  GitHub API for the latest release.
- The app never sends sound. *Audio output* carries only the kind of the sound device and,
  only when turned on in the app (off by default), its name (at most 64 characters), which
  diagnostics remove.
- *Idle minutes* is only a number of minutes since the last input: no keys, no hooks. Its
  history does show when someone is active at the PC.
- *Displays*, *External display* and *On AC power* are only a number and two on/off values: no
  names, serial numbers or resolutions. Their history can show when a laptop was at a desk.
- *Screen sharing* is only on, off or unknown: the app reads a button label in Teams, never
  the screen.
- Camera pictures for a toast or popup are sent by Home Assistant over your broker; the app
  keeps them in memory only.

<a id="more"></a>

## 📚 More

- 📜 [Changelog](CHANGELOG.md)
- 🔌 [Protocol design](docs/PROTOCOL-2-PROPOSAL.md): the topics and messages between the app
  and this integration
- 🐞 [Report a problem](https://github.com/mhoogenbosch/teams-ha-link-ha/issues)

The icon and logo in `custom_components/teams_ha_link/brand/` are rendered from the app's
artwork with `scripts/render_brand.py`.

<a id="licence"></a>

## 📄 Licence

MIT, see [LICENSE](LICENSE).

