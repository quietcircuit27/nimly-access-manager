"""Build an event solely from allowlisted current-action fields.

No PIN values, stale last_* fields or raw MQTT messages are propagated.
"""

from __future__ import annotations

from .profiles import pin_slot_reference

VALID_ACTIONS = {"lock", "unlock"}
VALID_METHODS = {"keypad", "rfid", "fingerprintsensor", "unattributed", "zigbee", "self", "unknown"}
HISTORY_LIMIT = 200


def append_unlock(history: list, event: dict, at: str, options: dict, directory: dict) -> list:
    """Keep a snapshot of the identity at the time of each observed unlock."""
    row = {key: event.get(key) for key in ("lock_id", "method", "user_slot", "profile_id", "profile_name")}
    if row["method"] == "keypad" and not row["profile_id"]:
        # A saved null also records that there was no mapping at the time.
        row["pin_reference"] = pin_slot_reference(row["user_slot"], options, directory)
    return [{"at": at, **row}, *history[:HISTORY_LIMIT - 1]]


def is_thumbturn_unlock(model, method):
    # Code Pro reports unattributed events too, but has no inside thumbturn.
    return model == "NimlyCode" and method == "unattributed"


def history_for_display(history, options, directory, model):
    """Resolve the door's unlock method and current PIN references without changing saved rows."""
    rows = []
    for row in history:
        if is_thumbturn_unlock(model, row.get("method")):
            row = {**row, "method": "thumbturn"}
        elif row.get("method") == "keypad" and not row.get("profile_id") and "pin_reference" not in row:
            current = pin_slot_reference(row.get("user_slot"), options, directory)
            if current:
                row = {**row, "current_pin_reference": current}
        rows.append(row)
    return rows


def normalized_event(safe: dict, lock_id: str) -> dict | None:
    """Return the action, or None for ordinary status-only updates."""
    action = safe.get("action")
    if action not in VALID_ACTIONS:
        return None
    method = safe.get("action_source_name", "unknown")
    if method not in VALID_METHODS:
        method = "unknown"
    slot = safe.get("action_user")
    if type(slot) is not int or not 1 <= slot <= 65535:
        slot = None
    # Never attribute unknown/unattributed actions to a person.
    if method in {"unattributed", "unknown", "self", "zigbee"}:
        slot = None
    return {
        "lock_id": lock_id,
        "action": action,
        "method": method,
        "user_slot": slot,
        "person_id": None,
    }
