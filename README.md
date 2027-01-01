# Nimly Access Manager

Custom Home Assistant integration for managing Nimly lock access through Zigbee2MQTT.

> Beta software for Nimly locks paired to Zigbee2MQTT.

## Installation with HACS

1. Open HACS in Home Assistant.
2. Open the three-dot menu and choose **Custom repositories**.
3. Add this GitHub repository URL.
4. Choose **Integration** as the category.
5. Install **Nimly Access Manager**.
6. Restart Home Assistant.
7. Add/configure the integration from **Settings -> Devices & services** if needed.

## Updating

Once installed through HACS, future versions can be installed from the HACS update flow. Restart Home Assistant after updating when prompted.

Releases include `nimly_access_manager.zip` with the integration files at the
archive root. Versions containing `b` are GitHub pre-releases. If you want
these builds, enable beta versions in HACS. Do not use two update mechanisms
for the same installation. Back up Home Assistant before upgrading.

See [Testing and publishing](SETUP_ONCE.md) for the maintainer workflow.

## Notes

- Built for Home Assistant with Zigbee2MQTT.
- PIN, RFID, schedule and expiry behavior should be tested on a non-critical lock before production use.
- Never assume an MQTT publish alone proves that a credential was changed on the physical lock.

## Version

Current packaged version: **1.0.0b15**

## Adding locks

Open **Nimly Access → Lägg till lås** and select a lock that is paired with
Zigbee2MQTT. **+ Lägg till** creates a person in the app and reserves a
unique numeric user ID, even before a lock is added. Open the person, choose
**Lägg till kod**, select the door and enter its PIN. Repeat for another door
under the same person. Tags and fingerprints also start from the person.

New PINs use the person's reserved ID on each door. Upgrades keep existing
physical slot numbers, credentials, notifications and history. If different
people previously shared a number on different doors, the app assigns distinct
central IDs and keeps their original door mappings. Removing the last door's
access leaves the person and their reserved ID in the app. To release the ID,
choose **Redigera användare → Ta bort användare** after removing all door access.

Nimly Code and Code Pro support PIN setup when Zigbee2MQTT exposes PIN management.
A live PIN-added, PIN-changed or PIN-deleted event matching the door, operation
and slot confirms the change automatically. After a timeout, the panel still
accepts a matching late event during the two-minute waiting period measured
from the request. If the result remains unknown, test the code at the door
and record the outcome in the panel. Both models support guided enrollment
of a tag at the door. Fingerprint enrollment requires Code Pro.

### Keeping the last PIN out of Home Assistant

Nimly Access Manager stores the person's slot and the lock's acknowledgement.
It sends the PIN digits to the lock in an MQTT programming command with `retain` disabled.
Zigbee2MQTT can separately report the digits used at the keypad in
`last_used_pin_code`. [Nimly device reference](https://www.zigbee2mqtt.io/devices/Nimly.html#last-used-pin-code-text)

For each door, open the lock's settings in Zigbee2MQTT, add `^last_used_pin_code$`
to **Filtered publish attributes** (`filtered_attributes`) and save. To keep the
same field out of Zigbee2MQTT's state cache, also add the pattern to `filtered_cache`.
The publish filter applies to future state messages. Previous values can still
appear in Home Assistant history. [Zigbee2MQTT device settings](https://www.zigbee2mqtt.io/guide/configuration/devices-groups.html)

## Door contacts

Under **Dörrar**, select a door icon to open the lock's MQTT device page in
Home Assistant. If the device link is missing or opens the wrong lock, use the
gear on that door and select its registered MQTT lock under **MQTT-lås för dörrlänken**.
Choose **Automatiskt** to restore automatic matching. The same gear opens the
magnetic contact and reminder settings. A green icon means the contact reports closed and Nimly reports
locked. An open door, an unlocked lock or a lock fault turns the icon red.
The icon is grey when a reading is missing and the other reading shows no
warning. Each door also shows its position and lock state in text.

Reminders are off by default. Choose a notification recipient and how many
minutes the door may stay open (default 5). Home Assistant sends one reminder
per continuous opening, even with the panel closed. Closing the door or losing
the contact reading cancels the timer. If the contact already reports open
when monitoring starts or its settings change, a fresh countdown starts.

## RFID tags and fingerprints

Open the person and choose **Lägg till bricka** or **Lägg till fingeravtryck**.
Each new tag or fingerprint gets its own slot. The app checks PIN assignments,
other credentials, pending registrations and occupied slots reported by your
doors. It first looks in 051–199 for fingerprints and 200–999 for tags to leave
room for PINs. If that range fills up, it checks the remaining user slots
supported by the lock.

Name each physical tag once. Choose **Lägg till dörr** on that tag to use it on
another door. The app reuses the tag's slot there when it is available. The
guide and the door list show the actual slot for each door. At the keypad,
register the credential on the slot shown in the guide, select **Jag är klar –
prova upplåsning**, and unlock that door with the credential within two minutes.

If you recognise a proposed slot as occupied, choose **Platsen används redan**
before programming. The app records the conflict and looks for another slot.
For an older pending registration that overlaps a PIN or another credential,
open **Visa guide** and choose **Välj ny plats**. If you already enrolled that
fingerprint or tag at the lock, remove that credential there and verify that
the lock rejects it before changing its slot. Existing working registrations
keep their saved door and slot. A tag stays in the person's list after its last
door registration is removed.

## Unlock history and notifications

Open **Nimly Access → Händelselogg** to expand the last 200 observed unlocks across your doors. Select the heading again to collapse it.
Each row shows the reception time in Home Assistant's time zone, the profile name at
that time, the door, the method and the reported user slot. Use the person filter to see one
user's unlocks. History survives restarts and upgrades.

On **Nimly Code** only, the log shows unlocks reported as `unattributed` as
**Vred inifrån**, without assigning a person. Choose **Visa → Vred inifrån** to
see these separately from unknown users. This also applies to saved history.
For a notification, open the gear on that door and choose a recipient under
**Notis vid upplåsning med vredet inifrån**. This is off by default and requires
neither a door sensor nor a user profile. Code Pro and unidentified PINs are
not treated as thumbturn unlocks.

For a PIN unlock, the log looks up the door's assigned PIN slot first. If the
lock has yet to confirm programming, the name is labelled **Tilldelad PIN-plats ·
ej kvitterad**. On a door without a PIN assignment, a matching central user ID
is labelled separately. The log saves these names at the time of the unlock.
Older unidentified PIN rows may show today's mapping underneath the original
result. Only a confirmed PIN owner triggers a personal notification. RFID and
fingerprint unlocks use their own credential slots on the reporting door.

Open a person's profile and select **Ändra notis** beside **Notis vid upplåsning**.
Choose a Home Assistant notification, a Companion App phone, or **Familjens telefoner**
if Home Assistant provides the `notify.familjens_telefoner` service or notify entity.
The recipient receives identified unlocks from every door the person has access to,
including doors added later. Select **Avstängd** to turn off that person's unlock notifications.
You can also select **Familjens telefoner** for open-door reminders under the gear on each door.

On upgrade, a person with one existing recipient keeps it across all their doors.
If a person had different recipients on different doors, the profile shows
**Olika mottagare per dörr**. Those doors keep using their previous recipients
until you save a common choice for the person.

Saving a recipient installs or updates **Nimly Access – notis vid upplåsning**.
After upgrading, open **Nimly Access** once. The panel updates the original
door-specific automations in place, keeping their aliases and saved recipients.
The rule listens for unlocks across doors and uses the door name and recipient from
the identified unlock event.
If the automation is disabled in Home Assistant, enable it under **Inställningar →
Automationer och scener**. Notification delivery requires Home Assistant to
receive the unlock while the automation and chosen destination are available.

## Offline RFID capture analysis

`scripts/analyze_zshark.py` reads classic PCAP files containing ZSHARK's ZEP v2
traffic on UDP port 17754. It needs only Python's standard library and never
connects to a gateway or lock. For example:

```sh
python3 scripts/analyze_zshark.py idle.pcap scan.pcap --output comparison.json
```

Defaults are channel 26, gateway short address `0x0000`, lock short address
`0x4dc7`, and a one-second gap between temporal groups. Override them with
`--channel`, `--gateway`, `--lock`, and `--burst-gap`. The JSON output includes
timestamps, MAC/NWK headers, security counters, protected bytes, duplicate
observations, and per-capture counts of visible packet shapes. Existing output
files are never overwritten. Unsupported or malformed packets are reported.

Protected payload lengths include the authentication tag. Neither matching
lengths nor a shape unique to a scan capture identifies a Zigbee command. This
tool does not decrypt packets or implement RFID enrollment. Keep captures and
generated reports local; they can contain device identifiers and access events.
