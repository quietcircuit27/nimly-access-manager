"""Conservative allocation of lock credential slots; no on-lock occupancy discovery."""
from __future__ import annotations

SLOT_RANGES = {
    "family": tuple(range(3, 30)),
    "other": tuple(range(3, 30)),
    "guest": tuple(range(30, 40)),
    "service": tuple(range(40, 50)),
}


def occupied_slots(options: dict, runtime: dict | None = None) -> set[int]:
    """Reserve every locally known slot, including unsettled operations."""
    occupied = set()
    for p in [*options.get("door_access", []), *options.get("profiles", [])]:
        if isinstance(p, dict) and type(p.get("slot")) is int:
            occupied.add(p["slot"])
    for key in options.get("managed_slots", {}):
        try: occupied.add(int(key))
        except (TypeError, ValueError): pass
    for slot in options.get("test_slots", []):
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
