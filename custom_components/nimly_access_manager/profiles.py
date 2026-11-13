"""Pure, read-only profile mapping; never contains PINs or writes to locks."""
from __future__ import annotations


def match_profile(options: dict, slot: int | None) -> dict | None:
    """Return mapping for a physical lock slot, if explicitly configured."""
    if type(slot) is not int or slot < 1:
        return None
    for profile in options.get("profiles", []):
        if isinstance(profile, dict) and profile.get("slot") == slot:
            return profile
    return None


def with_identity(event: dict, options: dict) -> dict:
    """Attribute PIN and explicitly linked RFID slots without cross-method leakage."""
    updated = dict(event)
    if updated.get("action") != "unlock":
        return updated
    if updated.get("method") == "keypad":
        profile = match_profile(options, updated.get("user_slot"))
    elif updated.get("method") == "rfid":
        links = [r for r in options.get("rfid_credentials", [])
                 if r.get("slot") == updated.get("user_slot") and r.get("state") != "revoked"]
        profile = (next((p for p in options.get("profiles", []) if p.get("id") == links[0].get("profile_id")), None)
                   if len(links) == 1 else None)
    else:
        profile = None
    if profile is not None:
        updated["profile_id"] = profile["id"]
        updated["profile_name"] = profile["name"]
        updated["person_id"] = profile.get("person_entity_id") or None
    return updated


def managed_status(options: dict, profile: dict) -> str:
    """Only a matching confirmed slot/profile pairing means managed."""
    return "PIN bekräftad" if options.get("managed_slots", {}).get(str(profile["slot"])) == profile["id"] else "PIN ej verifierad"
