"""Door-specific reservations and verification of physically enrolled credentials."""
from __future__ import annotations

from time import time
from uuid import uuid4

from .slot_allocator import (LIMIT, REGISTER, NoFreeSlot, forget_observed_slot, held, next_slot,
                             pin_slots, slot_claims, tag_id_for)

PENDING = {"reserved", "awaiting_unlock"}
VERIFICATION_SECONDS = 120


def profile_has_credentials(options, profile_id):
    return any(row["profile_id"] == profile_id for method in REGISTER for row in held(options, method))


class SlotConflict(ValueError):
    def __init__(self, slot):
        super().__init__(f"Plats {slot:03} är redan upptagen. Öppna den sparade registreringen och välj en ny plats.")


def reserve(options, method, profile, label, *, min_slot=1, tag_id=None, request_id=None,
            claims=None, other_slots=(), preferred=()):
    """Resume the same request or reserve a free number before showing the keypad guide."""
    if claims is None:
        claims = slot_claims(options, person_ids={profile["slot"], profile.get("user_id", profile["slot"])})
    for row in held(options, method):
        if row["profile_id"] != profile["id"]:
            continue
        if tag_id is not None:
            matches = tag_id_for(row) == tag_id
        elif request_id is not None:
            matches = row.get("request_id") == request_id
        else:
            # Older panels identify an unfinished enrollment by its label.
            matches = (row["state"] in PENDING or row["state"] == "slot_occupied") and row.get("label") == label
        if matches:
            if row["state"] in PENDING and claims[row["slot"]] > 1:
                raise SlotConflict(row["slot"])
            return options, row
    slot = next_slot(method, set(claims) | set(other_slots), min_slot=min_slot, preferred=preferred)
    row = {"id": uuid4().hex, "profile_id": profile["id"], "slot": slot, "label": label,
           "state": "reserved", "added_at": time()}
    if tag_id is not None:
        row["tag_id"] = tag_id
    if request_id is not None:
        row["request_id"] = request_id
    key = REGISTER[method]
    return {**options, key: [*options.get(key, []), row]}, row


def change(options, method, credential_id, operation, now=None, *, min_slot=1, claims=None,
           other_slots=(), preferred=()):
    key = REGISTER[method]
    rows = options.get(key, [])
    row = next((r for r in held(options, method) if r["id"] == credential_id), None)
    if not row:
        raise ValueError("Accessen finns inte längre.")
    if claims is None:
        claims = slot_claims(options)
    slot, state = row["slot"], row["state"]
    if operation == "release" or (operation == "cancel" and state == "slot_occupied"):
        updated = {**row, "state": "revoked"}
        if operation == "release" and state in ("verified", "linked_unverified"):
            options = forget_observed_slot(options, method, slot)
    elif operation == "resume" and method == "rfid" and state == "slot_occupied":
        # Legacy panels can confirm an external RFID slot is now empty.
        observed = slot in options.get("other_credential_slots", {}).get(method, [])
        if claims[slot] > 1 + int(observed) or slot in other_slots:
            raise SlotConflict(slot)
        options = forget_observed_slot(options, method, slot)
        updated = {**row, "state": "reserved"}
    elif operation == "ready" and state in PENDING:
        if claims[slot] > 1:
            raise SlotConflict(slot)
        started = time() if now is None else now
        updated = {**row, "state": "awaiting_unlock", "verify_from": started,
                   "verify_until": started + VERIFICATION_SECONDS}
    elif ((operation == "occupied" and state == "reserved")
          or (operation == "reassign" and (state == "slot_occupied" or (state in PENDING and claims[slot] > 1)))):
        if operation == "occupied":
            observed = dict(options.get("other_credential_slots", {}))
            observed[method] = sorted({*observed.get(method, []), slot})
            options = {**options, "other_credential_slots": observed}
        try:
            new_slot = next_slot(method, set(claims) | set(other_slots), min_slot=min_slot, preferred=preferred)
        except NoFreeSlot:
            if operation == "reassign":
                raise
            updated = {**row, "state": "slot_occupied"}
        else:
            # A stale guide for the old number must never confirm the replacement.
            updated = {**row, "id": uuid4().hex, "slot": new_slot, "state": "reserved", "added_at": time()}
            updated.pop("verify_from", None)
            updated.pop("verify_until", None)
            if method == "rfid":
                updated["tag_id"] = tag_id_for(row)
    else:
        raise ValueError("Åtgärden kan inte utföras i accessens nuvarande läge.")
    return {**options, key: [updated if r["id"] == credential_id else r for r in rows]}, updated


def observe_unlock(options, event, now=None, *, expected_lock_id, person_ids=()):
    """Called only for live, non-retained actions on the selected door."""
    method, slot = event["method"], event["user_slot"]
    limit = 999 if method == "keypad" else LIMIT.get(method, 0)
    if (event.get("lock_id") != expected_lock_id or event["action"] != "unlock"
            or type(slot) is not int or not 1 <= slot <= limit):
        return None
    if method == "keypad" and slot in pin_slots(options):
        return None
    matching = [r for r in held(options, method) if r["slot"] == slot] if method in REGISTER else []
    if not matching:
        unavailable = dict(options.get("other_credential_slots", {}))
        if slot in unavailable.get(method, []):
            return None
        unavailable[method] = sorted([*unavailable.get(method, []), slot])
        return {**options, "other_credential_slots": unavailable}
    if len(matching) != 1:
        return None
    row = matching[0]
    now = time() if now is None else now
    if row["state"] != "awaiting_unlock" or not row["verify_from"] <= now <= row["verify_until"]:
        return None
    if slot_claims(options, person_ids=person_ids)[slot] > 1:
        return None
    key = REGISTER[method]
    return {**options, key: [{**r, "state": "verified", "verified_at": now} if r["id"] == row["id"] else r
                             for r in options[key]]}
