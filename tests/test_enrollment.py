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
        self.person = {"id": "p", "name": "Johan", "slot": 12}
        self.options = {"profiles": [self.person], "door_access": [{"id":"p", "slot":12}]}

    def test_atomic_reservation_resume_and_method_namespaces(self):
        options, tag = enroll.reserve(self.options, "rfid", self.person, "Nycklar")
        restored = json.loads(json.dumps(options))
        again, resumed = enroll.reserve(restored, "rfid", self.person, "Ny bricka")
        self.assertEqual(tag, resumed)
        self.assertEqual(len(again["rfid_credentials"]), 1)
        options, finger = enroll.reserve(again, "fingerprintsensor", self.person, "Pekfinger")
        self.assertEqual(finger["slot"], tag["slot"])
        _, second = enroll.reserve(options, "rfid", {"id": "other", "slot": 12}, "Annan")
        self.assertNotEqual(tag["slot"], second["slot"])

    def test_release_requires_local_flow_and_verified_rfid_uses_existing_revocation(self):
        options, row = enroll.reserve(self.options, "rfid", self.person, "tag")
        options, _ = enroll.change(options, "rfid", row["id"], "release")
        self.assertFalse(enroll.profile_has_credentials(options, "p"))
        options, replacement = enroll.reserve(options, "rfid", self.person, "tag 2")
        self.assertEqual(replacement["slot"], row["slot"])
        options, _ = enroll.change(options, "rfid", replacement["id"], "ready", 1000)
        options = enroll.observe_unlock(options, unlock(row["slot"]), 1001, expected_lock_id="huvudentre")
        with self.assertRaises(ValueError):
            enroll.change(options, "rfid", replacement["id"], "release")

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

    def test_skip_legacy_and_observed_slots_and_persist_occupied(self):
        options = {**self.options, "rfid_credentials": [{"id": "old", "profile_id": "other",
                                                         "slot": 12, "state": "linked_unverified"}]}
        options = enroll.observe_unlock(options, unlock(1), expected_lock_id="huvudentre")
        options, row = enroll.reserve(options, "rfid", self.person, "Nya nycklar")
        self.assertEqual(row["slot"], 2)
        options, replacement = enroll.change(options, "rfid", row["id"], "occupied")
        self.assertEqual(replacement["slot"], 3)
        self.assertEqual(options["other_credential_slots"]["rfid"], [1, 2])
        self.assertEqual(enroll.held(options, "rfid")[0]["id"], "old")

    def test_full_range_never_wraps_or_uses_master_slot(self):
        for method, limit in enroll.LIMIT.items():
            options = {**self.options, "other_credential_slots": {method: list(range(1, limit))}}
            options, last = enroll.reserve(options, method, self.person, "Sista")
            self.assertEqual(last["slot"], limit)
            options, missing = enroll.change(options, method, last["id"], "occupied")
            self.assertIsNone(missing)
            with self.assertRaises(enroll.NoFreeSlot):
                enroll.reserve(options, method, self.person, "Fullt")
