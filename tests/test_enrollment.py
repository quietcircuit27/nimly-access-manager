"""Physical slot allocation, confirmation, and lifecycle without a live lock."""
import importlib
import json
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import patch

package = ModuleType("enrollment_test")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/nimly_access_manager")]
with patch.dict(sys.modules, {package.__name__: package}):
    enroll = importlib.import_module("enrollment_test.enrollment")
    profiles = importlib.import_module("enrollment_test.profiles")
    cleanup = importlib.import_module("enrollment_test.profile_cleanup")


def unlock(slot, method="rfid", **overrides):
    return {"action": "unlock", "method": method, "lock_id": "huvudentre", "user_slot": slot, **overrides}


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.person = {"id": "p", "name": "Johan", "slot": 12, "user_id": 12}
        self.options = {"profiles": [self.person], "door_access": [{"id":"p", "slot":12}]}

    def test_distinct_slots_in_either_order_and_retry_after_restart(self):
        requests = [("rfid", {"tag_id": "green"}), ("fingerprintsensor", {"request_id": "left"}),
                    ("rfid", {"tag_id": "blue"}), ("fingerprintsensor", {"request_id": "right"})]
        for order in (requests, requests[::-1]):
            with self.subTest(order=order):
                options = self.options
                used = {self.person["user_id"]}
                for method, params in order:
                    options, row = enroll.reserve(options, method, self.person, "Samma namn", **params)
                    self.assertNotIn(row["slot"], used)
                    used.add(row["slot"])
                    restored = json.loads(json.dumps(options))
                    again, resumed = enroll.reserve(restored, method, self.person, "Samma namn", **params)
                    self.assertEqual((again, resumed), (options, row))
                self.assertEqual(used, {12, 51, 52, 200, 201})

    def test_older_client_reopens_its_unfinished_registration(self):
        options, row = enroll.reserve(self.options, "fingerprintsensor", self.person, "Vänster")
        again, resumed = enroll.reserve(options, "fingerprintsensor", self.person, "Vänster")
        self.assertEqual((again, resumed), (options, row))
        _, second = enroll.reserve(again, "fingerprintsensor", self.person, "Höger")
        self.assertNotEqual(second["slot"], row["slot"])

    def test_release_after_manual_removal_frees_only_the_door_slot(self):
        options, row = enroll.reserve(self.options, "rfid", self.person, "tag")
        options, _ = enroll.change(options, "rfid", row["id"], "release")
        self.assertFalse(enroll.profile_has_credentials(options, "p"))
        options, replacement = enroll.reserve(options, "rfid", self.person, "tag 2")
        self.assertEqual(replacement["slot"], row["slot"])
        options, _ = enroll.change(options, "rfid", replacement["id"], "ready", 1000)
        options = enroll.observe_unlock(options, unlock(row["slot"]), 1001, expected_lock_id="huvudentre")
        released, row = enroll.change(options, "rfid", replacement["id"], "release")
        self.assertEqual(row["state"], "revoked")
        self.assertEqual(enroll.held(released, "rfid"), [])

    def test_only_recent_matching_test_unlock_attaches_identity(self):
        method = "fingerprintsensor"
        options, row = enroll.reserve(self.options, method, self.person, "Vänster")
        event = unlock(row["slot"], method)
        self.assertIsNone(enroll.observe_unlock(options, event, expected_lock_id="huvudentre"))
        self.assertNotIn("profile_name", profiles.with_identity(event, options))
        options, _ = enroll.change(options, method, row["id"], "ready", 1000)
        for ev, when in (({**event, "action": "lock"}, 1001), ({**event, "lock_id": "groventre"}, 1001),
                         (unlock(row["slot"]), 1001), (unlock(15, method), 1002),
                         (event, 999), (event, 1121)):
            result = enroll.observe_unlock(options, ev, when, expected_lock_id="huvudentre") or options
            self.assertEqual(result["fingerprint_credentials"][0]["state"], "awaiting_unlock")
        verified = enroll.observe_unlock(options, event, 1100, expected_lock_id="huvudentre")
        self.assertEqual(profiles.with_identity(event, verified)["profile_name"], "Johan")
        intent = {**verified, "profile_delete_intent": {"profile_id": "p", "slot": 12}}
        self.assertEqual(cleanup.finish_profile_removal(intent, "p", 12), intent)
        released, _ = enroll.change(intent, method, row["id"], "release")
        self.assertEqual(cleanup.finish_profile_removal(released, "p", 12)["door_access"], [])

    def test_occupied_registration_replaced_and_old_guide_cannot_confirm_it(self):
        for method in enroll.REGISTER:
            with self.subTest(method=method):
                options, row = enroll.reserve(self.options, method, self.person, "Ny")
                options, replacement = enroll.change(options, method, row["id"], "occupied")
                self.assertEqual(options["other_credential_slots"][method], [row["slot"]])
                self.assertNotEqual(row["id"], replacement["id"])
                self.assertNotEqual(row["slot"], replacement["slot"])
                if method == "rfid":
                    self.assertEqual(enroll.tag_id_for(replacement), row["id"])
                with self.assertRaisesRegex(ValueError, "finns inte"):
                    enroll.change(options, method, row["id"], "ready")
                options, _ = enroll.change(options, method, replacement["id"], "release")
                self.assertEqual(options["other_credential_slots"][method], [row["slot"]])

    def test_unknown_unlocks_and_legacy_pin_slots_reserve_numbers_across_methods(self):
        options = enroll.observe_unlock(self.options, unlock(51, "keypad"), expected_lock_id="huvudentre")
        options = enroll.observe_unlock(options, unlock(52), expected_lock_id="huvudentre")
        options = {**options, "managed_slots": {"53": "other"}, "test_slots": [54],
                   "pin_inflight": {"slot": 55}, "profile_delete_intent": {"slot": 56},
                   "expiry_job": {"slot": 57, "state": "uncertain"}}
        runtime = {"pending": {"slot": 58}, "blocked_operation": {"slot": 59}, "test_slots": {61}}
        claims = enroll.slot_claims(options, runtime, person_ids=[12, 60])
        options, finger = enroll.reserve(options, "fingerprintsensor", self.person, "Vänster", claims=claims)
        self.assertEqual(finger["slot"], 62)

    def test_pending_collision_cannot_be_confirmed_and_can_be_reassigned(self):
        for method, key in enroll.REGISTER.items():
            with self.subTest(method=method):
                legacy = {"id": "old", "profile_id": "p", "slot": 12, "state": "awaiting_unlock",
                          "verify_from": 1000, "verify_until": 1120, "label": "Äldre"}
                options = {**self.options, key: [legacy]}
                with self.assertRaises(enroll.SlotConflict):
                    enroll.reserve(options, method, self.person, "Äldre")
                with self.assertRaises(enroll.SlotConflict):
                    enroll.change(options, method, "old", "ready")
                self.assertIsNone(enroll.observe_unlock(options, unlock(12, method), 1001, expected_lock_id="huvudentre"))
                options, row = enroll.change(options, method, "old", "reassign")
                self.assertNotEqual(row["slot"], 12)
                self.assertEqual(row["state"], "reserved")
                self.assertNotIn("verify_until", row)
                self.assertEqual(options["door_access"], self.options["door_access"])

    def test_pin_first_seen_during_fingerprint_verification_keeps_its_slot(self):
        method = "fingerprintsensor"
        options, finger = enroll.reserve(self.options, method, self.person, "Vänster")
        options, _ = enroll.change(options, method, finger["id"], "ready", 1000)
        slot = finger["slot"]
        options = enroll.observe_unlock(options, unlock(slot, "keypad"), 1001, expected_lock_id="huvudentre")
        self.assertIsNone(enroll.observe_unlock(options, unlock(slot, method), 1002, expected_lock_id="huvudentre"))
        options, replacement = enroll.change(options, method, finger["id"], "reassign")
        self.assertNotEqual(replacement["slot"], slot)
        self.assertEqual(options["other_credential_slots"]["keypad"], [slot])
        self.assertNotIn("profile_id", profiles.with_identity(unlock(slot, method), options))

    def test_full_range_never_wraps_or_uses_master_slot(self):
        method = "fingerprintsensor"
        limit = enroll.LIMIT[method]
        options = {**self.options, "other_credential_slots": {method: list(range(1, limit))}}
        options, last = enroll.reserve(options, method, self.person, "Sista")
        self.assertEqual(last["slot"], limit)
        options, blocked = enroll.change(options, method, last["id"], "occupied")
        self.assertEqual(blocked["state"], "slot_occupied")
        with self.assertRaises(enroll.NoFreeSlot):
            enroll.change(options, method, last["id"], "reassign")
        options, _ = enroll.change(options, method, last["id"], "cancel")
        with self.assertRaises(enroll.NoFreeSlot):
            enroll.reserve(options, method, self.person, "Fullt")
        options = {"other_credential_slots": {"rfid": list(range(4, 1000))}}
        options, tag = enroll.reserve(options, "rfid", self.person, "Sista", min_slot=3)
        self.assertEqual(tag["slot"], 3)
        with self.assertRaises(enroll.NoFreeSlot):
            enroll.reserve(options, "rfid", self.person, "Fullt", tag_id="extra", min_slot=3)
