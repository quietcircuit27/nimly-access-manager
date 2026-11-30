"""Live unlock history at the MQTT, storage and Home Assistant event boundaries."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1] / "custom_components/nimly_access_manager"


def load_integration():
    spec = importlib.util.spec_from_file_location("history_test", ROOT / "__init__.py")
    integration = importlib.util.module_from_spec(spec)
    mqtt = SimpleNamespace(async_wait_for_mqtt_client=AsyncMock(return_value=True), async_subscribe=AsyncMock())
    mock_modules = {
        "history_test": integration,
        "history_test.websocket_api": SimpleNamespace(register=Mock()),
        "homeassistant": SimpleNamespace(),
        "homeassistant.helpers": SimpleNamespace(),
        "homeassistant.helpers.event": SimpleNamespace(async_track_time_interval=Mock()),
        "homeassistant.helpers.storage": SimpleNamespace(Store=Mock()),
        "homeassistant.helpers.dispatcher": SimpleNamespace(async_dispatcher_send=Mock()),
        "homeassistant.components": SimpleNamespace(mqtt=mqtt, panel_custom=Mock(), persistent_notification=Mock()),
        "homeassistant.components.http": SimpleNamespace(StaticPathConfig=Mock()),
        "homeassistant.core": SimpleNamespace(callback=lambda f: f, HomeAssistant=object),
        "homeassistant.config_entries": SimpleNamespace(ConfigEntry=object),
    }
    with patch.dict(sys.modules, mock_modules):
        spec.loader.exec_module(integration)
    return integration


class UnlockTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = load_integration()
        self.store = Mock(async_load=AsyncMock(return_value=[]), async_save=AsyncMock())
        self.app.Store.return_value = self.store
        self.entry = SimpleNamespace(data={}, entry_id="home", async_on_unload=Mock(), options={
            "profiles": [
                {"id": "a", "name": "Anna", "slot": 11, "unlock_notify_target": "notify.mobile_app_test"},
                {"id": "b", "name": "Bo", "slot": 12},
            ],
            "managed_slots": {"11": "a"},
            "fingerprint_credentials": [{"id": "f", "profile_id": "b", "slot": 11, "state": "verified"}],
        })
        self.hass = SimpleNamespace(data={}, bus=Mock(), config_entries=SimpleNamespace(
            async_forward_entry_setups=AsyncMock(), async_unload_platforms=AsyncMock(return_value=True),
            async_update_entry=lambda entry, options: setattr(entry, "options", options),
        ))
        await self.setup_entry()

    async def setup_entry(self):
        self.assertTrue(await self.app.async_setup_entry(self.hass, self.entry))
        self.runtime = self.hass.data[self.app.DOMAIN][self.entry.entry_id]
        self.receive = dict((args[1], args[2]) for args, _ in self.app.mqtt.async_subscribe.call_args_list)[
            "zigbee2mqtt/Huvudentré"]

    def send(self, retained=False, **payload):
        self.receive(SimpleNamespace(retain=retained, payload=json.dumps(payload)))

    def test_duplicate_retained_telemetry_and_snapshot(self):
        unlock = dict(action="unlock", action_source_name="keypad", action_user=11, last_used_pin_code="SECRET")
        self.send(retained=True, **unlock)
        self.send(last_unlock_source="rfid", last_unlock_user="11", lock_state="unlocked")
        self.assertEqual(self.runtime["unlock_history"], [])
        self.send(**unlock)
        self.send(**unlock)
        self.hass.bus.async_fire.assert_called_once()
        _, event = self.hass.bus.async_fire.call_args.args
        self.assertEqual((event["profile_id"], event["notify_target"]), ("a", "notify.mobile_app_test"))
        first, = self.runtime["unlock_history"]
        self.assertEqual(set(first), {"at", "lock_id", "method", "user_slot", "profile_id", "profile_name"})
        self.assertEqual(first["profile_name"], "Anna")
        self.assertTrue(first["at"].endswith("+00:00"))
        self.entry.options["profiles"][0].update(name="Nytt namn", unlock_notify_target="")
        self.send(action="lock", action_source_name="keypad", action_user=11)
        self.assertEqual(len(self.runtime["unlock_history"]), 1)
        self.send(**unlock)
        self.assertNotIn("notify_target", self.hass.bus.async_fire.call_args.args[1])
        self.assertEqual([r["profile_name"] for r in self.runtime["unlock_history"]], ["Nytt namn", "Anna"])

    def test_unknown_slots_and_matching_methods(self):
        for method, slot, expected in (("keypad", 12, None), ("zigbee", 11, None), ("rfid", 11, None),
                                       ("fingerprintsensor", 11, "Bo"), ("keypad", 11, "Anna")):
            self.send(action="unlock", action_source_name=method, action_user=slot,
                      last_unlock_source="keypad", last_unlock_user="11")
            row = self.runtime["unlock_history"][0]
            self.assertEqual(row["profile_name"], expected)
            self.assertEqual("notify_target" in self.hass.bus.async_fire.call_args.args[1], expected == "Anna")

    async def test_capacity_reload_and_profile_deletion(self):
        for slot in range(1, 206):
            self.send(action="unlock", action_source_name="keypad", action_user=slot)
        snapshot = self.store.async_delay_save.call_args.args[0]()
        self.assertEqual([r["user_slot"] for r in snapshot], list(range(205, 5, -1)))
        self.assertTrue(await self.app.async_unload_entry(self.hass, self.entry))
        self.store.async_save.assert_awaited_once_with(snapshot)
        self.entry.options["profiles"] = []
        self.store.async_load.return_value = json.loads(json.dumps(snapshot))
        await self.setup_entry()
        self.assertEqual(self.runtime["unlock_history"], snapshot)
        self.send(action="unlock", action_source_name="keypad", action_user=11)
        self.assertIsNone(self.runtime["unlock_history"][0]["profile_name"])
        self.assertNotIn("notify_target", self.hass.bus.async_fire.call_args.args[1])
