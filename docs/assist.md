# Assist: who is in a meeting

[← Back to the README](../README.md)

Ask Assist, by voice or text, in English or Dutch:

- "Is Martijn in a meeting?" / "Zit Martijn in een meeting?"
- "Is anyone in a call?" / "Zit er iemand in een gesprek?"
- "How long has Martijn been in a meeting?" / "Hoelang zit Martijn al in een meeting?"

With app 0.2.0 or newer the answer also says how long the meeting has been going on. When no
PC gives an answer, Assist says that it does not know; that is not the same as "no".

The duration starts again when the app restarts during a meeting, and it follows the PC's
clock: a clock that runs behind makes it too long.

## Set it up

1. **Add the person.** The answers come from the sensor of
   [a person in a meeting](../README.md#a-person-in-a-meeting). Without a person there is
   nothing to answer.
2. **Expose that sensor.** Under **Settings → Voice assistants → Expose**, add
   `binary_sensor.<person>_in_meeting_on_any_device`. Home Assistant does not expose it by
   itself. Everyone who can use that assistant can then ask about it; a person whose sensor
   is not exposed is never named.
3. **Do you use an AI agent** (such as Google Gemini, OpenAI or Claude) that may control Home
   Assistant (**Assist** turned on in its settings)? Then you are done: it gets the question
   as a tool.
4. **Do you use Home Assistant's own local agent?** An integration cannot bring its own
   sentences, so copy the file for your language to your configuration folder and restart
   Home Assistant:
   - [`docs/custom_sentences/en/teams_ha_link.yaml`](custom_sentences/en/teams_ha_link.yaml)
     to `/config/custom_sentences/en/teams_ha_link.yaml`;
   - [`docs/custom_sentences/nl/teams_ha_link.yaml`](custom_sentences/nl/teams_ha_link.yaml)
     to `/config/custom_sentences/nl/teams_ha_link.yaml`.

You can change the sentences in that file. A name matches the person's name in Home
Assistant, one of the person's aliases, or the first name if only one person has it.
