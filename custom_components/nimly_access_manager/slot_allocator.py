"""Conservative allocation of lock credential slots; no on-lock occupancy discovery."""
from __future__ import annotations

from collections import Counter
from itertools import chain

REGISTER = {"rfid": "rfid_credentials", "fingerprintsensor": "fingerprint_credentials"}
LIMIT = {"rfid": 999, "fingerprintsensor": 199}
MAX_MANAGED_PIN_SLOT = 50
SLOT_RANGES = {
    "family": tuple(range(3, 30)),
    "other": tuple(range(3, 30)),
    "guest": tuple(range(30, 40)),
    "service": tuple(range(40, 50)),
}


def held(options, method):
    return [row for row in options.get(REGISTER[method], []) if row["state"] != "revoked"]


def tag_id_for(grant):
    return grant.get("tag_id", grant["id"])


def pin_slots(options: dict, runtime: dict | None = None) -> set[int]:
    """Include assigned PIN slots and PIN operations awaiting an outcome."""
    occupied = set()
    for p in [*options.get("door_access", []), *options.get("profiles", [])]:
        if isinstance(p, dict) and type(p.get("slot")) is int:
            occupied.add(p["slot"])
    for key in options.get("managed_slots", {}):
        try: occupied.add(int(key))
        except (TypeError, ValueError): pass
    for slot in chain(options.get("test_slots", ()), (runtime or {}).get("test_slots", ())):
        try: occupied.add(int(slot))
        except (TypeError, ValueError): pass
    job = options.get("expiry_job") or {}
    if type(job.get("slot")) is int and job.get("state") not in (None, "confirmed"):
        occupied.add(job["slot"])
    for key in ("pin_inflight", "profile_delete_intent"):
        slot = (options.get(key) or {}).get("slot")
        if type(slot) is int:
            occupied.add(slot)
    if isinstance(runtime, dict):
        for operation in (runtime.get("pending"), runtime.get("blocked_operation")):
            if isinstance(operation, dict) and type(operation.get("slot")) is int:
                occupied.add(operation["slot"])
    return occupied


def credential_claims(options, *, shared_tag=None):
    """Include door registrations, observed occupancy and pending RFID removal."""
    counts = Counter()
    for slots in options.get("other_credential_slots", {}).values():
        counts.update(set(slots))
    for method in REGISTER:
        for row in held(options, method):
            if method == "rfid" and row["state"] != "slot_occupied" and shared_tag == (row["profile_id"], tag_id_for(row)):
                continue
            counts[row["slot"]] += 1
    operation = options.get("rfid_operation") or {}
    if type(operation.get("slot")) is int:
        counts[operation["slot"]] = max(1, counts[operation["slot"]])
    return counts


def slot_claims(options, runtime=None, *, person_ids=(), shared_tag=None):
    """Count a PIN assignment and its directory reservation as one claim."""
    counts = credential_claims(options, shared_tag=shared_tag)
    counts.update(pin_slots(options, runtime) | set(person_ids))
    return counts


class NoFreeSlot(ValueError):
    pass


def next_slot(method, used, *, min_slot=1, preferred=()):
    limit = LIMIT[method]
    start = LIMIT["fingerprintsensor"] + 1 if method == "rfid" else MAX_MANAGED_PIN_SLOT + 1
    candidates = chain(preferred, range(start, limit + 1), range(min_slot, start))
    for slot in candidates:
        if min_slot <= slot <= limit and slot not in used:
            return slot
    raise NoFreeSlot("Alla tillgängliga användarplatser för metoden är upptagna.")


def forget_observed_slot(options, method, slot):
    observed = options.get("other_credential_slots", {})
    if slot not in observed.get(method, []):
        return options
    remaining = [n for n in observed[method] if n != slot]
    return {**options, "other_credential_slots": {**observed, method: remaining}}
