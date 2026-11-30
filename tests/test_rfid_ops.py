"""RFID publication guards, with an in-memory HA/MQTT boundary and no network."""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


def load_rfid_ops():
    """Load the operation module without importing the full HA integration."""
    root = Path(__file__).resolve().parents[1] / "custom_components/nimly_access_manager"
    package = ModuleType("rfid_test_integration")
    package.__path__ = [str(root)]
    components = ModuleType("homeassistant.components")
    components.mqtt = SimpleNamespace(async_publish=AsyncMock())
    spec = importlib.util.spec_from_file_location(
        "rfid_test_integration.rfid_ops", root / "rfid_ops.py"
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {
        "rfid_test_integration": package,
        "homeassistant": ModuleType("homeassistant"),
        "homeassistant.components": components,
    }):
        spec.loader.exec_module(module)
    return module


rfid = load_rfid_ops()


class RfidPublicationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entry = SimpleNamespace(
            data={"base_topic": "/test-zigbee/", "ieee_address": "0x00000000000000aa"},
            options={"rfid_credentials": [{
                "id": "tag-1", "profile_id": "person-1", "slot": 12,
                "state": "linked_unverified",
            }]},
        )

        def update_entry(entry, *, options):
            entry.options = options

        self.hass = SimpleNamespace(config_entries=SimpleNamespace(async_update_entry=update_entry))
        self.runtime = {"lock": {"metadata": {
            "model_id": "NimlyCodePRO", "supported": True, "door_endpoint": 9,
            "ieee_address": self.entry.data["ieee_address"],
        }}}

    async def test_uses_validated_lock_and_requires_physical_verification(self):
        import json

        async def published(hass, topic, payload, *, qos, retain):
            self.assertEqual(topic, "test-zigbee/0x00000000000000aa/9/set")
            self.assertEqual(json.loads(payload), {"command": {
                "cluster": "closuresDoorLock", "command": "clearRfidCode",
                "payload": {"userid": 12},
            }})
            self.assertEqual(qos, 0)
            self.assertIs(retain, False)
            self.assertEqual(self.entry.options["rfid_operation"]["state"], "dispatching")

        with patch.object(
            rfid.mqtt, "async_publish", AsyncMock(side_effect=published)
        ) as publish:
            self.assertIsNone(await rfid.revoke(self.hass, self.entry, self.runtime, "tag-1"))
            self.assertEqual(self.entry.options["rfid_operation"]["state"], "verify_required")
            self.assertEqual(self.entry.options["rfid_credentials"][0]["state"], "linked_unverified")
            self.assertEqual(await rfid.revoke(self.hass, self.entry, self.runtime, "tag-1"), "rfid_unresolved")
            publish.assert_awaited_once()

    async def test_other_supported_lock_does_not_authorize_target(self):
        self.runtime["lock"]["metadata"]["ieee_address"] = "0x00000000000000bb"
        with patch.object(rfid.mqtt, "async_publish", AsyncMock()) as publish:
            self.assertEqual(await rfid.revoke(self.hass, self.entry, self.runtime, "tag-1"), "unsupported_lock")
            publish.assert_not_awaited()
            self.assertNotIn("rfid_operation", self.entry.options)

    async def test_publish_failure_preserves_unresolved_operation(self):
        with patch.object(rfid.mqtt, "async_publish", AsyncMock(side_effect=RuntimeError)) as publish:
            self.assertEqual(await rfid.revoke(self.hass, self.entry, self.runtime, "tag-1"), "publish_uncertain")
            self.assertEqual(self.entry.options["rfid_operation"]["state"], "uncertain")
            self.assertEqual(await rfid.revoke(self.hass, self.entry, self.runtime, "tag-1"), "rfid_unresolved")
            publish.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
