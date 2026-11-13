# One-time GitHub/HACS setup

Before publishing this repository, replace every occurrence of:

`quietcircuit27`

with your GitHub username in:

`custom_components/nimly_access_manager/manifest.json`

Then create a **public GitHub repository** (suggested name: `nimly-access-manager`) and upload the contents of this folder to the repository root.

Recommended repository settings:

- Description: `Home Assistant access manager for Nimly locks via Zigbee2MQTT`
- Topics: `home-assistant`, `hacs`, `zigbee2mqtt`, `nimly`
- Issues: enabled

After GitHub Actions passes, add the repository URL to HACS as a **Custom repository** of type **Integration**.
