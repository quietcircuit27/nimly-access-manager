"""Build an event solely from allowlisted current-action fields.

No PIN values, stale last_* fields or raw MQTT messages are propagated.
"""

from __future__ import annotations

VALID_ACTIONS = {"lock", "unlock"}
VALID_METHODS = {"keypad", "rfid", "fingerprintsensor", "unattributed", "zigbee", "self", "unknown"}
HISTORY_LIMIT = 200


def append_unlock(history: list, event: dict, at: str) -> list:
    """Keep a snapshot of the identity at the time of each observed unlock."""
    row = {key: event.get(key) for key in ("lock_id", "method", "user_slot", "profile_id", "profile_name")}
    return [{"at": at, **row}, *history[:HISTORY_LIMIT - 1]]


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
