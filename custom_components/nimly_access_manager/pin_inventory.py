"""Non-secret local PIN inventory hints; no lock state is inferred from a missing ACK."""

from __future__ import annotations

from .slot_allocator import forget_observed_slot


def pin_inventory_state(options: dict, profile: dict) -> str:
    """Confirmed programming, acknowledged clear, manually asserted empty, or unknown."""
    slot = str(profile["slot"])
    identity = profile["id"]
    if options.get("managed_slots", {}).get(slot) == identity:
        return "managed"
    note = options.get("empty_slot_notes", {}).get(slot)
    if isinstance(note, dict) and note.get("profile_id") == identity:
        return "cleared_ack" if note.get("source") == "ack" else "marked_empty"
    return "unknown"


def put_empty_note(options: dict, slot: int, profile_id: str | None, source: str) -> dict:
    """Record provenance. Does not write to the physical lock."""
    if source in ("ack", "manual"):
        options = forget_observed_slot(options, "keypad", slot)
    new = dict(options)
    notes = dict(new.get("empty_slot_notes", {}))
    notes.pop(str(slot), None)
    if profile_id and source in ("ack", "manual"):
        notes[str(slot)] = {"profile_id": profile_id, "source": source}
    new["empty_slot_notes"] = notes
    return new


def drop_empty_note(options: dict, slot: int) -> dict:
    new = dict(options)
    notes = dict(new.get("empty_slot_notes", {}))
    notes.pop(str(slot), None)
    new["empty_slot_notes"] = notes
    return new
