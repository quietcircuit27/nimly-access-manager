"""Live unlock history at the MQTT, storage and Home Assistant event boundaries."""
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from importlib import import_module
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1] / "custom_components/nimly_access_manager"


def load_integration():
    spec = importlib.util.spec_from_file_location("history_test", ROOT / "__init__.py")
    integration = importlib.util.module_from_spec(spec)
    mqtt = SimpleNamespace(async_wait_for_mqtt_client=AsyncMock(return_value=True), async_subscribe=AsyncMock(side_effect=lambda *args: Mock()), async_publish=AsyncMock())
    passthrough = lambda func: func
    class ConfigFlow:
        def __init_subclass__(cls, **kwargs):
            super().__init_subclass__()
    config_entries = SimpleNamespace(ConfigEntry=object, ConfigFlow=ConfigFlow, OptionsFlow=object)
    ws = SimpleNamespace(require_admin=passthrough, async_response=passthrough,
                         websocket_command=lambda schema: passthrough)
    mock_modules = {
        "history_test": integration,
        "voluptuous": Mock(),
        "homeassistant": SimpleNamespace(config_entries=config_entries),
        "homeassistant.helpers": SimpleNamespace(selector=Mock(), device_registry=Mock(), entity_registry=Mock()),
        "homeassistant.helpers.event": SimpleNamespace(async_track_time_interval=Mock(),
            async_track_state_change_event=Mock(side_effect=lambda *args: Mock()),
            async_call_later=Mock(side_effect=lambda *args: Mock())),
        "homeassistant.helpers.storage": SimpleNamespace(Store=Mock()),
        "homeassistant.helpers.dispatcher": SimpleNamespace(async_dispatcher_send=Mock()),
        "homeassistant.components": SimpleNamespace(mqtt=mqtt, websocket_api=ws, panel_custom=Mock(), persistent_notification=Mock()),
        "homeassistant.components.http": SimpleNamespace(StaticPathConfig=Mock()),
        "homeassistant.core": SimpleNamespace(callback=lambda f: f, HomeAssistant=object),
        "homeassistant.config_entries": config_entries,
    }
    with patch.dict(sys.modules, mock_modules):
        spec.loader.exec_module(integration)
        integration.config_flow = import_module("history_test.config_flow")
    return integration


class UnlockTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = load_integration()
        self.app.devices.dr.async_get.return_value = SimpleNamespace(async_get_device=Mock(return_value=None))
        self.app.devices.er.async_get.return_value.async_get_entity_id.return_value = None
        self.store = Mock(async_load=AsyncMock(return_value=[]), async_save=AsyncMock())
        self.app.Store.return_value = self.store
        self.entry = SimpleNamespace(data={}, domain=self.app.DOMAIN, entry_id="home", async_on_unload=Mock(), options={
            "profiles": [
                {"id": "a", "name": "Anna", "slot": 11, "unlock_notify_target": "notify.mobile_app_test"},
                {"id": "b", "name": "Bo", "slot": 12},
            ],
            "managed_slots": {"11": "a"},
            "fingerprint_credentials": [{"id": "f", "profile_id": "b", "slot": 11, "state": "verified"}],
        })
        self.entries = [self.entry]
        self.hass = SimpleNamespace(data={}, bus=Mock(), async_create_task=asyncio.create_task, config_entries=SimpleNamespace(
            async_entries=lambda domain: self.entries,
            async_get_entry=lambda entry_id: next((e for e in self.entries if e.entry_id == entry_id), None),
            async_forward_entry_setups=AsyncMock(), async_unload_platforms=AsyncMock(return_value=True),
            async_update_entry=lambda entry, **fields: vars(entry).update(fields),
        ))
        self.person_store = Mock(async_load=AsyncMock(), async_save=AsyncMock())
        self.person_store.async_load.return_value = None
        def persist(rows):
            self.person_store.async_load.return_value = json.loads(json.dumps(rows))
        self.person_store.async_save.side_effect = persist
        await self.app.setup_people(self.hass, self.person_store)
        await self.setup_entry()

    async def setup_entry(self):
        self.assertTrue(await self.app.async_setup_entry(self.hass, self.entry))
        self.runtime = self.hass.data[self.app.DOMAIN][self.entry.entry_id]
        self.bridge = self.subscription("bridge/devices")
        self.front = {"ieee_address": "0x00000000000000aa", "friendly_name": "Huvudentré",
                      "supported": True, "model_id": "NimlyCodePRO",
                      "definition": {"exposes": [{"type": "lock"}, {"property": "pin_code", "access": 7}]},
                      "endpoints": {"11": {"clusters": {"input": ["closuresDoorLock"]}}}}
        await self.advertise(self.front)
        self.receive = self.subscription("Huvudentré")

    def subscription(self, suffix):
        return next(args[2] for args, _ in reversed(self.app.mqtt.async_subscribe.call_args_list)
                    if args[1] == "zigbee2mqtt/" + suffix)

    async def advertise(self, *devices):
        self.bridge(SimpleNamespace(payload=json.dumps(devices), retain=True))
        await asyncio.sleep(0)


    def send(self, retained=False, **payload):
        self.receive(SimpleNamespace(retain=retained, payload=json.dumps(payload)))

    def configure_contact(self, sensor, target, minutes=5, entry_id="home", **fields):
        conn = Mock()
        self.app.websocket_api.ws_door_contact(self.hass, conn, {
            "id": 8, "entry_id": entry_id, "entity_id": sensor,
            "target": target, "delay_minutes": minutes, **fields,
        })
        return conn

    async def set_recipient(self, profile_id, target, **fields):
        conn = Mock()
        await self.app.websocket_api.ws_unlock_notifications(self.hass, conn, {
            "id": 8, "profile_id": profile_id, "target": target, **fields,
        })
        return conn

    async def test_overview_resolves_each_mqtt_device_by_ieee(self):
        garage = SimpleNamespace(entry_id="garage", domain=self.app.DOMAIN, options={}, data={
            "ieee_address": "0x00000000000000BB", "friendly_name": "Garage", "base_topic": "second_bridge"})
        self.entries.append(garage)
        brokers = [SimpleNamespace(entry_id="broker1"), SimpleNamespace(entry_id="broker2")]
        self.hass.config_entries.async_entries = lambda domain: brokers if domain == "mqtt" else self.entries
        devices = {
            (("mqtt", "zigbee2mqtt_0x00000000000000aa"), "broker1"): SimpleNamespace(id="mqtt-front"),
            (("mqtt", "zigbee2mqtt_0x00000000000000bb"), "broker2"): SimpleNamespace(id="mqtt-back"),
        }
        registry = SimpleNamespace(async_get_device_by_identifier=lambda key, broker: devices.get((key, broker)))
        self.app.devices.dr.async_get.return_value = registry
        conn = Mock()
        def overview_links():
            self.app.websocket_api.ws_status(self.hass, conn, {"id": 1, "overview": True})
            return {d["entry_id"]: d["mqtt_device_id"] for d in conn.send_result.call_args.args[1]["doors"]}

        self.assertEqual(overview_links(), {"home": "mqtt-front", "garage": "mqtt-back"})
        garage.data["friendly_name"] = self.front["friendly_name"]
        self.assertEqual(overview_links(), {"home": "mqtt-front", "garage": "mqtt-back"})
        devices[(("mqtt", "zigbee2mqtt_0x00000000000000aa"), "broker2")] = SimpleNamespace(id="other")
        del devices[(("mqtt", "zigbee2mqtt_0x00000000000000bb"), "broker2")]
        self.assertEqual(overview_links(), {"home": None, "garage": None})

    async def test_legacy_registry_links_the_pilot_door_using_its_discovered_address(self):
        registry = self.app.devices.dr.async_get.return_value
        registry.async_get_device.return_value = SimpleNamespace(id="mqtt-lock")
        self.assertEqual(self.app.devices.lock_id(self.entry), "huvudentre")
        self.assertEqual(self.app.devices.mqtt_device_id(self.hass, self.entry), "mqtt-lock")
        registry.async_get_device.assert_called_once_with(identifiers={("mqtt", "zigbee2mqtt_0x00000000000000aa")})
        del self.entry.data["ieee_address"]
        self.assertIsNone(self.app.devices.mqtt_device_id(self.hass, self.entry))
        registry.async_get_device.assert_called_once()

    async def test_device_link_follows_registered_lock_on_its_bridge_after_rename(self):
        garage = SimpleNamespace(options={}, data={"ieee_address": "0x00000000000000BB", "base_topic": "second_bridge"})
        registered = {
            ("lock", "mqtt", "0x00000000000000aa_lock_zigbee2mqtt"): "lock.renamed_front",
            ("lock", "mqtt", "0x00000000000000bb_lock_second_bridge"): "lock.back",
            ("lock", "mqtt", "0x00000000000000bb_lock_zigbee2mqtt"): "lock.old_back",
        }
        registry = self.app.devices.er.async_get.return_value
        registry.async_get_entity_id.side_effect = lambda *key: registered.get(key)
        registry.async_get.side_effect = {entity_id: SimpleNamespace(device_id="device-" + entity_id)
                                          for entity_id in registered.values()}.get
        for door, entity in [(self.entry, "lock.renamed_front"), (garage, "lock.back")]:
            self.assertEqual(self.app.devices.mqtt_device_id(self.hass, door), "device-" + entity)
        self.app.devices.dr.async_get.return_value.async_get_device.assert_not_called()

    async def test_device_link_override_accepts_only_registered_mqtt_locks_and_can_be_cleared(self):
        del self.entry.data["ieee_address"]
        rows = [SimpleNamespace(device_id=device, platform=platform, entity_id=entity_id)
                for device, platform, entity_id in [("front", "mqtt", "lock.renamed"),
                                                    ("contact", "mqtt", "binary_sensor.front"),
                                                    ("other", "zha", "lock.other")]]
        self.app.devices.er.async_entries_for_device.side_effect = (
            lambda reg, device, **kw: [row for row in rows if row.device_id == device])
        self.runtime["door_reminder"].configure = Mock()
        for invalid in ("contact", "other", "missing"):
            self.configure_contact("", "", mqtt_link_device_id=invalid).send_error.assert_called_once()
            self.assertNotIn("mqtt_link_device_id", self.entry.options)
        self.configure_contact("", "", mqtt_link_device_id="front").send_result.assert_called_once()
        self.configure_contact("", "").send_result.assert_called_once()  # An older panel can still save the contact.
        conn = Mock()
        self.app.websocket_api.ws_status(self.hass, conn, {"id": 1, "overview": True})
        door = conn.send_result.call_args.args[1]["doors"][0]
        self.assertEqual((door["mqtt_link_device_id"], door["mqtt_device_id"]), ("front", "front"))
        rows.clear()
        self.assertIsNone(self.app.devices.mqtt_device_id(self.hass, self.entry))
        self.configure_contact("", "", mqtt_link_device_id="").send_result.assert_called_once()
        self.assertNotIn("mqtt_link_device_id", self.entry.options)
        self.runtime["door_reminder"].configure.assert_not_called()

    async def test_door_contact_reminds_once_per_uninterrupted_opening(self):
        sensor = "binary_sensor.front"
        target = "notify.mobile_app_phone"
        current = {}
        self.hass.states = SimpleNamespace(get=current.get)
        self.hass.services = Mock(async_call=AsyncMock(), has_service=Mock(return_value=True))
        events = self.app.door_contact
        current[sensor] = SimpleNamespace(state="off", attributes={"device_class":"door"}, last_changed=0)
        self.configure_contact(sensor, "").send_result.assert_called_once()
        events.async_track_state_change_event.assert_not_called()
        self.configure_contact(sensor, target, 2).send_result.assert_called_once()
        subscribe = events.async_track_state_change_event.call_args.args
        self.assertEqual(subscribe[1], sensor)
        events.async_call_later.assert_not_called()

        def transition(value, moment):
            old = current.get(sensor)
            new = SimpleNamespace(state=value, attributes={"device_class":"door"}, last_changed=moment) if value else None
            if new:
                current[sensor] = new
            else:
                current.pop(sensor, None)
            subscribe[2](SimpleNamespace(data={"old_state": old, "new_state": new}))

        for interrupted in ("off", "unknown", "unavailable", None):
            transition("on", 1)
            timeout = events.async_call_later.call_args.args[2]
            transition(interrupted, 2)
            await timeout(None)
        self.hass.services.async_call.assert_not_awaited()
        transition("on", 3)
        transition("on", 3)  # Attribute-only update preserves the timer.
        self.assertEqual(events.async_call_later.call_count, 5)
        _, delay, timeout = events.async_call_later.call_args.args
        self.assertEqual(delay, 120)
        self.configure_contact(sensor, target, 2)  # Saving unchanged settings preserves the opening.
        self.send(state="LOCK", lock_state="not_fully_locked")
        status = self.app.websocket_api._status(self.hass, self.entry)
        self.assertEqual(status["door_contact"], {"entity_id":sensor, "target":target, "delay_minutes":2})
        self.assertIn("inte är helt låst", status["lock_summary"])
        self.send(state="UNLOCK")
        await timeout(None)
        await timeout(None)
        self.hass.services.async_call.assert_awaited_once_with("notify", "mobile_app_phone", {
            "title": "Huvudentré är öppen", "message": "Huvudentré har stått öppen i 2 minuter. Nimly visar upplåst.",
        }, blocking=True)
        transition("off", 4)
        transition("on", 5)
        self.send(lock_state="locked")
        await events.async_call_later.call_args.args[2](None)
        self.assertEqual(self.hass.services.async_call.await_count, 2)
        self.assertIn("Nimly visar låst", self.hass.services.async_call.await_args.args[2]["message"])
        self.app.mqtt.async_publish.assert_not_awaited()

    async def test_family_group_service_and_entity_deliver_one_open_door_reminder(self):
        family = "notify.familjens_telefoner"
        sensor = "binary_sensor.front"
        states = {sensor: SimpleNamespace(state="on", attributes={"device_class": "door"}, last_changed=1)}
        services = set()
        self.hass.states = SimpleNamespace(get=states.get)
        self.hass.services = SimpleNamespace(async_call=AsyncMock(), has_service=lambda d, s: (d, s) in services)
        self.configure_contact(sensor, family).send_error.assert_called_once()
        message = "Huvudentré har stått öppen i 5 minuter. Låsstatus okänd."
        for service, data in [
            ("familjens_telefoner", {"title": "Huvudentré är öppen", "message": message}),
            ("send_message", {"entity_id": family, "message": message}),
        ]:
            services.clear()
            services.add(("notify", service))
            if service == "send_message":
                states[family] = SimpleNamespace(state="unknown")
            self.configure_contact(sensor, family).send_result.assert_called_once()
            timer = self.app.door_contact.async_call_later.call_args.args[2]
            await timer(None)
            await timer(None)
            self.hass.services.async_call.assert_awaited_once_with("notify", service, data, blocking=True)
            self.hass.services.async_call.reset_mock()
            self.configure_contact(sensor, "").send_result.assert_called_once()

    async def test_code_thumbturn_is_not_a_person_or_a_code_pro_unlock(self):
        family = "notify.familjens_telefoner"
        self.hass.states = SimpleNamespace(get={family: SimpleNamespace(state="unknown")}.get)
        self.hass.services = Mock(async_call=AsyncMock(), has_service=lambda d, s: (d, s) == ("notify", "send_message"))
        back = {**self.front, "model_id": "NimlyCode", "friendly_name": "Groventré",
                "ieee_address": "0x00000000000000bb"}
        entry = SimpleNamespace(domain=self.app.DOMAIN, entry_id="back", data=back, async_on_unload=Mock(), options={})
        self.entries.append(entry)
        await self.app.async_setup_entry(self.hass, entry)
        self.subscription("bridge/devices")(SimpleNamespace(payload=json.dumps([self.front, back])))
        await asyncio.sleep(0)
        receive = self.subscription("Groventré")

        def report(method, action="unlock", retained=False):
            receive(SimpleNamespace(retain=retained, payload=json.dumps({
                "action": action, "action_source_name": method, "action_user": 11,
            })))

        status = self.app.websocket_api._status
        report("unattributed")
        self.send(action="unlock", action_source_name="unattributed", action_user=11)
        await asyncio.sleep(0)
        self.hass.services.async_call.assert_not_awaited()
        self.assertEqual(status(self.hass, entry)["unlock_history"][0]["method"], "thumbturn")
        self.assertEqual(self.hass.data[self.app.DOMAIN]["back"]["unlock_history"][0]["method"], "unattributed")
        self.assertEqual(status(self.hass, self.entry)["unlock_history"][0]["method"], "unattributed")
        self.assertIsNone(status(self.hass, self.entry)["thumbturn_notify_target"])
        self.configure_contact("", "", thumbturn_notify_target=family).send_error.assert_called_once()
        self.configure_contact("", "", entry_id="back", thumbturn_notify_target="notify.send_message").send_error.assert_called_once()
        self.configure_contact("", "", entry_id="back", thumbturn_notify_target=family).send_result.assert_called_once()
        self.configure_contact("", "", entry_id="back").send_result.assert_called_once()
        self.assertEqual(status(self.hass, entry)["thumbturn_notify_target"], family)
        report("unattributed", action="lock")
        report("unattributed", retained=True)
        for method in ("keypad", "unknown", "rfid", "self", "zigbee"):
            report(method)
        await asyncio.sleep(0)
        self.hass.services.async_call.assert_not_awaited()
        report("unattributed")
        report("unattributed")
        await asyncio.sleep(0)
        self.hass.services.async_call.assert_awaited_once_with("notify", "send_message", {
            "entity_id": family, "message": "Groventré låstes upp inifrån med vredet.",
        }, blocking=True)
        event = self.hass.bus.async_fire.call_args.args[1]
        self.assertNotIn("profile_id", event)
        self.assertNotIn("notify_target", event)
        self.assertIsNone(event["user_slot"])
        self.configure_contact("", "", entry_id="back", thumbturn_notify_target="").send_result.assert_called_once()
        report("self", action="lock")
        report("unattributed")
        await asyncio.sleep(0)
        self.assertEqual(self.hass.services.async_call.await_count, 1)

    async def test_persons_family_recipient_applies_on_existing_and_new_doors(self):
        family = "notify.familjens_telefoner"
        services = set()
        states = {}
        self.hass.states = SimpleNamespace(get=states.get)
        self.hass.services = SimpleNamespace(has_service=lambda d, s: (d, s) in services)
        (await self.set_recipient("a", family)).send_error.assert_called_once()
        services.add(("notify", "familjens_telefoner"))
        (await self.set_recipient("a", family)).send_result.assert_called_once()
        services.clear()
        services.add(("notify", "send_message"))
        states[family] = SimpleNamespace(state="unknown")
        (await self.set_recipient("a", family)).send_result.assert_called_once()
        (await self.set_recipient("a", "notify.send_message")).send_error.assert_called_once()
        (await self.set_recipient("missing", family)).send_error.assert_called_once()
        back = {**self.front, "friendly_name": "Groventré", "ieee_address": "0x00000000000000bb"}
        entry = SimpleNamespace(domain=self.app.DOMAIN, entry_id="back", data=back, async_on_unload=Mock(),
                                options={"door_access": [{"id": "a", "slot": 12}], "managed_slots": {"12": "a"}})
        self.entries.append(entry)
        await self.app.async_setup_entry(self.hass, entry)
        self.subscription("bridge/devices")(SimpleNamespace(payload=json.dumps([self.front, back])))
        await asyncio.sleep(0)
        for action in ("unlock", "lock", "unlock"):
            message = {"action": action, "action_source_name": "keypad"}
            self.send(**message, action_user=11)
            self.subscription("Groventré")(SimpleNamespace(retain=False, payload=json.dumps({**message, "action_user": 12})))
            if action == "lock":
                # Cached panels may still include a door ID when saving the person's preference.
                (await self.set_recipient("a", "", entry_id="back")).send_result.assert_called_once()
        unlocks = [c.args[1] for c in self.hass.bus.async_fire.call_args_list if c.args[1]["action"] == "unlock"]
        self.assertEqual([(e["lock_name"], e["profile_name"], e.get("notify_target")) for e in unlocks], [
            ("Huvudentré", "Anna", family), ("Groventré", "Anna", family),
            ("Huvudentré", "Anna", None), ("Groventré", "Anna", None)])

    async def test_contact_settings_and_reload_cancel_obsolete_reminders(self):
        api = self.app.websocket_api
        events = self.app.door_contact
        sensor, other = "binary_sensor.front", "binary_sensor.back"
        target = "persistent_notification.create"
        opened = SimpleNamespace(state="on", attributes={"device_class":"opening"}, last_changed=1)
        states = {sensor:opened, other:opened, "binary_sensor.motion":SimpleNamespace(attributes={"device_class":"motion"})}
        self.hass.states = SimpleNamespace(get=states.get)
        self.hass.services = Mock(async_call=AsyncMock(), has_service=Mock(return_value=True))
        self.configure_contact("binary_sensor.motion", "").send_error.assert_called_once()
        self.configure_contact(sensor, "lock.unlock").send_error.assert_called_once()
        self.configure_contact("", target).send_error.assert_called_once()
        self.configure_contact(sensor, target, entry_id="missing").send_error.assert_called_once()
        self.configure_contact(sensor, target).send_result.assert_called_once()
        old = events.async_call_later.call_args.args[2]
        self.configure_contact(other, target)
        self.assertEqual(events.async_track_state_change_event.call_args.args[1], other)
        unload = self.runtime["door_reminder"].stop
        self.entry.async_on_unload.assert_any_call(unload)
        before_restart = events.async_call_later.call_args.args[2]
        unload()
        await self.setup_entry()
        after_restart = events.async_call_later.call_args.args[2]
        self.assertIsNot(before_restart, after_restart)
        await old(None)
        await before_restart(None)
        self.hass.services.async_call.assert_not_awaited()
        states.pop(other)
        self.configure_contact("", "").send_result.assert_called_once()
        await after_restart(None)
        self.hass.services.async_call.assert_not_awaited()
        self.assertEqual(api._status(self.hass, self.entry)["door_contact"], {})
        self.app.mqtt.async_publish.assert_not_awaited()

    async def test_programming_event_updates_pin_without_manual_confirmation(self):
        pin = "87654321"
        error = await self.app.submit(self.hass, self.entry, 12, "add", pin, profile_id="b")
        self.assertIsNone(error)
        publication = self.app.mqtt.async_publish.await_args
        self.assertEqual(json.loads(publication.args[2])["pin_code"]["pin_code"], int(pin))
        self.assertIs(publication.kwargs["retain"], False)
        self.assertEqual(set(self.entry.options["pin_inflight"]), {"kind", "slot", "profile_id", "started_at"})
        self.assertNotIn(pin, json.dumps(self.entry.options))
        self.send(action="pin_code_changed", action_user=12, retained=True)
        self.send(action="pin_code_changed", action_user=11)
        self.send(action="pin_code_deleted", action_user=12)
        self.send(last_successful_pincode_save=1000, action_user=12)
        self.assertEqual(self.runtime["pin_status"]["state"], "awaiting_ack")
        self.send(action="pin_code_changed", action_user=12)
        self.assertEqual(self.runtime["pin_status"]["state"], "acknowledged")
        self.assertEqual(self.entry.options["managed_slots"]["12"], "b")
        self.assertNotIn("pin_inflight", self.entry.options)
        self.assertNotIn(pin, json.dumps([self.entry.options, self.person_store.async_load.return_value]))
        self.assertFalse(self.app.websocket_api._status(self.hass, self.entry)["pin_blocked"])
        self.app.mqtt.async_publish.assert_awaited_once()

    async def test_late_lock_reply_clears_cooldown_without_resending(self):
        api = self.app.websocket_api
        ops = self.app.pin_ops
        self.entry.options["expiry_job"] = {"state":"submitted", "slot":11, "profile_id":"a"}
        with patch.object(ops, "time", return_value=1000), patch.object(ops, "TIMEOUT_SECONDS", 0):
            self.assertIsNone(await self.app.submit(self.hass, self.entry, 11, "delete", profile_id="a", scheduled=True))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        self.assertEqual(self.runtime["pin_status"]["state"], "uncertain_timeout")
        self.entry.options["expiry_job"]["state"] = "uncertain"
        self.runtime["expiry_hold"] = True
        with patch.object(ops, "time", return_value=1045.1):
            status = api._status(self.hass, self.entry)
            self.assertEqual(status["pin_verify_wait"], 75)
            conn = Mock()
            await api.ws_pin_resolve(self.hass, conn, {"id":1, "entry_id":"home", "success":True, "confirm":True})
            self.assertEqual(conn.send_error.call_args.args[1], "cooldown_active")
            self.assertIn("75 s", conn.send_error.call_args.args[2])
            self.send(action="pin_code_deleted", action_user=11, retained=True)
            self.send(action="pin_code_changed", action_user=11)
            self.assertTrue(self.runtime["blocked_operation"])
            self.send(action="pin_code_deleted", action_user=11)
        self.assertNotIn("11", self.entry.options["managed_slots"])
        self.assertEqual(self.entry.options["expiry_job"]["state"], "confirmed")
        self.assertFalse(api._status(self.hass, self.entry)["pin_blocked"])
        self.assertIsNone(api._status(self.hass, self.entry)["pin_verify_wait"])
        self.app.mqtt.async_publish.assert_awaited_once()

    async def test_manual_confirmation_available_only_after_wait(self):
        ops = self.app.pin_ops
        api = self.app.websocket_api
        self.app.mqtt.async_publish.side_effect = OSError()
        with patch.object(ops, "time", return_value=1000):
            self.assertEqual(await self.app.submit(self.hass, self.entry, 12, "add", "4321", profile_id="b"), "publish_uncertain")
        with patch.object(ops, "time", return_value=1120):
            self.send(action="pin_code_added", action_user=12)
            self.assertEqual(api._status(self.hass, self.entry)["pin_verify_wait"], 0)
            conn = Mock()
            await api.ws_pin_resolve(self.hass, conn, {"id":1, "entry_id":"home", "success":False, "confirm":True})
        conn.send_error.assert_not_called()
        self.assertFalse(api._status(self.hass, self.entry)["pin_blocked"])
        self.assertNotIn("12", self.entry.options["managed_slots"])
        self.app.mqtt.async_publish.assert_awaited_once()

    async def test_add_discovered_lock_and_keep_door_events_separate(self):
        other = {**self.front, "friendly_name": "Garage", "ieee_address": "0x00000000000000bb"}
        lamp = {**other, "friendly_name": "Lamp", "ieee_address": "0x00000000000000cc", "model_id": "Bulb"}
        await self.advertise(lamp, self.front, other)
        api = self.app.websocket_api
        status = api._status(self.hass, self.entry)
        self.assertEqual([d["friendly_name"] for d in status["available_devices"]], ["Garage"])
        self.assertEqual([d["friendly_name"] for d in status["added_devices"]], ["Huvudentré"])
        self.assertEqual(self.entry.data["ieee_address"], self.front["ieee_address"])
        self.assertTrue(self.entry.data["legacy"])

        async def init(domain, context, data):
            self.assertEqual(context, {"source": "import"})
            flow = self.app.config_flow.NimlyAccessManagerConfigFlow()
            flow.hass = self.hass
            flow.async_set_unique_id = AsyncMock()
            flow._abort_if_unique_id_configured = Mock()
            flow.async_create_entry = lambda **fields: {"type": "create_entry", **fields}
            result = await flow.async_step_import(data)
            flow.async_set_unique_id.assert_awaited_once_with("zigbee2mqtt/" + other["ieee_address"])
            self.entries.append(SimpleNamespace(data=result["data"], domain=domain, options={},
                                                async_on_unload=Mock(), entry_id="garage"))
            return result
        self.hass.config_entries.flow = SimpleNamespace(async_init=AsyncMock(side_effect=init))
        conn = Mock()
        add = {"id": 1, "entry_id": "home", "ieee_address": other["ieee_address"]}
        await api.ws_device_add(self.hass, conn, add)
        conn.send_result.assert_called_once_with(1, {"entry_id": "garage"})
        await api.ws_device_add(self.hass, conn, add)
        self.hass.config_entries.flow.async_init.assert_awaited_once()
        self.assertEqual(api._status(self.hass, self.entry)["available_devices"], [])
        await api.ws_device_add(self.hass, conn, {**add, "ieee_address": lamp["ieee_address"]})
        conn.send_error.assert_called_once()
        self.assertIsNone(api._entry(self.hass, {"entry_id": "missing"}))
        self.assertIs(api._entry(self.hass, {}), self.entry)

        garage = self.entries[-1]
        await self.app.async_setup_entry(self.hass, garage)
        self.subscription("bridge/devices")(SimpleNamespace(payload=json.dumps([self.front, other])))
        await asyncio.sleep(0)
        msg = SimpleNamespace(retain=False, payload=json.dumps({"action": "unlock", "action_user": 11,
                                                                 "action_source_name": "keypad"}))
        self.subscription("Garage")(msg)
        self.receive(msg)
        garage_event, home_event = [call.args[1] for call in self.hass.bus.async_fire.call_args_list]
        self.assertEqual((garage_event["lock_id"], garage_event["entry_id"]), (other["ieee_address"], "garage"))
        self.assertNotIn("profile_id", garage_event)
        self.assertEqual((home_event["lock_id"], home_event["profile_name"]), ("huvudentre", "Anna"))
        row = api._status(self.hass, garage)["unlock_history"][0]
        self.assertEqual(row["pin_reference"], {"id":"a", "name":"Anna", "source":"directory"})
        self.assertNotIn("notify_target", garage_event)
        self.assertEqual(len(api._status(self.hass, garage)["unlock_history"]), 1)
        self.assertEqual(len(api._status(self.hass, self.entry)["unlock_history"]), 1)
        self.app.mqtt.async_publish.assert_not_awaited()

    async def test_existing_person_programs_second_door_with_same_id_and_separate_receipts(self):
        garage = SimpleNamespace(domain=self.app.DOMAIN, entry_id="garage", title="Groventré",
                                 async_on_unload=Mock(), options={"test_slots": [3]},
                                 data={"ieee_address": "0x00000000000000bb", "model_id": "NimlyCode",
                                       "friendly_name": "Groventré"})
        self.entries.append(garage)
        await self.app.async_setup_entry(self.hass, garage)
        device = {**self.front, **garage.data}
        self.subscription("bridge/devices")(SimpleNamespace(payload=json.dumps([self.front, device])))
        await asyncio.sleep(0)
        api = self.app.websocket_api
        conn = Mock()
        edit = {"id": 1, "profile_id": "a", "name": "Anna A", "category": "family"}
        await api.ws_profile_save(self.hass, conn, edit)
        self.assertEqual(conn.send_result.call_args.args[1], {"profile_id": "a", "user_id": 11})
        self.assertNotIn("door_access", garage.options)
        self.assertEqual(self.entry.options["door_access"][0], {"id":"a", "slot":11})
        self.assertEqual(api._status(self.hass, self.entry)["profiles"][0]["name"], "Anna A")
        self.app.mqtt.async_publish.assert_not_awaited()
        api.ws_status(self.hass, conn, {"id": 2, "overview": True})
        self.assertEqual([d["entry_id"] for d in conn.send_result.call_args.args[1]["doors"]], ["home", "garage"])
        await api.ws_pin_submit(self.hass, conn, {"id": 3, "entry_id": "garage", "profile_id": "a",
                                                  "operation": "add", "confirm": True, "pin": "4821"})
        topic, payload = self.app.mqtt.async_publish.await_args.args[1:3]
        self.assertEqual(topic, f"zigbee2mqtt/{garage.data['ieee_address']}/set")
        self.assertEqual(json.loads(payload)["pin_code"]["user"], 11)
        self.send(action="pin_code_added", action_user=11)
        self.assertNotIn("managed_slots", garage.options)
        receive = self.subscription("Groventré")
        # A live PIN unlock can precede the programming receipt on this door.
        receive(SimpleNamespace(retain=False, payload='{"action":"unlock","action_user":11,"action_source_name":"keypad"}'))
        self.assertEqual(api._status(self.hass, garage)["unlock_history"][0]["pin_reference"],
                         {"id":"a", "name":"Anna A", "source":"door"})
        self.assertNotIn("managed_slots", garage.options)
        self.assertNotIn("profile_id", self.hass.bus.async_fire.call_args.args[1])
        receive(SimpleNamespace(retain=False, payload='{"action":"pin_code_added","action_user":11}'))
        self.assertEqual(garage.options["managed_slots"], {"11": "a"})
        self.assertEqual(self.entry.options["managed_slots"], {"11": "a"})
        receive(SimpleNamespace(retain=False, payload='{"action":"lock","action_source_name":"self"}'))
        receive(SimpleNamespace(retain=False, payload='{"action":"unlock","action_user":11,"action_source_name":"keypad"}'))
        self.assertEqual(api._status(self.hass, garage)["unlock_history"][0]["profile_name"], "Anna A")
        self.assertEqual(self.hass.bus.async_fire.call_args.args[1]["notify_target"], "notify.mobile_app_test")
        self.assertEqual(api._status(self.hass, self.entry)["unlock_history"], [])
        enroll = {"id": 4, "entry_id": "garage", "profile_id": "a", "label": "Bricka"}
        await api.ws_enroll(self.hass, conn, {**enroll, "method": "rfid"})
        self.assertEqual(conn.send_result.call_args.args[1]["slot"], 200)
        conn.send_error.assert_not_called()
        await api.ws_enroll(self.hass, conn, {**enroll, "method": "fingerprintsensor"})
        self.assertEqual(conn.send_error.call_args.args[1], "unsupported_lock")
        read_only = {**device, "definition": {"exposes": [{"type": "lock"}, {"property": "pin_code", "access": 1}]}}
        self.subscription("bridge/devices")(SimpleNamespace(payload=json.dumps([self.front, read_only])))
        self.assertFalse(api._status(self.hass, garage)["supports_pin"])
        self.assertEqual(await self.app.submit(self.hass, garage, 11, "add", "4821", profile_id="a"), "unsupported")
        self.app.mqtt.async_publish.assert_awaited_once()

    async def test_directory_reserves_ids_without_doors_and_survives_restart(self):
        api = self.app.websocket_api
        self.entries = []
        create = {"id": 1, "name": "Bo", "category": "family"}
        first, second = Mock(), Mock()
        await asyncio.gather(api.ws_profile_save(self.hass, first, create), api.ws_profile_save(self.hass, second, create))
        a, b = [c.send_result.call_args.args[1] for c in (first, second)]
        self.assertEqual({a["user_id"], b["user_id"]}, {3, 4})
        self.assertNotEqual(a["profile_id"], b["profile_id"])
        self.hass.services = Mock(has_service=Mock(return_value=True))
        (await self.set_recipient(a["profile_id"], "persistent_notification.create")).send_result.assert_called_once()
        await self.app.setup_people(self.hass, self.person_store)
        self.assertEqual(api.people(self.hass)[a["profile_id"]]["user_id"], a["user_id"])
        self.assertEqual(api.people(self.hass)[a["profile_id"]]["unlock_notify_target"], "persistent_notification.create")
        self.assertNotIn("unlock_notify_target", api.people(self.hass)[b["profile_id"]])
        await api.ws_person_remove(self.hass, first, {"id":2, "profile_id":a["profile_id"], "confirm":True})
        self.assertNotIn(a["profile_id"], api.people(self.hass))
        self.assertIn(b["profile_id"], api.people(self.hass))
        self.app.mqtt.async_publish.assert_not_awaited()

    async def test_one_owned_tag_two_manual_door_registrations(self):
        api, conn = self.app.websocket_api, Mock()
        person = {"id": 1, "profile_id": "b"}
        create = {**person, "tag_id": "a" * 32, "label": "Grön"}
        await asyncio.gather(*(api.ws_tag_create(self.hass, conn, create) for _ in range(2)))
        tag = conn.send_result.call_args.args[1]
        self.assertEqual(api.people(self.hass)["b"]["tags"], [tag])
        self.assertNotIn("rfid_credentials", self.entry.options)
        await api.ws_profile_save(self.hass, conn, {**person, "name": "Bobi", "category": "family"})
        await self.app.setup_people(self.hass, self.person_store)
        self.assertEqual(api.people(self.hass)["b"]["tags"], [tag])

        garage = SimpleNamespace(domain=self.app.DOMAIN, entry_id="garage", title="Groventré",
                                 async_on_unload=Mock(), options={"other_credential_slots": {"rfid": [12]}},
                                 data={"ieee_address": "0x00000000000000bb", "model_id": "NimlyCode",
                                       "friendly_name": "Groventré"})
        self.entries.append(garage)
        await self.app.async_setup_entry(self.hass, garage)
        self.subscription("bridge/devices")(SimpleNamespace(payload=json.dumps([self.front, {**self.front, **garage.data}])))
        await asyncio.sleep(0)
        grant = {**person, "tag_id": tag["id"], "method": "rfid", "entry_id": "home"}
        await api.ws_enroll(self.hass, conn, {**grant, "profile_id": "a"})
        self.assertEqual(conn.send_error.call_args.args[1], "unknown_tag")
        for target in [self.entry, garage, self.entry]:
            await api.ws_enroll(self.hass, conn, {**grant, "entry_id": target.entry_id})
            self.assertEqual(len(target.options["rfid_credentials"]), 1)
            self.assertEqual(target.options["rfid_credentials"][0]["tag_id"], tag["id"])
        front = self.entry.options["rfid_credentials"][0]
        back = garage.options["rfid_credentials"][0]
        self.assertEqual((front["slot"], back["slot"]), (200, 200))
        self.assertEqual(back["state"], "reserved")
        self.assertNotEqual(front["id"], back["id"])
        # A second physical tag cannot use a slot already held by the first on this door.
        await api.ws_tag_create(self.hass, conn, {**create, "tag_id": "b" * 32})
        await api.ws_enroll(self.hass, conn, {**grant, "tag_id": "b" * 32})
        second = conn.send_result.call_args.args[1]
        self.assertEqual(second["slot"], 201)
        self.assertEqual(self.entry.options["rfid_credentials"], [front, second])
        action = {"id": 1, "entry_id": "home", "credential_id": front["id"], "method": "rfid"}
        api.ws_enrollment_change(self.hass, conn, {**action, "operation": "occupied"})
        replacement = conn.send_result.call_args.args[1]
        self.assertEqual(replacement["tag_id"], tag["id"])
        self.assertEqual((replacement["slot"], replacement["state"]), (202, "reserved"))
        self.assertEqual(self.entry.options["other_credential_slots"]["rfid"], [200])
        api.ws_enrollment_change(self.hass, conn, {**action, "operation": "ready"})
        self.assertEqual(conn.send_error.call_args.args[1], "invalid_operation")
        action["credential_id"] = replacement["id"]
        api.ws_enrollment_change(self.hass, conn, {**action, "operation": "ready"})
        self.send(action="unlock", action_source_name="rfid", action_user=replacement["slot"])
        self.assertEqual(self.hass.bus.async_fire.call_args.args[1]["profile_name"], "Bobi")
        self.assertEqual(garage.options["rfid_credentials"][0]["state"], "reserved")
        await api.ws_tag_remove(self.hass, conn, create)
        self.assertEqual(conn.send_error.call_args.args[1], "access_remaining")
        api.ws_enrollment_change(self.hass, conn, {**action, "operation": "release"})
        self.assertEqual(conn.send_error.call_args.args[1], "confirmation_required")
        for door, row in [("home", replacement), ("garage", back)]:
            api.ws_enrollment_change(self.hass, conn, {**action, "entry_id": door, "credential_id": row["id"],
                                                       "operation": "release", "confirm_slot_empty": True})
        await self.app.setup_people(self.hass, self.person_store)
        self.assertIn(tag, api.people(self.hass)["b"]["tags"])
        await api.ws_tag_remove(self.hass, conn, create)
        self.assertNotIn(tag, api.people(self.hass)["b"]["tags"])
        self.app.mqtt.async_publish.assert_not_awaited()

    async def test_migrate_distinct_legacy_tags_even_if_name_and_slot_match(self):
        api = self.app.websocket_api
        grant = {"id": "one", "profile_id": "b", "slot": 100, "label": "Nyckelring", "state": "linked_unverified"}
        self.entry.options["rfid_credentials"] = [grant]
        other = SimpleNamespace(entry_id="back", data={}, options={"rfid_credentials": [
            {**grant, "id": "two", "state": "awaiting_unlock", "verify_from": 1, "verify_until": 121},
            {**grant, "id": "gone", "state": "revoked"}]})
        self.entries.append(other)
        original = json.dumps([e.options for e in self.entries])
        for _ in range(2):
            await self.app.setup_people(self.hass, self.person_store)
            self.assertEqual({t["id"] for t in api.people(self.hass)["b"]["tags"]}, {"one", "two"})
            self.assertEqual(json.dumps([e.options for e in self.entries]), original)
        conn = Mock()
        request = {"id": 1, "profile_id": "b", "entry_id": "home", "method": "rfid", "tag_id": "two"}
        await api.ws_enroll(self.hass, conn, request)
        new = conn.send_result.call_args.args[1]
        self.assertEqual((new["tag_id"], new["slot"]), ("two", 200))
        self.assertEqual(self.entry.options["rfid_credentials"][0], grant)
        legacy = {**request, "entry_id": "back", "credential_id": "two"}
        api.ws_enrollment_change(self.hass, conn, {**legacy, "operation": "ready"})
        self.assertEqual(conn.send_result.call_args.args[1]["slot"], 100)
        conn.send_error.assert_not_called()
        self.entry.options["other_credential_slots"] = {"rfid": [101], "fingerprintsensor": [102]}
        manual = {**request, "label": "Äldre klient", "confirm_registered": True}
        await api.ws_rfid_link(self.hass, conn, {**manual, "slot": 101})
        self.assertTrue(conn.send_result.call_args.args[1]["linked"])
        self.assertEqual(self.entry.options["other_credential_slots"]["rfid"], [])
        for used in [12, 100, 101, 102, new["slot"]]:
            await api.ws_rfid_link(self.hass, conn, {**manual, "slot": used})
            self.assertEqual(conn.send_error.call_args.args[1], "slot_already_linked")
        self.app.mqtt.async_publish.assert_not_awaited()

    async def test_existing_fingerprint_reservation_on_own_pin_gets_new_guide(self):
        api, conn = self.app.websocket_api, Mock()
        verified = self.entry.options["fingerprint_credentials"][0]
        old = {"id": "old", "profile_id": "b", "slot": 12, "state": "reserved", "label": "Pekfinger"}
        self.entry.options["fingerprint_credentials"].append(old)
        self.entry.options["managed_slots"]["12"] = "b"
        def fingers():
            return next(p["fingerprints"] for p in api._status(self.hass, self.entry)["profiles"] if p["id"] == "b")
        self.assertTrue(fingers()[1]["slot_conflict"])
        change = {"id": 1, "entry_id": "home", "method": "fingerprintsensor", "credential_id": "old"}
        api.ws_enrollment_change(self.hass, conn, {**change, "operation": "ready"})
        self.assertEqual(conn.send_error.call_args.args[1], "slot_conflict")
        api.ws_enrollment_change(self.hass, conn, {**change, "operation": "reassign"})
        self.assertEqual(conn.send_error.call_args.args[1], "confirmation_required")
        self.assertEqual(self.entry.options["fingerprint_credentials"], [verified, old])
        api.ws_enrollment_change(self.hass, conn, {**change, "operation": "reassign", "confirm_slot_empty": True})
        new = conn.send_result.call_args.args[1]
        self.assertEqual(new["slot"], 51)
        self.assertFalse(fingers()[1]["slot_conflict"])
        self.assertEqual(self.entry.options["fingerprint_credentials"], [verified, new])
        self.assertEqual(self.entry.options["managed_slots"]["12"], "b")
        api.ws_enrollment_change(self.hass, conn, {**change, "credential_id": new["id"], "operation": "ready"})
        self.send(action="unlock", action_source_name="keypad", action_user=12)
        self.assertEqual(fingers()[1]["state"], "awaiting_unlock")
        self.send(action="unlock", action_source_name="fingerprintsensor", action_user=51)
        self.assertEqual(fingers()[1]["state"], "verified")
        self.assertEqual(self.hass.bus.async_fire.call_args.args[1]["profile_id"], "b")
        self.app.mqtt.async_publish.assert_not_awaited()

    async def test_concurrent_reservations_consider_other_doors_and_unassigned_pin_ids(self):
        api = self.app.websocket_api
        other = SimpleNamespace(entry_id="back", data={}, options={
            "rfid_credentials": [{"id":"t", "profile_id":"a", "slot":51, "state":"reserved"}],
            "other_credential_slots": {"keypad": [52, 200]}, "test_slots": [3]})
        self.entries.append(other)
        api.people(self.hass)["c"] = {"id":"c", "name":"C", "user_id":53}
        base = {"id": 1, "profile_id": "b", "entry_id": "home", "label": "Vänster"}
        async def reserve(method, request_id):
            conn = Mock()
            await api.ws_enroll(self.hass, conn, {**base, "method": method, "request_id": request_id})
            conn.send_error.assert_not_called()
            return conn.send_result.call_args.args[1]
        first, retry, second, tag = await asyncio.gather(reserve("fingerprintsensor", "a" * 32),
            reserve("fingerprintsensor", "a" * 32), reserve("fingerprintsensor", "b" * 32), reserve("rfid", "c" * 32))
        self.assertEqual(first, retry)
        self.assertEqual({first["slot"], second["slot"]}, {54, 55})
        self.assertEqual(tag["slot"], 201)
        local = {**base, "entry_id": "home", "confirm_registered": True, "slot": 4}
        conn = Mock()
        await api.ws_rfid_link(self.hass, conn, local)
        conn.send_error.assert_not_called()
        self.assertEqual(await self.app.submit(self.hass, self.entry, 4, "add", "4321"), "slot_taken")
        await api.ws_profile_save(self.hass, conn, {"id": 1, "name": "Ny", "category": "family"})
        self.assertEqual(conn.send_result.call_args.args[1]["user_id"], 5)
        self.app.mqtt.async_publish.assert_not_awaited()

    async def test_migration_preserves_different_legacy_slots_and_refuses_conflicts(self):
        api = self.app.websocket_api
        self.entry.options["profiles"] = [{"id":"a", "name":"Anna", "slot":11}]
        self.entry.data["legacy"] = True
        other = SimpleNamespace(entry_id="back", data={}, options={"profiles":[
            {"id":"a", "name":"Anna", "slot":5}, {"id":"c", "name":"Anna", "slot":11}]})
        self.entries.append(other)
        await self.app.setup_people(self.hass, self.person_store)
        directory = api.people(self.hass)
        self.assertEqual(directory["a"]["user_id"], 11)
        self.assertNotEqual(directory["c"]["user_id"], 11)
        self.assertEqual(api.credential_target(self.hass, other, "a")["slot"], 5)
        self.assertEqual(api.credential_target(self.hass, other, "c")["slot"], 11)
        await self.app.setup_people(self.hass, self.person_store)
        self.assertEqual(directory, api.people(self.hass))
        self.assertEqual(await self.app.submit(self.hass, self.entry, 11, "add", "4321"), "slot_taken")
        other.options["test_slots"] = [12]
        with self.assertRaisesRegex(api.PersonError, "upptagen"):
            api.credential_target(self.hass, other, "b", allow_new=True)
        self.app.mqtt.async_publish.assert_not_awaited()

    async def test_conflicting_door_recipients_survive_migration_until_a_common_choice(self):
        api = self.app.websocket_api
        phone = "notify.mobile_app_work"
        family = "notify.familjens_telefoner"
        self.entry.options["door_access"][1]["unlock_notify_target"] = phone
        back = SimpleNamespace(entry_id="back", data={}, options={"profiles": [
            {"id": "b", "slot": 46, "name": "Bo", "unlock_notify_target": family},
            {"id": "c", "slot": 47, "name": "Bo", "unlock_notify_target": family},
        ]})
        self.entries.append(back)
        await self.app.setup_people(self.hass, self.person_store)
        self.assertEqual(self.entry.options["door_access"][1], {"id": "b", "slot": 12})
        self.assertEqual(back.options["door_access"], [{"id": "b", "slot": 46}, {"id": "c", "slot": 47}])
        await self.app.setup_people(self.hass, self.person_store)
        def target(entry):
            return next(p["unlock_notify_target"] for p in api.door_profiles(self.hass, entry) if p["id"] == "b")
        self.assertEqual([target(entry) for entry in self.entries], [phone, family])
        self.assertEqual(api.people(self.hass)["b"]["legacy_unlock_notify_targets"], {"home": phone, "back": family})
        self.assertEqual(api.people(self.hass)["c"]["unlock_notify_target"], family)

        self.hass.services = Mock(has_service=Mock(return_value=True))
        (await self.set_recipient("b", phone)).send_result.assert_called_once()
        self.assertEqual([target(entry) for entry in self.entries], [phone, phone])
        self.assertNotIn("legacy_unlock_notify_targets", api.people(self.hass)["b"])
        (await self.set_recipient("b", "")).send_result.assert_called_once()
        # A stale door record left by an interrupted upgrade cannot re-enable notifications.
        back.options["door_access"][0]["unlock_notify_target"] = family
        await self.app.setup_people(self.hass, self.person_store)
        self.assertEqual([target(entry) for entry in self.entries], ["", ""])
        self.assertEqual(api.people(self.hass)["c"]["unlock_notify_target"], family)

    async def test_tag_on_new_door_does_not_claim_or_clear_a_pin(self):
        api = self.app.websocket_api
        self.entry.options["door_access"] = [ref for ref in self.entry.options["door_access"] if ref["id"] != "b"]
        self.entry.options["fingerprint_credentials"] = []
        self.entry.options["test_slots"] = [12]
        msg = {"id": 1, "entry_id":"home", "profile_id":"b", "method":"rfid", "label":"Nyckelring"}
        conn = Mock()
        await api.ws_enroll(self.hass, conn, msg)
        tag = conn.send_result.call_args.args[1]
        profile = next(p for p in api._status(self.hass, self.entry)["profiles"] if p["id"] == "b")
        self.assertFalse(profile["pin_assigned"])
        self.assertNotEqual(tag["slot"], 12)
        await api.ws_pin_submit(self.hass, conn, {**msg, "operation":"add", "confirm":True, "pin":"4321"})
        self.assertEqual(conn.send_error.call_args.args[1], "slot_taken")
        api.ws_enrollment_change(self.hass, conn, {**msg, "credential_id":tag["id"], "operation":"release", "confirm_slot_empty":True})
        await api.ws_profile_delete(self.hass, conn, {**msg, "confirm":True, "confirm_slot_owner":True})
        self.assertFalse(conn.send_result.call_args.args[1]["submitted"])
        self.assertEqual(self.entry.options["test_slots"], [12])
        self.assertEqual(api.people(self.hass)["b"]["user_id"], 12)
        self.app.mqtt.async_publish.assert_not_awaited()

    async def test_failed_migration_leaves_legacy_profiles_for_retry(self):
        legacy = {"id":"d", "slot":15, "name":"Hilda", "unlock_notify_target":"notify.mobile_app_phone"}
        entry = SimpleNamespace(entry_id="new", data={}, options={"profiles":[legacy]})
        self.entries.append(entry)
        store = Mock(async_load=AsyncMock(return_value=self.person_store.async_load.return_value),
                     async_save=AsyncMock(side_effect=OSError))
        with self.assertRaises(OSError):
            await self.app.setup_people(self.hass, store)
        self.assertEqual(entry.options, {"profiles":[legacy]})
        await self.app.setup_people(self.hass, self.person_store)
        self.assertEqual(entry.options, {"door_access":[{"id":"d", "slot":15}]})
        self.assertEqual(self.app.websocket_api.people(self.hass)["d"]["user_id"], 15)
        self.assertEqual(self.app.websocket_api.people(self.hass)["d"]["unlock_notify_target"], "notify.mobile_app_phone")

    async def test_last_door_removal_preserves_identity_and_id_reservation(self):
        api = self.app.websocket_api
        conn = Mock()
        msg = {"id":1, "profile_id":"a", "confirm":True, "confirm_slot_owner":True, "entry_id":"home"}
        await api.ws_person_remove(self.hass, conn, msg)
        self.assertEqual(conn.send_error.call_args.args[1], "access_remaining")
        await api.ws_profile_delete(self.hass, conn, msg)
        self.assertEqual(self.entry.options["door_access"][0]["id"], "a")
        self.send(action="pin_code_deleted", action_user=11)
        self.assertFalse(any(ref["id"] == "a" for ref in self.entry.options["door_access"]))
        await self.app.setup_people(self.hass, self.person_store)
        self.assertEqual(api.people(self.hass)["a"]["user_id"], 11)
        self.assertEqual(await self.app.submit(self.hass, self.entry, 11, "add", "4321"), "slot_taken")

    async def test_renamed_device_and_reused_name_never_retargets_writes(self):
        renamed = {**self.front, "friendly_name": "Plan 1/Entré"}
        replacement = {**self.front, "ieee_address": "0x00000000000000cc"}
        await self.advertise(renamed, replacement)
        self.assertEqual(self.entry.data["friendly_name"], renamed["friendly_name"])
        self.send(action="unlock", action_source_name="keypad", action_user=11)
        self.assertEqual(self.runtime["unlock_history"], [])
        self.subscription("Plan 1/Entré")(SimpleNamespace(retain=False, payload='{"action":"unlock"}'))
        self.assertEqual(self.runtime["unlock_history"][0]["lock_id"], "huvudentre")
        self.assertIsNone(await self.app.submit(self.hass, self.entry, 11, "add", "1234", profile_id="a"))
        self.assertEqual(self.app.mqtt.async_publish.await_args.args[1], "zigbee2mqtt/" + self.front["ieee_address"] + "/set")
        await self.advertise(replacement)
        self.assertEqual(self.runtime["lock"]["metadata"], {})
        self.assertEqual(self.entry.data["ieee_address"], self.front["ieee_address"])
        self.assertEqual(await self.app.submit(self.hass, self.entry, 11, "add", "1234", profile_id="a"), "unsupported")
        self.app.mqtt.async_publish.assert_awaited_once()

    def test_inventory_excludes_unrelated_ambiguous_and_disabled_devices(self):
        def available(*rows):
            return set(self.app.devices.inventory(list(rows)))
        ieee = self.front["ieee_address"]
        self.assertEqual(available(self.front), {ieee})
        for overrides in ({"disabled": True}, {"supported": False}, {"friendly_name": "doors/+"},
                          {"model_id": "Other"}, {"definition": {"exposes": [{"type":"switch"}]}}):
            self.assertEqual(available({**self.front, **overrides}), set())
        self.assertEqual(available(self.front, {**self.front, "ieee_address": "0x00000000000000ff"}), set())
        self.assertEqual(available(self.front, {**self.front, "friendly_name": "Annat namn"}), set())
        for eps in ({}, {"3":{"clusters":{"input":22}}}, {"11":self.front["endpoints"]["11"],
                                                           "12":self.front["endpoints"]["11"]}):
            self.assertIsNone(self.app.devices.inventory([{**self.front, "endpoints":eps}])[ieee]["door_endpoint"])

    async def test_new_install_waits_for_explicit_selection(self):
        root = SimpleNamespace(data={"base_topic":"house", "discovery_only":True}, options={},
                               entry_id="bridge", async_on_unload=Mock())
        self.entries = [root]
        await self.app.async_setup_entry(self.hass, root)
        before = self.app.mqtt.async_subscribe.await_count
        status = self.app.websocket_api._status
        self.assertFalse(status(self.hass, root)["inventory_received"])
        self.assertEqual(status(self.hass, root)["added_devices"], [])
        bridge = self.app.mqtt.async_subscribe.await_args.args[2]
        code = {**self.front, "friendly_name": "Kitchen", "model_id": "NimlyCode"}
        bridge(SimpleNamespace(payload=json.dumps([code])))
        self.assertEqual(status(self.hass, root)["available_devices"][0]["friendly_name"], "Kitchen")
        self.assertEqual(self.app.mqtt.async_subscribe.await_count, before)
        self.assertEqual(status(self.hass, root)["locks"], [])
        self.assertIsNone(self.app.websocket_api._entry(self.hass, {"entry_id":"bridge"}))
        bridge(SimpleNamespace(payload="[]"))
        self.assertTrue(status(self.hass, root)["inventory_received"])
        self.assertEqual(status(self.hass, root)["available_devices"], [])
        self.app.mqtt.async_publish.assert_not_awaited()

    def test_duplicate_retained_telemetry_and_snapshot(self):
        pin = "24681357"
        unlock = dict(action="unlock", action_source_name="keypad", action_user=11, last_used_pin_code=pin)
        self.send(retained=True, **unlock)
        self.send(last_unlock_source="rfid", last_unlock_user="11", lock_state="unlocked")
        self.assertEqual(self.runtime["unlock_history"], [])
        self.send(**unlock)
        self.send(**unlock)
        self.hass.bus.async_fire.assert_called_once()
        _, event = self.hass.bus.async_fire.call_args.args
        self.assertEqual((event["profile_id"], event["notify_target"]), ("a", "notify.mobile_app_test"))
        self.assertNotIn("last_used_pin_code", self.runtime["lock"]["telemetry"])
        snapshot = self.store.async_delay_save.call_args.args[0]()
        self.assertNotIn(pin, json.dumps([event, snapshot, self.app.websocket_api._status(self.hass, self.entry)]))
        first, = self.runtime["unlock_history"]
        self.assertEqual(set(first), {"at", "lock_id", "method", "user_slot", "profile_id", "profile_name"})
        self.assertEqual(first["profile_name"], "Anna")
        self.assertTrue(first["at"].endswith("+00:00"))
        self.app.websocket_api.people(self.hass)["a"]["name"] = "Nytt namn"
        self.app.websocket_api.people(self.hass)["a"]["unlock_notify_target"] = ""
        self.send(action="lock", action_source_name="keypad", action_user=11)
        self.assertEqual(len(self.runtime["unlock_history"]), 1)
        self.send(**unlock)
        self.assertNotIn("notify_target", self.hass.bus.async_fire.call_args.args[1])
        self.assertEqual([r["profile_name"] for r in self.runtime["unlock_history"]], ["Nytt namn", "Anna"])

    async def test_expiry_trace_keeps_scheduled_owner_after_slot_reuse(self):
        api = self.app.websocket_api
        message = {"id": 1, "entry_id": self.entry.entry_id, "profile_id": "a", "confirm": True}
        legacy_row = {"event": "cleared", "slot": 11, "at": "2026-01-01T12:00:00+00:00"}
        self.entry.options.update(expiry_diagnostics=[legacy_row], schedules={"a": {"end": "2026-06-01T12:00"}})
        connection = Mock()
        with patch.object(api, "arm_check", return_value=(None, None, 11)):
            api.ws_expiry_arm(self.hass, connection, message)
        self.app.websocket_api.people(self.hass)["a"]["name"] = "Nytt namn"
        tick = self.app.async_track_time_interval.call_args.args[1]
        with patch.object(self.app, "job_due", return_value=True):
            tick(None)
            await asyncio.sleep(0)
        self.send(action="pin_code_deleted", action_user=11)
        self.entry.options["door_access"] = [{"id": "new", "slot": 11}]
        api.ws_expiry_cancel(self.hass, connection, message)
        connection.send_error.assert_not_called()
        old, *trace = self.entry.options["expiry_diagnostics"]
        self.assertEqual(old, legacy_row)
        self.assertEqual([r["event"] for r in trace],
                         ["armed", "due", "dispatch_started", "publish_accepted", "acknowledged", "cleared"])
        self.assertTrue(all(r["profile_name"] == "Anna" and r["slot"] == 11 for r in trace))
        self.assertIsNone(self.entry.options["expiry_job"])

    def test_closing_legacy_expiry_uses_profile_id_only(self):
        for owner, expected in [("a", "Anna"), ("removed", None)]:
            self.entry.options["expiry_job"] = {"state": "armed", "slot": 11, "profile_id": owner}
            self.app.websocket_api.ws_expiry_cancel(self.hass, Mock(), {"id": 1, "entry_id": self.entry.entry_id})
            row = self.entry.options["expiry_diagnostics"][-1]
            self.assertEqual(row["event"], "cancelled")
            self.assertEqual(row.get("profile_name"), expected)

    def test_unknown_slots_and_matching_methods(self):
        for method, slot, expected in (("keypad", 12, None), ("zigbee", 11, None), ("rfid", 11, None),
                                       ("fingerprintsensor", 11, "Bo"), ("keypad", 11, "Anna")):
            self.send(action="unlock", action_source_name=method, action_user=slot,
                      last_unlock_source="keypad", last_unlock_user="11")
            row = self.runtime["unlock_history"][0]
            self.assertEqual(row["profile_name"], expected)
            self.assertEqual("notify_target" in self.hass.bus.async_fire.call_args.args[1], expected == "Anna")

    def test_history_preserves_pin_mapping_at_unlock_and_labels_older_rows_separately(self):
        api = self.app.websocket_api
        self.send(action="unlock", action_source_name="keypad", action_user=12)
        self.send(action="unlock", action_source_name="keypad", action_user=25)
        self.send(action="unlock", action_source_name="rfid", action_user=12)
        self.send(action="unlock", action_source_name="fingerprintsensor", action_user=12)
        history = self.runtime["unlock_history"]
        legacy = {"at":"2026-11-30T22:30:09Z", "lock_id":"huvudentre", "profile_id":None,
                  "profile_name":None, "method":"keypad", "user_slot":12}
        history.append(legacy)
        directory = api.people(self.hass)
        directory["b"]["name"] = "Nytt namn"
        directory["later"] = {"id":"later", "user_id":25, "name":"Senare användare"}
        finger, tag, unassigned, assigned, old = api._status(self.hass, self.entry)["unlock_history"]
        for row in (finger, tag):
            self.assertNotIn("pin_reference", row)
            self.assertNotIn("current_pin_reference", row)
        self.assertIsNone(unassigned["pin_reference"])
        self.assertNotIn("current_pin_reference", unassigned)
        self.assertEqual(assigned["pin_reference"], {"id":"b", "name":"Bo", "source":"door"})
        self.assertEqual(old["current_pin_reference"], {"id":"b", "name":"Nytt namn", "source":"door"})
        self.assertIsNone(old["profile_id"])
        self.assertNotIn("current_pin_reference", legacy)
        self.assertEqual(self.store.async_delay_save.call_args.args[0]()[3]["pin_reference"]["name"], "Bo")

    def test_door_slot_overrides_global_id_and_conflicts_stay_unknown(self):
        unlock = dict(action="unlock", action_source_name="keypad", action_user=11)
        self.entry.options["door_access"] = [{"id":"b", "slot":11}, {"id":"a", "slot":14}]
        self.entry.options["managed_slots"] = {}
        self.send(**unlock)
        self.assertEqual(self.runtime["unlock_history"][0]["pin_reference"]["id"], "b")
        self.entry.options["managed_slots"] = {"11":"a"}
        self.send(action="lock", action_source_name="self")
        self.send(**unlock)
        self.assertIsNone(self.runtime["unlock_history"][0]["pin_reference"])
        self.entry.options["door_access"] = [{"id":"a", "slot":14}]
        self.entry.options["managed_slots"] = {}
        self.send(action="lock", action_source_name="self")
        self.send(**unlock)
        self.assertIsNone(self.runtime["unlock_history"][0]["pin_reference"])
        self.entry.options["empty_slot_notes"] = {"12":{"source":"ack", "profile_id":"b"}}
        self.send(**{**unlock, "action_user":12})
        self.assertIsNone(self.runtime["unlock_history"][0]["pin_reference"])

    async def test_capacity_reload_and_profile_deletion(self):
        for slot in range(1, 206):
            self.send(action="unlock", action_source_name="keypad", action_user=slot)
        snapshot = self.store.async_delay_save.call_args.args[0]()
        self.assertEqual([r["user_slot"] for r in snapshot], list(range(205, 5, -1)))
        self.assertTrue(await self.app.async_unload_entry(self.hass, self.entry))
        self.store.async_save.assert_awaited_once_with(snapshot)
        self.entry.options["door_access"] = []
        self.store.async_load.return_value = json.loads(json.dumps(snapshot))
        await self.setup_entry()
        self.assertEqual(self.runtime["unlock_history"], snapshot)
        self.send(action="unlock", action_source_name="keypad", action_user=11)
        self.assertIsNone(self.runtime["unlock_history"][0]["profile_name"])
        self.assertNotIn("notify_target", self.hass.bus.async_fire.call_args.args[1])
