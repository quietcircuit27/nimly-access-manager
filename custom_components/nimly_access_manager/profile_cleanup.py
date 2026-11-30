"""Pure, secret-free profile removal bookkeeping after confirmed PIN revocation."""
from __future__ import annotations


from .enrollment import REGISTER, profile_has_credentials


def finish_profile_removal(options: dict, profile_id: str, slot: int) -> dict:
    """Remove profile data only for a matching durable delete intent.

    This MUST be invoked only by a matching fresh lock ACK or explicit
    administrator physical verification; it never decides the lock result.
    """
    intent = options.get("profile_delete_intent") or {}
    if intent.get("profile_id") != profile_id or intent.get("slot") != slot:
        return dict(options)
    if not any(p.get("id") == profile_id and p.get("slot") == slot for p in options.get("door_access", [])):
        return dict(options)
    if profile_has_credentials(options, profile_id):
        return dict(options)
    return remove_door_access(options, profile_id, slot)


def remove_door_access(options, profile_id, slot):
    """Discard local credential references after the caller has resolved access."""
    new = dict(options)
    new["door_access"] = [p for p in options.get("door_access", []) if p.get("id") != profile_id]
    for key in REGISTER.values():
        if key in options:
            new[key] = [r for r in options[key] if r["profile_id"] != profile_id]
    schedules = dict(options.get("schedules", {}))
    schedules.pop(profile_id, None)
    new["schedules"] = schedules
    managed = dict(options.get("managed_slots", {}))
    if managed.get(str(slot)) == profile_id:
        managed.pop(str(slot), None)
    new["managed_slots"] = managed
    notes = dict(new.get("empty_slot_notes", {}))
    if isinstance(notes.get(str(slot)), dict) and notes[str(slot)].get("profile_id") == profile_id:
        notes.pop(str(slot), None)
    new["empty_slot_notes"] = notes
    external = dict(new.get("external_access", {}))
    external.pop(profile_id, None)
    new["external_access"] = external
    new.pop("profile_delete_intent", None)
    return new
