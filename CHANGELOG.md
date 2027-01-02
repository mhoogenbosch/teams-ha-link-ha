# Changelog

All notable changes to this integration. Each entry has a short Dutch summary.

## v0.7.1 - 2027-01-02

A click on a toast that arrives too late no longer counts, as for the camera popup since v0.7.0.
**This needs app 0.7.3 or newer**, which comes out after this version. Until the PC runs it,
clicks on a toast count as before, and everything else works with the app you have. **Restart Home
Assistant after the update.**
*NL: Een klik op een melding (toast) die te laat aankomt, telt niet meer, net als bij de
camerapopup sinds v0.7.0. **Dit vraagt app 0.7.3 of nieuwer**, die na deze versie uitkomt. Tot de
pc die draait, tellen klikken op een melding zoals voorheen, en al het andere werkt met de app die
je hebt. **Herstart Home Assistant na de update.***

- **Security: a click on a toast that arrives too late no longer counts.** When the network of the
  PC drops out, a click can arrive up to about a minute later and still open a door. With app
  0.7.3 or newer, a click that was on its way for more than 10 seconds gives the answer `too_late`
  without a button, so an automation that checks the button does not open the door. How long the
  toast waited before the click does not matter, also in the notification centre. A toast that
  itself reached the PC too late can give `too_late` as well, even when you clicked at once. The
  toast is gone after the click and says nothing; there is an
  [example](https://github.com/mhoogenbosch/teams-ha-link-ha/blob/v0.7.1/docs/toast.md#a-click-that-comes-too-late) that tells the user.
  *NL: **Beveiliging: een klik op een melding die te laat aankomt, telt niet meer.** Valt het
  netwerk van de pc even weg, dan kan een klik tot ongeveer een minuut later aankomen en alsnog
  een deur openen. Met app 0.7.3 of nieuwer geeft een klik die langer dan 10 seconden onderweg
  was het antwoord `too_late` zonder knop, dus een automatisering die op de knop controleert,
  opent de deur niet. Hoe lang de melding op de klik wachtte maakt niet uit, ook niet in het
  meldingencentrum. Een melding die zelf te laat bij de pc aankwam, kan ook `too_late` geven, zelfs
  als je meteen klikte. De melding is na de klik weg en zegt zelf niets; er is een
  [voorbeeld](https://github.com/mhoogenbosch/teams-ha-link-ha/blob/v0.7.1/docs/toast.md#a-click-that-comes-too-late) dat het de gebruiker vertelt.*
- **Fixed: a sleep of the machine that runs Home Assistant no longer confuses this check**, also
  for the camera popup. A late click could still count, and a click in time could be refused. The
  time asleep now counts.
  *NL: **Opgelost: slaapstand van de machine waarop Home Assistant draait, brengt deze controle
  niet meer in de war**, ook bij de camerapopup. Een late klik kon toch tellen, en een klik op tijd
  kon worden geweigerd. De tijd in slaapstand telt nu mee.*
- **The new functions of v0.7.0 need app 0.7.1 or newer.** App 0.7.0 was never released, so the
  documentation and the help texts in Home Assistant now name app 0.7.1. This changes nothing in
  how the integration works.
  *NL: **De nieuwe functies van v0.7.0 vragen app 0.7.1 of nieuwer.** App 0.7.0 is nooit
  uitgebracht, dus de documentatie en de uitlegteksten in Home Assistant noemen nu app 0.7.1. Dit
  verandert niets aan de werking van de integratie.*

## v0.7.0 - 2027-01-01

For app 0.7.0: a button in the camera popup can leave the popup open and show whether it worked,
and a click that arrives too late no longer counts. **Update this integration first, then
the app**: both functions need the two of them at 0.7.0 or newer. With an older app everything
keeps working as before. Restart Home Assistant after the update.
*NL: Voor app 0.7.0: een knop in de camerapopup kan de popup open laten en tonen of het gelukt
is, en een klik die te laat aankomt, telt niet meer. **Werk eerst deze integratie bij, dan
de app**: voor beide functies moeten ze allebei 0.7.0 of nieuwer zijn. Met een oudere app blijft
alles werken zoals het was. Herstart Home Assistant na de update.*

- **New: a popup button that leaves the popup open and shows whether it worked.** Turn on
  *Keep the popup open* (`keep_open`) for a button, for example *Open door*. After the click the
  camera popup stays for 20 seconds, or the time you set with `keep_open_time`; with *Refresh
  the picture* on you keep seeing new pictures. Your automation reports the result with the new
  action *Update camera popup* (`teams_ha_link.update_popup`), and the button shows it. There is
  an [example](https://github.com/mhoogenbosch/teams-ha-link-ha/blob/v0.7.0/docs/camera-popup.md#a-button-that-leaves-the-popup-open). Needs app 0.7.0 or
  newer; with an older app the click works and the popup closes as before.
  *NL: **Nieuw: een popupknop die de popup open laat en toont of het gelukt is.** Zet *Laat de
  popup open* (`keep_open`) aan voor een knop, bijvoorbeeld *Deur openen*. Na de klik blijft de
  camerapopup 20 seconden staan, of zo lang als je met `keep_open_time` instelt; met *Foto
  verversen* aan blijf je nieuwe foto's zien. Je automatisering meldt het resultaat met de
  nieuwe actie *Camerapopup bijwerken* (`teams_ha_link.update_popup`), en de knop toont het. Er
  is een [voorbeeld](https://github.com/mhoogenbosch/teams-ha-link-ha/blob/v0.7.0/docs/camera-popup.md#a-button-that-leaves-the-popup-open). Vraagt app 0.7.0
  of nieuwer; met een oudere app werkt de klik en sluit de popup zoals voorheen.*
- **Check your broker ACL if it lists the topics one by one.** Showing the result uses the new
  topic `popup/feedback`: Home Assistant writes it and the PC reads it. An ACL with `#`, as in
  [Broker security](https://github.com/mhoogenbosch/teams-ha-link-ha/blob/v0.7.0/docs/broker-security.md), already covers it.
  *NL: **Controleer de ACL van je broker als de topics er een voor een in staan.** Het resultaat
  tonen gaat via het nieuwe topic `popup/feedback`: Home Assistant schrijft het en de pc leest
  het. Een ACL met `#`, zoals in [Broker security](https://github.com/mhoogenbosch/teams-ha-link-ha/blob/v0.7.0/docs/broker-security.md), dekt dit al.*
- **Security: a click in a camera popup that arrives too late no longer counts.** When the
  network of the PC dropped out, a click could arrive up to about a minute later and still open
  a door. A click that was on its way for more than 10 seconds now gives the answer `too_late`
  without a button, so your automation does not open the door. Needs app 0.7.0 or newer; clicks
  from an older app count as before. Clicks on the buttons of a toast are not checked yet.
  *NL: **Beveiliging: een klik in een camerapopup die te laat aankomt, telt niet meer.** Viel
  het netwerk van de pc even weg, dan kon een klik tot ongeveer een minuut later aankomen en
  alsnog een deur openen. Een klik die langer dan 10 seconden onderweg was, geeft nu het antwoord
  `too_late` zonder knop, dus je automatisering opent de deur niet. Vraagt app 0.7.0 of nieuwer;
  klikken van een oudere app tellen zoals voorheen. Klikken op de knoppen van een toast worden
  nog niet gecontroleerd.*

## v0.6.0 - 2026-12-29

For app 0.5.0: buttons in the camera popup, a click that opens a page of Home Assistant, a
picture that refreshes, and sensors for displays and mains power. **Update this integration
first, then the app.** Works with older apps too: everything keeps working as before, and only
the new functions are missing until the PC runs app 0.5.0. Restart Home Assistant after the
update.
*NL: Voor app 0.5.0: knoppen in de camerapopup, een klik die een pagina van Home Assistant
opent, een foto die ververst, en sensoren voor beeldschermen en netstroom. **Werk eerst deze
integratie bij, dan de app.** Werkt ook met oudere apps: alles blijft werken zoals het was, en
alleen de nieuwe functies ontbreken tot de pc app 0.5.0 draait. Herstart Home Assistant na de
update.*

- **New: buttons in the camera popup, and a click that opens a Home Assistant page.** The
  action *Show camera popup* takes up to three buttons, each with an optional second click to
  confirm and an optional page; a click on the picture can open a page too. The answer says
  which button was clicked. Only the path of a page is sent; the PC's user sets the address
  in the app. Needs app 0.5.0 or newer; without the new fields nothing changes.
  *NL: **Nieuw: knoppen in de camerapopup, en een klik die een pagina van Home Assistant
  opent.** De actie *Camerapopup tonen* kent tot drie knoppen, elk naar keuze met een tweede
  klik als bevestiging en met een pagina; ook een klik op de foto kan een pagina openen. In
  het antwoord staat op welke knop is geklikt. Alleen het pad van een pagina wordt verstuurd;
  het adres stel je in de app op de pc in. Vraagt app 0.5.0 of nieuwer; zonder de nieuwe
  velden verandert er niets.*
- **New: a camera popup that refreshes its picture.** With *Refresh the picture* in the
  action *Show camera popup*, Home Assistant sends a new picture about every second while the
  popup is open. Off by default; needs app 0.5.0 or newer.
  *NL: **Nieuw: een camerapopup die zijn foto ververst.** Met *Foto verversen* in de actie
  *Camerapopup tonen* stuurt Home Assistant ongeveer elke seconde een nieuwe foto zolang de
  popup open is. Staat standaard uit; vraagt app 0.5.0 of nieuwer.*
- **New: displays and power (app #6).** With an app that lists them, a PC gets the sensor
  *Displays* and the binary sensors *External display* and *On AC power*. See
  [Displays and power](docs/sensors.md#displays-and-power). Needs app 0.5.0 or newer.
  *NL: **Nieuw: beeldschermen en voeding (app #6).** Met een app die ze meldt krijgt een pc de
  sensor *Beeldschermen* en de binaire sensoren *Extern beeldscherm* en *Op netstroom*. Vraagt
  app 0.5.0 of nieuwer.*

## v0.5.1 - 2026-12-28

- **Fixed: Home Assistant took about five minutes longer to start with v0.5.0.** When a PC had
  new meeting hours, the import of the statistics waited for the database, which only
  continues once Home Assistant has started. The import now runs in the background.
  *NL: **Opgelost: Home Assistant deed er met v0.5.0 ongeveer vijf minuten langer over om te
  starten.** Had een pc nieuwe vergaderuren, dan wachtte de import van de statistieken op de
  database, die pas verdergaat als Home Assistant is gestart. De import loopt nu op de
  achtergrond.*

## v0.5.0 - 2026-12-28

Ask Assist who is in a meeting, see meeting minutes at the hour they took place, and get a
repair when a Teams update makes the log unreadable. Moving a PC's entities to this
integration is offered again with app 0.3.2 or newer. **Needs Home Assistant 2026.12 or
newer.** Restart Home Assistant after the update.
*NL: Vraag Assist wie er in een meeting zit, zie vergaderminuten op het uur waarin ze
vielen, en krijg een reparatiemelding als een update van Teams het log onleesbaar maakt. Het
overzetten van de entiteiten van een pc wordt weer aangeboden met app 0.3.2 of nieuwer.
**Vraagt Home Assistant 2026.12 of nieuwer.** Herstart Home Assistant na de update.*

- **Fixed: moving a PC's entities was not offered with app 0.3.2 or newer.** The integration
  took the app's camera popup function for an unknown entity. The repair "Move the entities
  of *PC* to this integration" then never appeared. PCs that were moved before are not
  affected.
  *NL: **Opgelost: het overzetten van de entiteiten van een pc werd niet aangeboden met app
  0.3.2 of nieuwer.** De integratie zag de camerapopup van de app aan voor een onbekende
  entiteit. De reparatie om de entiteiten over te zetten verscheen daardoor nooit. Pc's die
  al waren overgezet, hebben hier geen last van.*
- **New: meeting minutes and meetings per hour in long-term statistics (#11).** Hours in which
  the PC was away from home land at their own hour once it reconnects, up to 14 days back.
  See [Statistics per hour](docs/sensors.md#statistics-per-hour). Needs app 0.2.0 or newer.
  *NL: **Nieuw: vergaderminuten en vergaderingen per uur in de langetermijnstatistieken
  (#11).** Uren waarin de pc niet thuis was, komen na het verbinden op hun eigen uur te
  staan, tot 14 dagen terug. Vraagt app 0.2.0 of nieuwer.*
- **New: a repair when the app can no longer read the Teams log (#14)**, usually after a Teams
  update. It clears itself once the log is readable again. Needs app 0.1.3 or newer.
  *NL: **Nieuw: een reparatiemelding als de app het Teams-log niet meer kan lezen (#14)**,
  meestal na een update van Teams. Hij verdwijnt vanzelf zodra het log weer leesbaar is.
  Vraagt app 0.1.3 of nieuwer.*
- **New: ask Assist who is in a meeting (#15).** "Is Martijn in a meeting?", "Is anyone in a
  call?", with the time the meeting has been going on. AI agents get it as a tool; for the
  local agent, copy a file with sentences. See [Assist](docs/assist.md).
  *NL: **Nieuw: vraag Assist wie er in een meeting zit (#15).** "Zit Martijn in een
  meeting?", "Zit er iemand in een gesprek?", met hoelang de meeting al duurt. AI-assistenten
  krijgen het als hulpmiddel; voor de lokale assistent kopieer je een bestand met zinnen.*
- **Home Assistant 2026.12 is now the minimum** (was 2026.10). HACS does not offer this
  version on an older Home Assistant.
  *NL: **Home Assistant 2026.12 is nu het minimum** (was 2026.10). HACS biedt deze versie
  niet aan op een oudere Home Assistant.*
- **Documentation: a shorter README.** The details moved to pages of their own in `docs/`;
  setting names follow the new window of app 0.4.0. Corrected: the features of v0.4.0 below
  need app **0.3.2** or newer (app 0.3.0 and 0.3.1 were never released).
  *NL: **Documentatie: een kortere README.** De details staan nu op eigen pagina's in
  `docs/`; de namen van instellingen volgen het nieuwe venster van app 0.4.0. Verbeterd: de
  functies van v0.4.0 hieronder vragen app **0.3.2** of nieuwer (app 0.3.0 en 0.3.1 zijn
  nooit uitgebracht).*

## v0.4.0 - 2026-12-26

For app 0.3.0: three new sensors (Audio output, Idle minutes, Screen sharing), the camera
popup `teams_ha_link.show_popup`, and **Install** on the update entity. Each needs app
0.3.0 or newer; with an older app the sensors are not created, the action stops with a
clear error and the update entity stays read-only. Works with older apps too; the new
features appear once the PC runs app 0.3.0.
*NL: Voor app 0.3.0: drie nieuwe sensoren (Audio-uitvoer, Inactieve minuten, Scherm delen),
de camerapopup `teams_ha_link.show_popup`, en **Installeren** bij de update-entiteit. Elk
vraagt app 0.3.0 of nieuwer; met een oudere app worden de sensoren niet aangemaakt, stopt de
actie met een duidelijke fout en blijft de update-entiteit alleen-lezen. Werkt ook met
oudere apps; de nieuwe functies verschijnen zodra de pc app 0.3.0 draait.*

### New

- **Camera popup** (app #101). New action `teams_ha_link.show_popup`
  (`mdi:image-frame`): with an app that announces `popup_image` (app PR #110), it sends a
  camera snapshot to the PC, which shows it in a window in the bottom-right corner that
  never takes the focus and closes after `timeout` (5-120 s, default 15) or a click.
  `width` (240-1600 logical pixels, default 640) sets the size; the app keeps it within
  90 % of the screen. The picture is a JPEG of at most twice the width (at most 1920 px)
  and 768 KiB; without a usable picture the action stops with an error. With response
  data it returns `{id, reason}` (`clicked`, `timeout`, `replaced`, `suppressed`,
  `invalid`, `no_answer` after the timeout plus 20 s); the event
  `teams_ha_link_popup_result` carries the same. Without the capability, a clear error.
  README: section "Camera popup" with a doorbell example, a fallback to a toast when the
  popup is `suppressed`, broker security and privacy.
  *NL: **Camerapopup** (app #101). Nieuwe actie `teams_ha_link.show_popup`
  (`mdi:image-frame`): met een app die `popup_image` meldt (app-PR #110) stuurt hij een
  camerasnapshot naar de pc, die hem toont in een venster rechtsonder dat nooit de focus
  pakt en sluit na `timeout` (5-120 s, standaard 15) of een klik. `width` (240-1600
  logische pixels, standaard 640) bepaalt de grootte; de app houdt hem binnen 90 % van het
  scherm. De foto is een JPEG van hooguit twee keer de breedte (hooguit 1920 px) en
  768 KiB; zonder bruikbare foto stopt de actie met een fout. Met responsgegevens geeft hij
  `{id, reason}` terug (`clicked`, `timeout`, `replaced`, `suppressed`, `invalid`,
  `no_answer` na de timeout plus 20 s); het event `teams_ha_link_popup_result` draagt
  hetzelfde. Zonder de capability een duidelijke fout. README: sectie "Camera popup" met
  een deurbelvoorbeeld, terugvallen op een melding bij `suppressed`, brokerbeveiliging en
  privacy.*

- **Screen sharing** (app #3). With an app that lists the entity `screen_sharing` (app PR
  #109), the PC gets the binary sensor *Screen sharing* (`mdi:monitor-share`): on while you
  share your screen in Teams, unknown when the app cannot tell. Only created for an app
  that has it; turned off in the app, an existing entity becomes unavailable. While you
  share, the app holds toasts back; one that is not shown answers `suppressed`, which
  `teams_ha_link.send_toast` returns as its response like any other reason (README:
  section "Screen sharing" with an example automation, answer table updated).
  *NL: **Scherm delen** (app #3). Met een app die de entiteit `screen_sharing` meldt
  (app-PR #109) krijgt de pc de binaire sensor *Scherm delen* (`mdi:monitor-share`): aan
  terwijl je in Teams je scherm deelt, onbekend als de app het niet weet. Alleen aangemaakt
  voor een app die hem heeft; in de app uitgezet wordt een bestaande entiteit
  onbeschikbaar. Tijdens het delen houdt de app meldingen tegen; een melding die niet
  getoond wordt antwoordt `suppressed`, wat `teams_ha_link.send_toast` als antwoord
  teruggeeft zoals elke andere reden (README: sectie "Screen sharing" met een
  voorbeeldautomatisering, antwoordtabel bijgewerkt).*

- **Idle minutes** (app #5). With an app that lists the entity `idle_minutes` (app PR
  #108), the PC gets the sensor *Idle minutes*: the whole minutes since the last keyboard,
  mouse, touch or pen input (`min`, duration, measurement; it keeps counting through sleep).
  Only plain whole numbers from 0 to 71581 (what the app can send from a 32-bit millisecond
  tick count) are accepted, anything else is unknown.
  Only created for an app that has it; when the user turns the sensor off in the app the
  key leaves `info` and an existing entity becomes unavailable (a cleared `info` does not
  count). Diagnostics show it as is: it is only a number,
  though its history shows when someone is active (README: privacy note). README: new section "Idle
  minutes" with an automation that turns the desk lamp off after ten quiet minutes outside
  a meeting.
  *NL: **Inactieve minuten** (app #5). Met een app die de entiteit `idle_minutes` meldt
  (app-PR #108) krijgt de pc de sensor *Inactieve minuten*: de hele minuten sinds de
  laatste invoer met toetsenbord, muis, aanraking of pen (`min`, duur, meting; telt door
  tijdens slaapstand). Alleen gewone hele getallen van 0 tot 71581 (wat de app uit een
  32-bits milliseconde-teller kan sturen) worden geaccepteerd, de rest is onbekend. Alleen aangemaakt voor een app die hem heeft; zet de gebruiker de sensor
  in de app uit, dan verdwijnt de sleutel uit `info` en wordt een bestaande entiteit
  onbeschikbaar (een gewiste `info` telt niet). De diagnose toont hem zoals hij is: het is
  alleen een getal, al laat de geschiedenis zien wanneer iemand actief is (README:
  privacynoot). README: nieuwe sectie "Idle minutes" met een automatisering die de
  bureaulamp uitzet na tien stille minuten buiten een vergadering.*

- **Audio output** (app #4). With an app that lists the entity `audio_output` (app PR
  #106), the PC gets the sensor *Audio output*: `headset`, `speakers`, `other` or
  `unknown`, the kind of the PC's default communications playback device (a monitor over
  HDMI or DisplayPort counts as `speakers`), with the device's name as the attribute
  `device_name` only when turned on in the app (off by default, then `null`). A name the
  app would never send (control, format or unusual white-space characters, lone
  surrogates) becomes `null`. Only created for an app that has it. Diagnostics remove
  `device_name`. README: new section
  "Audio output" with an automation that lowers the speakers only when the call plays
  through the PC speakers.
  *NL: **Audio-uitvoer** (app #4). Met een app die de entiteit `audio_output` meldt
  (app-PR #106) krijgt de pc de sensor *Audio-uitvoer*: `headset`, `speakers`, `other`
  (ander apparaat) of `unknown`, het soort van het standaard communicatie-afspeelapparaat
  van de pc (een beeldscherm via HDMI of DisplayPort telt als `speakers`), met de naam van
  het apparaat als attribuut `device_name` alleen als dat in de app aan staat (standaard
  uit, dan `null`). Een naam die de app nooit stuurt (stuur-, opmaak- of afwijkende
  witruimtetekens, losse surrogaten) wordt `null`. Alleen aangemaakt voor een app die hem
  heeft. De diagnose haalt
  `device_name` weg. README: nieuwe sectie "Audio output" met een automatisering die de
  speakers alleen zachter zet als het gesprek uit de pc-speakers komt.*

- **Install from Home Assistant** (app #94). With an app whose installed copy announces
  `update_install`, the update entity of the PC gets **Install**. It asks the app to look
  for the update now; the app never installs because of it: with "Install automatically"
  the update waits for a quiet moment on the PC, with "Ask before installing" the app shows
  its question on the PC, with "Do not check" the request is refused. Home Assistant sends
  no link, file or version. The attribute `install_result` shows the app's last answer;
  answers other than `waiting` and `asked`, an offline PC and no answer are clear errors
  of the action. Without the capability (an older app, or a copy that is not installed)
  the entity stays read-only. Needs app 0.3.0 or newer (app PR #103). README:
  new section "Install from Home Assistant" and a paragraph in "Broker security".
  *NL: **Installeren vanuit Home Assistant** (app #94). Met een app waarvan de
  geïnstalleerde kopie `update_install` meldt, krijgt de update-entiteit van de pc
  **Installeren**. Dat vraagt de app nu naar de update te kijken; installeren doet de app
  daardoor nooit vanzelf: bij "Automatisch installeren" wacht de update op een rustig
  moment op de pc, bij "Eerst vragen" toont de app zijn vraag op de pc, bij "Niet zoeken"
  wordt het verzoek geweigerd. Home Assistant stuurt geen link, bestand of versie mee. Het
  attribuut `install_result` toont het laatste antwoord van de app; andere antwoorden dan
  `waiting` en `asked`, een offline pc en geen antwoord zijn duidelijke fouten van de
  actie. Zonder de capability (een oudere app, of een kopie die niet geïnstalleerd is)
  blijft de entiteit alleen-lezen. Vraagt app 0.3.0 of nieuwer (app-PR #103). README:
  nieuwe sectie "Install from Home Assistant" en een alinea in "Broker security".*

### Changed

- **Repair "outdated app"** no longer says to replace the .exe by hand. The app updates
  itself since 0.2.2: when it offers `update_install`, the repair points to **Install**
  on the PC's update entity; otherwise it says to install the latest release once by
  hand, after which the app updates itself. A `busy` answer now comes at once while the
  app is checking, downloading or installing (app PR #103), and the error says so.
  *NL: **Reparatie "verouderde app"** zegt niet meer dat je de .exe zelf moet vervangen.
  De app werkt zichzelf bij sinds 0.2.2: meldt hij `update_install`, dan wijst de
  reparatie naar **Installeren** bij de update-entiteit van de pc; anders zegt hij één keer
  zelf de nieuwste release te installeren, waarna de app zichzelf bijwerkt. Een
  `busy`-antwoord komt nu meteen terwijl de app zoekt, downloadt of installeert (app-PR
  #103), en de foutmelding zegt dat.*
- **README: the toast fallback for the camera popup** survives an error of
  `show_popup` itself (no camera picture, PC offline): `continue_on_error: true`, and the
  template checks `popup is not defined` first, so the toast follows (app #107).
  *NL: **README: de terugval op een melding bij de camerapopup** overleeft een fout van
  `show_popup` zelf (geen camerafoto, pc offline): `continue_on_error: true`, en de
  template kijkt eerst of `popup` niet gezet is, zodat de melding toch volgt (app #107).*

## v0.3.0 - 2026-12-22

### New

- A toast with a camera picture and buttons (#12). The action
  `teams_ha_link.send_toast` shows a toast on one PC (picked as its device) with a title,
  a message, an optional camera snapshot and up to three buttons, and a timeout of 5-300 s.
  Home Assistant takes the snapshot itself and sends the picture, never a link, scaled to
  at most 768 px as a JPEG; without a picture from the camera the toast is sent without
  one. With `response_variable` the action returns `{id, button, reason}`: `clicked`,
  `dismissed`, `timeout`, `suppressed`, `invalid`, or `no_answer` when the app does not
  answer within the timeout plus 15 seconds (45 with a picture, because the app checks
  pictures one at a time before the toast shows). Every toast also fires the event
  `teams_ha_link_toast_result` once. Needs app 0.2.0 or newer; with an older app or an
  offline PC the action stops with a clear error. The README has a doorbell example.
  **The answer is only as trustworthy as the broker:** a client that can read
  `toast/rich` and write `toast/result` can answer in your place, so never let a toast
  answer open a lock without the broker ACL from the README (section Broker security,
  now with a paragraph on toast answers).
  *NL: Een melding met camerabeeld en knoppen. De actie `teams_ha_link.send_toast` toont
  op één pc (gekozen als apparaat) een melding met titel, bericht, een camerasnapshot naar
  keuze, tot drie knoppen en een wachttijd van 5-300 s. Home Assistant maakt de snapshot
  zelf en stuurt het beeld, nooit een link, verkleind tot hoogstens 768 px als JPEG; geeft
  de camera geen beeld, dan gaat de melding zonder. Met `response_variable` geeft de
  actie `{id, button, reason}` terug: `clicked`, `dismissed`, `timeout`, `suppressed`,
  `invalid`, of `no_answer` als de app niet binnen de wachttijd plus 15 seconden
  antwoordt (45 met beeld, omdat de app beelden één voor één controleert voordat de
  melding verschijnt). Elke melding vuurt ook één keer het event
  `teams_ha_link_toast_result`. Vraagt app 0.2.0 of nieuwer; bij een oudere app of een
  offline pc stopt de actie met een duidelijke fout. De README heeft een voorbeeld met de
  deurbel. **Het antwoord is zo betrouwbaar als de broker:** een client die `toast/rich`
  kan lezen en `toast/result` kan schrijven, kan in jouw plaats antwoorden. Laat een
  antwoord dus nooit een slot openen zonder de broker-ACL uit de README (sectie Broker
  security, nu met een alinea over antwoorden op meldingen).*

- `send_toast` hardened before its release (pre-release review): any camera error
  (also one that is not a Home Assistant error, such as a lost connection) sends the
  toast without the picture instead of failing the action; a camera entity that does
  not exist is a clear error; progressive JPEGs and other formats than JPEG are limited
  to 9 megapixels (was 16) and pictures are shrunk one at a time, which caps the memory
  use; at most 20 toasts per PC wait for an answer at once; an empty button id counts as
  no id.
  *NL: `send_toast` vóór de release verstevigd: elke camerafout (ook een die geen Home
  Assistant-fout is, zoals een verbroken verbinding) stuurt de melding zonder beeld in
  plaats van de actie te laten mislukken; een camera-entiteit die niet bestaat geeft een
  duidelijke fout; progressieve JPEG's en andere formaten dan JPEG mogen hoogstens
  9 megapixel zijn (was 16) en beelden worden één voor één verkleind, wat het geheugen
  begrenst; per pc wachten hoogstens 20 meldingen tegelijk op een antwoord; een leeg
  knop-ID telt als geen ID.*

- A migration that keeps waiting is now visible (#29). When the app has MQTT discovery
  off but MQTT keeps entities of the PC loaded for more than about a quarter of an hour
  (a retained discovery config that was not cleared, or a second app with the same
  device id), the repair "Moving the entities of *PC* waits for MQTT" lists them and
  the way out: turn MQTT discovery on and off again in the app's window, or clear the
  leftover retained configs on the broker. This also works without a click in the repair
  "Move the entities of *PC* to this integration" (discovery already off in the app).
  The repair goes away by itself once the migration goes on, and with the entry. Loaded
  MQTT entities are still never removed.
  *NL: Een migratie die blijft wachten is nu zichtbaar. Heeft de app MQTT-discovery uit,
  maar houdt MQTT langer dan ongeveer een kwartier entiteiten van de pc geladen, dan
  noemt de melding "Verhuizen van de entiteiten van *pc* wacht op MQTT" ze, met de
  uitweg: MQTT-discovery in de app aan- en weer uitzetten, of de achtergebleven
  bewaarde configs op de broker wissen. Ook zonder klik in de melding "Entiteiten van
  *pc* naar deze integratie verplaatsen". De melding verdwijnt vanzelf zodra de
  migratie verdergaat; geladen MQTT-entiteiten worden nog steeds nooit verwijderd.*

### Fixed

- Adding a PC by hand: a PC that cleared its info message while the "Pick a PC" dialog
  was open (for example after **Remove app data**) can no longer be added; the dialog
  says so. A PC that sent new info meanwhile is added with that info (#22).
  *NL: Een pc met de hand toevoegen: een pc die zijn info-bericht wist terwijl het
  venster "Kies een pc" openstaat, kan niet meer worden toegevoegd; het venster meldt
  dat. Stuurt de pc intussen nieuwe info, dan wordt die gebruikt.*

### Maintenance

- The config flow no longer calls `_set_confirm_only()`, a deprecated no-op since Home
  Assistant 2026.12 (#22). New tests: the cleared-info case of #19 end to end through
  Home Assistant's MQTT discovery, no device registry churn on repeated identical info,
  and the app's architecture after a reload.
  *NL: De config flow roept `_set_confirm_only()` niet meer aan (sinds 2026.12 zonder
  effect). Nieuwe tests voor #19 via de echte MQTT-discovery, geen onnodige
  apparaat-updates bij dezelfde info, en de architectuur na herladen.*

## v0.2.0 - 2026-12-21

### Heads-up

- Moving a PC's entities to this integration needs Teams HA Link app v0.2.0 or later on
  that PC. With an older app nothing changes: its entities stay under MQTT and no repair
  offers the move.
  *NL: Het verhuizen van de entiteiten van een pc naar deze integratie vraagt Teams HA Link
  app v0.2.0 of nieuwer op die pc. Met een oudere app verandert er niets: de entiteiten
  blijven onder MQTT en er verschijnt geen repair.*

### New

- One device per PC (#23): after a click in the repair "Move the entities of *PC* to
  this integration" and Allow on the PC, the PC's entities move from MQTT to this
  integration. Each entity
  keeps its entity_id and registry entry, so history, statistics, dashboards, automations
  on the entities and all your settings stay. The integration now creates the app's 23
  entities itself (binary sensors, sensors, the microphone switch and the toast), fed by
  the app's own MQTT topics, with English and Dutch names. The companion device becomes
  the PC's only device and takes over area, name and labels of the MQTT device.
  Automations with a device trigger, condition or action on the old MQTT device must be
  pointed at the new device; the repair lists them.
  Home Assistant asks the app to turn its MQTT discovery off only after that click, and
  acts on a yes only once the app's settings (`settings/state`) show it. Every answer of
  the app is handled (pending, busy, stale once more, declined, remote management off,
  not allowed); the repairs "Home Assistant may not change the settings" and "MQTT
  discovery is back on" explain what to do. An interrupted migration (a restart, a late
  answer of the app, an error) continues by itself, and a PC whose app already has
  discovery off keeps the registry ids of its earlier MQTT entities as well. Nothing is
  removed or moved while discovery is on, and removing the PC's entry during the
  migration stops it. Entity names you did not change follow the integration's
  translations. Removing a migrated PC asks the app to turn MQTT discovery back on; MQTT
  then creates new entities without the old registry ids and settings. Note: an
  unreadable value is `unknown` here, where the app's MQTT binary sensors kept their
  previous state.
  *NL: Eén apparaat per pc: na een klik in de melding en Toestaan op de pc verhuizen de
  entiteiten van MQTT naar deze integratie, met behoud van entity_id's, geschiedenis,
  statistiek en instellingen; de integratie maakt de 23 entiteiten van de app nu zelf
  aan. Home Assistant vraagt de app pas na die klik om MQTT-discovery uit te zetten en
  handelt elk antwoord van de app af. Automations met een apparaat-trigger op het oude
  MQTT-apparaat moet je omzetten; de melding noemt ze. Een onderbroken migratie gaat
  vanzelf verder; het verwijderen van de pc tijdens de migratie stopt hem. Namen die je
  niet zelf hebt aangepast volgen de vertaling van de integratie (bijvoorbeeld
  Nederlands). Het verwijderen van een gemigreerde pc vraagt de app om MQTT-discovery
  weer aan te zetten; MQTT maakt dan nieuwe entiteiten, zonder de oude id's en
  instellingen. Een onleesbare waarde is hier `unknown`, waar de MQTT-binary sensors van
  de app hun vorige stand hielden.*

- The day history of "Meeting minutes today" (the `history` attribute, up to 31 days) is
  not stored by the recorder: it would be copied at every state change. The attribute,
  the state and its long-term statistics stay as they are.
  *NL: De daggeschiedenis van "Meetingminuten vandaag" (attribuut `history`) wordt niet
  door de recorder opgeslagen; het attribuut, de waarde en de statistiek blijven.*

### Documentation

- README: a section on broker security. Without an ACL any MQTT client can pose as a PC
  on `teamshalink/#`; give each PC its own broker user that can only write to its own
  topics.
  *NL: README: een paragraaf over de beveiliging van de broker; geef elke pc een eigen
  gebruiker die alleen op zijn eigen topics mag schrijven.*

## v0.1.2 - 2026-12-20

### New

- The companion device of each PC now shows the app version as its software version and
  the architecture (such as x64 or arm64) as its hardware version, and both follow new
  info from the app. A cleared or incomplete info message keeps what is shown.
  *NL: Het companion-apparaat van elke pc toont nu de app-versie als softwareversie en de
  architectuur als hardwareversie.*

### Fixed

- A PC that clears its info message (**Remove app data**) before it was added no longer
  stays under *Discovered*: its pending discovery is cancelled, and it is offered again
  as soon as it sends its info again. This needs Home Assistant to be connected to the
  broker at that moment. PCs that already have a loaded entry keep the "PC removed"
  repair, and an `offline` PC is not affected. (#19)
  *NL: Een pc die zijn info wist vóórdat hij is toegevoegd, blijft niet meer onder
  Ontdekt staan; stuurt hij zijn info opnieuw, dan verschijnt hij weer.*

## v0.1.1 - 2026-12-18

### New

- Repair issue when a PC removes the app: the app clears its info message on **Remove app
  data** (or when it moves to another device id), and after 45 seconds without new info
  Home Assistant offers to remove the integration entry for that PC. Fixing it asks for
  confirmation and removes the entry; nothing is removed automatically. The issue goes
  away by itself when the PC sends its info again, and a dialog that is still open then
  stops without removing anything. An `offline` PC, or no info message at startup, never
  raises it.
  *NL: Reparatiemelding als een pc de app verwijdert (na 45 seconden zonder nieuwe info),
  met de vraag of de integratie-vermelding weg mag; verwijderen gebeurt pas na
  bevestiging, en niet als de pc intussen terug is.*

## v0.1.0 - 2026-12-16

First release. *NL: Eerste release.*

### New

- Automatic discovery of PCs running Teams HA Link through their retained MQTT `info`
  message, plus a manual "pick a PC" step; one config entry per PC. App versions that
  speak an unknown info protocol are refused with a clear message.
  *NL: Pc's met Teams HA Link worden automatisch gevonden via MQTT of met de hand gekozen;
  een onbekend protocol wordt netjes geweigerd.*
- Update entity per PC: installed app version against the latest stable GitHub release,
  checked at most every six hours without a token.
  *NL: Update-entiteit per pc die de geïnstalleerde app-versie vergelijkt met de nieuwste
  release op GitHub.*
- Repair issues when the app is a minor version or more behind, and when its info protocol
  is unknown or newer than supported.
  *NL: Reparatiemeldingen bij een verouderde app en bij een onbekend of nieuwer protocol.*
- Diagnostics download with the info message and entity states; the PC name and device
  name are removed.
  *NL: Diagnose-download zonder pc-naam en apparaatnaam.*
- Device triggers (meeting started/ended, camera on/off, muted/unmuted) and matching
  device conditions, on a companion device linked to the app's MQTT device.
  *NL: Apparaattriggers en -voorwaarden voor meeting, camera en dempen, op een gekoppeld
  companion-apparaat.*
- Person helper: `binary_sensor.<person>_in_meeting_on_any_device` over one or more PCs,
  unknown only when none of them gives an answer.
  *NL: Per persoon één sensor "in een meeting op een willekeurig apparaat"; onbekend
  alleen als geen enkele pc antwoord geeft.*
- Two automation blueprints (do-not-disturb lamp, lower media volume during meetings),
  kept in the repository under `blueprints/automation/teams_ha_link/` and imported with a
  my.home-assistant.io button in the README; the integration does not write into the
  config folder. Plus a dashboard card example in the README.
  *NL: Twee blueprints in de repository, te importeren met een knop in de README; de
  integratie schrijft niets in de configmap. Plus een voorbeeldkaart voor het dashboard.*
- Brand images (icon, logo and a dark-background logo) in the integration's `brand/`
  folder, rendered from the app's artwork.
  *NL: Eigen icoon en logo (ook voor een donkere achtergrond) in de map `brand/`.*
- English and Dutch translations.
  *NL: Vertalingen in het Engels en Nederlands.*

### Security and robustness

Hardening from two independent reviews before the first release. Every MQTT and GitHub value is treated as untrusted.
*NL: Verharding na twee onafhankelijke reviews vóór de eerste release; alles uit MQTT en GitHub wordt als onbetrouwbaar behandeld.*

- Only the validated fields of an `info` message are kept. A hostile message with huge
  numbers or deep nesting can no longer break the list of discovered devices for all
  integrations.
  *NL: Alleen gecontroleerde velden uit het info-bericht worden bewaard; een vijandig
  bericht kan de lijst met gevonden apparaten niet meer breken.*
- The app version and PC name from MQTT are checked before they are shown: a version
  must be a plain version number, and the name keeps only letters, digits, spaces and
  `-_.()`. Links, images and HTML can no longer be slipped into repairs or the
  discovery dialog.
  *NL: Versie en pc-naam uit MQTT worden gefilterd, zodat er geen links, plaatjes of HTML
  in meldingen en het ontdekkingsvenster terechtkomen.*
- Diagnostics also remove person names, person entity slugs and device ids in person
  entries, recognise a PC name in any format, and scrub dict keys too.
  *NL: De diagnose haalt nu ook persoonsnamen en apparaat-ID's weg, herkent elke pc-naam
  en filtert ook sleutels.*
- Memory and flows are bounded: at most 32 PCs are remembered (the oldest is dropped), a
  removed PC is forgotten, and more than 16 discovery flows at once are refused.
  *NL: Het geheugen houdt hooguit 32 pc's bij, een verwijderde pc wordt vergeten en meer
  dan 16 ontdekkingen tegelijk worden geweigerd.*
- The blueprints only undo their change on a real end of a meeting (on to off). A PC
  that goes offline and comes back "off" no longer turns off a lamp or raises a volume
  the blueprint never touched. The README and trigger docs now say that "Meeting ended"
  does not fire when the PC goes offline during a meeting.
  *NL: De blueprints draaien hun wijziging alleen terug bij een echt einde van een
  meeting; "Meeting afgelopen" vuurt niet als de pc tijdens een meeting offline gaat.*
- The info protocol only counts as a number between 1 and 999.
  *NL: Het info-protocol telt alleen als getal tussen 1 en 999.*
- Only an empty `info` message clears what is known about a PC; an unreadable one is
  ignored and the previous info stays.
  *NL: Alleen een leeg info-bericht wist wat er over een pc bekend is; een onleesbaar
  bericht wordt genegeerd.*
- GitHub release data is checked: only plain stable tags such as `v1.2.3` count, a
  release link must point to the app's own release pages, and odd JSON no longer causes
  a traceback.
  *NL: Releasegegevens van GitHub worden gecontroleerd: alleen gewone versietags tellen en
  links moeten naar de eigen releasepagina's wijzen.*
- Reloading or re-adding a PC keeps the latest-release result and no longer resets the
  six-hour limit on GitHub requests.
  *NL: Herladen of opnieuw toevoegen van een pc behoudt de releasegegevens en reset de
  grens van zes uur voor GitHub niet meer.*
- The companion device links to the app's MQTT device again when that device is removed
  and recreated while the integration is running, not only when it appears after setup.
  *NL: Het companion-apparaat koppelt zich ook opnieuw aan het MQTT-apparaat als dat
  tijdens het draaien wordt verwijderd en opnieuw aangemaakt.*
- Device triggers keep working when the app's entity is renamed while the automation is
  running; before, they only followed a rename made before the automation was loaded.
  *NL: Apparaattriggers blijven werken als je de entiteit hernoemt terwijl de automation
  draait; eerder volgden ze alleen een hernoeming van vóór het laden.*
- The person sensor is named after the person's display name, also when the person
  loads later or is renamed; the integration now sets up after `person`.
  *NL: De persoonsensor krijgt de weergavenaam van de persoon, ook als die later laadt of
  wordt hernoemd; de integratie start nu na `person`.*
- CI hardening: checkouts no longer keep the GitHub token, Dependabot waits seven days
  before proposing a new release, and Ruff is installed with pinned hashes.
  *NL: CI-hardening: checkouts bewaren het GitHub-token niet meer, Dependabot wacht zeven
  dagen op nieuwe releases en Ruff wordt met vaste hashes geïnstalleerd.*
- The release check reads up to 100 releases per request instead of 30, so a long run of
  pre-releases cannot hide the latest stable release.
  *NL: De releasecontrole leest tot 100 releases per verzoek in plaats van 30.*
- A real PC can still be added by hand when fake `info` topics have filled the limit of
  open discovery flows: it is remembered before the limit is checked.
  *NL: Een echte pc blijft handmatig toe te voegen, ook als nep-topics het maximum aan
  open ontdekkingen hebben gevuld.*
- Values from MQTT and GitHub (PC name, versions, protocol) are shown as code in repairs
  and the discovery dialog, and a version suffix must be dot-separated letters and
  digits, such as `-beta.1`.
  *NL: Waarden uit MQTT en GitHub staan als code in meldingen en het ontdekkingsvenster;
  een versie-achtervoegsel bestaat alleen uit letters en cijfers met punten ertussen.*
- Versions and release tags only accept ASCII digits; other Unicode digits no longer
  count as a version number.
  *NL: Versies en releasetags accepteren alleen ASCII-cijfers.*
- The release link is built from the validated tag
  (`https://github.com/mhoogenbosch/teams-ha-link/releases/tag/<tag>`); the link GitHub's
  API sends is no longer used at all.
  *NL: De releaselink wordt opgebouwd uit de gecontroleerde tag; de link uit de GitHub-API
  wordt niet meer gebruikt.*
- Diagnostics scrub in one pass with a single pattern, longest name first, so a
  placeholder is never scrubbed again; names shorter than three characters are no longer
  replaced inside other text, and keys that become equal after scrubbing are both kept
  (`_2`, `_3`, ...).
  *NL: De diagnose filtert in één keer, laat namen korter dan drie tekens in gewone tekst
  staan en houdt sleutels die na het filteren gelijk worden allebei.*
- The architecture field of the info message only counts as letters, digits and `_`, at
  most 32 characters, such as `x64` or `arm64`.
  *NL: Het architectuurveld telt alleen als letters, cijfers en `_`, hooguit 32 tekens.*
- Device triggers only wake up for entity renames, not for every entity registry change
  in Home Assistant.
  *NL: Apparaattriggers reageren alleen nog op hernoemingen van entiteiten, niet op elke
  wijziging in het entiteitenregister.*
