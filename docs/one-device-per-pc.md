# One device per PC (migration)

[← Back to the README](../README.md)

With app 0.2.0 or newer, the integration can own the PC's entities itself, so the PC
becomes **one device** under Teams HA Link instead of an MQTT device plus a companion
device.

- **Only on your click.** A repair "Move the entities of *PC* to this integration" appears.
  Nothing changes until you click **Submit** there. Make a backup of Home Assistant first.
- **Allow it on the PC.** Home Assistant then asks the app to turn its MQTT discovery
  off. Go to the PC right away and click **Allow** in the notification; it waits about 25
  seconds. After a refusal, or no answer in time, the app asks nothing for 10 minutes;
  after three refusals not until it restarts, or until you turn *Home Assistant may turn
  MQTT discovery on or off* off and on again in the app, under **Connection → Advanced**.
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
  on the broker (see the `write` rule under [Broker security](broker-security.md)), or a
  second app publishes with the same device id. The way out: turn **Create the entities with MQTT
  discovery** on and off again in the app (**Connection → Advanced**), so the app clears its discovery configs once more; or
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
  the PC does not end up without entities; otherwise turn it on in the app (**Connection → Advanced**).
  MQTT then creates **new** entities: with the app's entity_ids, but without the old
  registry ids and without your settings (names, areas, labels, exposure). To get
  everything back as it was, restore the backup you made before the migration instead.
- **Unknown values.** An entity of this integration shows `unknown` for a value it cannot
  read. The app's MQTT binary sensors kept their previous state in that case.
