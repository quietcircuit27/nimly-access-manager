"""Local credential register for physical enrollment at the pilot Code Pro."""
from __future__ import annotations

from time import time
from uuid import uuid4

REGISTER = {"rfid": "rfid_credentials", "fingerprintsensor": "fingerprint_credentials"}
LIMIT = {"rfid": 999, "fingerprintsensor": 199}
PENDING = {"reserved", "awaiting_unlock"}
VERIFICATION_SECONDS = 120


def held(options, method):
    return [r for r in options.get(REGISTER[method], []) if r["state"] != "revoked"]


def profile_has_credentials(options, profile_id):
    return any(row["profile_id"] == profile_id for method in REGISTER for row in held(options, method))


class NoFreeSlot(ValueError):
    pass


def tag_id_for(grant):
    return grant.get("tag_id", grant["id"])


def reserve(options, method, profile, label, *, min_slot=1, tag_id=None):
    """The caller commits before yielding to other websocket handlers."""
    rows = held(options, method)
    is_tag = method == "rfid"
    slot = profile["user_id"] if is_tag else profile["slot"]
    for row in rows:
        if row["profile_id"] != profile["id"]:
            continue
        if tag_id is not None:
            matches_request = tag_id_for(row) == tag_id
        else:
            matches_request = row["state"] in PENDING or row["state"] == "slot_occupied"
        if matches_request:
            if is_tag and row["slot"] != slot:
                raise ValueError(f"Brickan har en äldre registrering på plats {row['slot']:03}. Hantera den på dörren innan du använder plats {slot:03}.")
            return options, row
    used = {r["slot"] for r in rows}
    observed = options.get("other_credential_slots", {}).get(method, [])
    limit = LIMIT[method]
    if is_tag:
        if not min_slot <= slot <= limit:
            raise ValueError(f"RFID-plats {slot:03} ligger utanför låsets användarplatser.")
        if slot in used:
            raise ValueError(f"RFID-plats {slot:03} är redan tilldelad en annan bricka på dörren. Hantera den registreringen först.")
    else:
        used.update(observed)
        if not min_slot <= slot <= limit or slot in used:
            slot = next((i for i in range(min_slot, limit + 1) if i not in used), None)
        if slot is None:
            raise NoFreeSlot("Alla användarplatser för metoden är upptagna.")
    row = {"id": uuid4().hex, "profile_id": profile["id"], "slot": slot, "label": label,
           "state": "slot_occupied" if is_tag and slot in observed else "reserved", "added_at": time()}
    if tag_id is not None:
        row["tag_id"] = tag_id
    key = REGISTER[method]
    return {**options, key: [*options.get(key, []), row]}, row


def change(options, method, credential_id, operation, now=None, *, code_model=False):
    key = REGISTER[method]
    rows = options.get(key, [])
    row = next((r for r in held(options, method) if r["id"] == credential_id), None)
    if not row:
        raise ValueError("Accessen finns inte längre.")
    if operation == "release" or (operation == "cancel" and row["state"] == "slot_occupied"):
        updated = {**row, "state": "revoked"}
    elif operation == "resume" and method == "rfid" and row["state"] == "slot_occupied":
        if any(r["slot"] == row["slot"] and r["id"] != row["id"] for r in held(options, method)):
            raise ValueError("Platsen tillhör en annan registrering på dörren.")
        updated = {**row, "state": "reserved"}
    elif operation == "ready" and row["state"] in PENDING:
        started = time() if now is None else now
        updated = {**row, "state": "awaiting_unlock", "verify_from": started,
                   "verify_until": started + VERIFICATION_SECONDS}
    elif operation == "occupied" and row["state"] == "reserved":
        # Keep a known pre-existing credential out of the allocation pool.
        unavailable = dict(options.get("other_credential_slots", {}))
        unavailable[method] = sorted({*unavailable.get(method, []), row["slot"]})
        options = {**options, "other_credential_slots": unavailable}
        if method == "fingerprintsensor":
            profile = {"id": row["profile_id"], "slot": row["slot"]}
            options = {**options, key: [r for r in rows if r["id"] != credential_id]}
            try:
                return reserve(options, method, profile, row["label"], min_slot=3 if code_model else 1)
            except NoFreeSlot:
                return options, None
        updated = {**row, "state": "slot_occupied"}
    else:
        raise ValueError("Åtgärden kan inte utföras i accessens nuvarande läge.")
    if operation in ("release", "resume") and row["slot"] in options.get("other_credential_slots", {}).get(method, []):
        unavailable = dict(options["other_credential_slots"])
        unavailable[method] = [n for n in unavailable[method] if n != row["slot"]]
        options = {**options, "other_credential_slots": unavailable}
    return {**options, key: [updated if r["id"] == credential_id else r for r in rows]}, updated


def observe_unlock(options, event, now=None, *, expected_lock_id):
    """Called only for live, non-retained actions on the selected door."""
    method, slot = event["method"], event["user_slot"]
    if (event.get("lock_id") != expected_lock_id or event["action"] != "unlock"
            or method not in REGISTER or type(slot) is not int or not 1 <= slot <= LIMIT[method]):
        return None
    matching = [r for r in held(options, method) if r["slot"] == slot]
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
    key = REGISTER[method]
    return {**options, key: [{**r, "state": "verified", "verified_at": now} if r["id"] == row["id"] else r
                             for r in options[key]]}
