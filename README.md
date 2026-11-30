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

## Notes

- Built for Home Assistant with Zigbee2MQTT.
- PIN, RFID, schedule and expiry behavior should be tested on a non-critical lock before production use.
- Never assume an MQTT publish alone proves that a credential was changed on the physical lock.

## Version

Current packaged version: **1.0.0b4**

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
The panel waits for the selected door's matching acknowledgement. If it times
out, use the physical verification flow. Both models support guided enrollment
of a tag at the door. Fingerprint enrollment requires Code Pro.

## Unlock history and notifications

Open **Nimly Access → Händelselogg** to expand the last 200 observed unlocks across your doors. Select the heading again to collapse it.
Each row shows the reception time in Home Assistant's time zone, the profile name at
that time, the door, the method and the reported user slot. Use the person filter to see one
user's unlocks. History survives restarts and upgrades.
Unmatched slots and remote unlocks appear under **Okänd användare**. A PIN slot
requires a confirmed owner. An RFID or fingerprint slot requires a matching
credential for that method, including previously linked RFID credentials.

Open a profile and select **Ändra notis**. Choose a Home Assistant notification
or a mobile device registered with the Companion App. On the first opt-in, the
panel uses Home Assistant's automation editor API to install **Nimly Access –
notis vid upplåsning**. The shared automation uses the recipient configured for the
profile at unlock time. Select **Avstängd** to stop notifications for that profile.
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
