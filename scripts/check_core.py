"""Start the release ZIP, not the checkout, in an isolated Core container."""

import asyncio
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from aiohttp import ClientSession, ClientTimeout
from homeassistant import bootstrap, core, loader

DOMAIN = "nimly_access_manager"
CONFIG = Path("/config")
COMPONENT = CONFIG / "custom_components" / DOMAIN


async def main():
    with ZipFile("/tmp/nimly.zip") as package:
        package.extractall(COMPONENT)
    sys.path.insert(0, str(CONFIG))
    version = json.loads((COMPONENT / "manifest.json").read_bytes())["version"]
    hass = core.HomeAssistant(str(CONFIG))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    try:
        loaded = await bootstrap.async_from_config_dict({
            "homeassistant": {"time_zone": "Europe/Stockholm"},
            "http": {"server_host": ["127.0.0.1"]},
            "frontend": {},
            DOMAIN: {},
        }, hass)
        if not loaded or DOMAIN not in hass.config.components:
            raise RuntimeError(f"Core could not load {DOMAIN} {version}")
        await hass.async_start()
        async with ClientSession(timeout=ClientTimeout(total=10)) as client:
            url = f"http://127.0.0.1:8123/api/{DOMAIN}/panel.js?v={version}"
            async with client.get(url) as response:
                response.raise_for_status()
                if await response.read() != (COMPONENT / "frontend/panel.js").read_bytes():
                    raise RuntimeError("Core did not serve the packaged panel")
        print(f"Loaded {DOMAIN} {version} and verified the panel in Core")
    finally:
        await hass.async_stop(force=True)


if __name__ == "__main__":
    asyncio.run(main())
