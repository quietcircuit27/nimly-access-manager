"""Pure, read-only profile mapping; never contains PINs or writes to locks."""
from __future__ import annotations


from .enrollment import REGISTER, held


def match_profile(options: dict, slot: int | None) -> dict | None:
    """Return mapping for a physical lock slot, if explicitly configured."""
    if type(slot) is not int or slot < 1:
        return None
    matches = [p for p in options.get("profiles", []) if isinstance(p, dict) and p.get("pin_assigned", True) and p.get("slot") == slot]
    return matches[0] if len(matches) == 1 else None


def pin_slot_reference(slot, options, directory):
    """Describe the app's slot mapping for the log, independently of lock receipts."""
    if type(slot) is not int or slot < 1:
        return None
    key = str(slot)
    if key in options.get("empty_slot_notes", {}):
        return None
    refs = options.get("door_access", [])
    assigned = [ref["id"] for ref in refs if ref.get("slot") == slot]
    owner = options.get("managed_slots", {}).get(key)
    if assigned:
        if len(assigned) != 1 or owner not in (None, assigned[0]):
            return None
        person = directory.get(assigned[0])
        source = "door"
    else:
        test_slots = options.get("test_slots", [])
        if owner is not None or slot in test_slots or key in test_slots:
            return None
        candidates = [p for p in directory.values() if p["user_id"] == slot]
        if len(candidates) != 1:
            return None
        person = candidates[0]
        # A different legacy PIN slot on this door takes precedence over the app ID.
        if any(ref["id"] == person["id"] and ref.get("slot") is not None for ref in refs):
            return None
        source = "directory"
    if person is None:
        return None
    return {"id": person["id"], "name": person["name"], "source": source}


def with_identity(event: dict, options: dict) -> dict:
    """Attribute PIN and explicitly linked RFID slots without cross-method leakage."""
    updated = dict(event)
    if updated.get("action") != "unlock":
        return updated
    if updated.get("method") == "keypad":
        profile = match_profile(options, updated.get("user_slot"))
        if profile and options.get("managed_slots", {}).get(str(profile["slot"])) != profile["id"]:
            profile = None
    elif updated.get("method") in REGISTER:
        links = [r for r in held(options, updated["method"]) if r["slot"] == updated["user_slot"]]
        profile = (next((p for p in options.get("profiles", []) if p.get("id") == links[0].get("profile_id")), None)
                   if len(links) == 1 and links[0]["state"] in {"linked_unverified", "verified"} else None)
    else:
        profile = None
    if profile is not None:
        updated["profile_id"] = profile["id"]
        updated["profile_name"] = profile["name"]
        updated["person_id"] = profile.get("person_entity_id") or None
        if profile.get("unlock_notify_target"):
            updated["notify_target"] = profile["unlock_notify_target"]
    return updated


def managed_status(options: dict, profile: dict) -> str:
    """Only a matching confirmed slot/profile pairing means managed."""
    return "PIN bekräftad" if options.get("managed_slots", {}).get(str(profile["slot"])) == profile["id"] else "PIN ej verifierad"
