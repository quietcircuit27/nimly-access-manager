# Nimly Access Manager

Custom Home Assistant integration for managing Nimly lock access through Zigbee2MQTT.

> Beta software. The current guarded multi-lock pilot only sends lock-management commands to the configured test lock path. External locks such as Groventre are represented as externally managed metadata unless explicitly supported by the integration.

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

Current packaged version: **0.11.0b1**
