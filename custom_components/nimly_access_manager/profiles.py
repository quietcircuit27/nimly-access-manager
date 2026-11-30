"""Pure, read-only profile mapping; never contains PINs or writes to locks."""
from __future__ import annotations


from .enrollment import REGISTER, held


def match_profile(options: dict, slot: int | None) -> dict | None:
    """Return mapping for a physical lock slot, if explicitly configured."""
    if type(slot) is not int or slot < 1:
        return None
    matches = [p for p in options.get("profiles", []) if isinstance(p, dict) and p.get("pin_assigned", True) and p.get("slot") == slot]
    return matches[0] if len(matches) == 1 else None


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
