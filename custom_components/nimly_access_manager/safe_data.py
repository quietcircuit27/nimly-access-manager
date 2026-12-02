"""Explicit allowlist. Never save PIN digits or raw MQTT payloads."""
from __future__ import annotations

NUMERIC = {"battery", "num_pin_users", "min_pin_length", "max_pin_length", "linkquality", "voltage", "auto_relock_time", "action_user"}
STATUS = {"state", "lock_state", "last_unlock_source", "last_lock_source", "last_unlock_user", "last_lock_user", "action_source_name", "action"}
ALLOWED_ACTIONS = {"lock", "unlock", "pin_code_added", "pin_code_changed", "pin_code_deleted"}
ALLOWED_SOURCES = {"zigbee", "keypad", "fingerprintsensor", "rfid", "unattributed", "self", "unknown"}

def filter_state(payload: object) -> dict:
    if not isinstance(payload, dict):
        return {}
    out = {}
    for key in NUMERIC:
        value = payload.get(key)
        if type(value) in (int, float) and 0 <= value <= 1000000:
            out[key] = value
    for key in STATUS:
        value = payload.get(key)
        if key == "action" and isinstance(value, str) and value in ALLOWED_ACTIONS:
            out[key] = value
        elif key.endswith("source") or key == "action_source_name":
            if isinstance(value, str) and value in ALLOWED_SOURCES:
                out[key] = value
        elif key in ("last_unlock_user", "last_lock_user"):
            if isinstance(value, (str, int)) and str(value).isdigit() and len(str(value)) <= 5:
                out[key] = str(value)
        elif key in ("state", "lock_state"):
            if isinstance(value, str) and value.upper() in {"LOCK", "UNLOCK", "LOCKED", "UNLOCKED", "NOT_FULLY_LOCKED", "JAMMED", "UNKNOWN"}:
                out[key] = value
    return out

def exposed_properties(exposes: list) -> list[str]:
    """Collect converter property names, including nested composite features."""
    keys = set()
    for feature in exposes:
        if not isinstance(feature, dict):
            continue
        prop = feature.get("property")
        if isinstance(prop, str) and prop.isidentifier() and len(prop) < 100:
            keys.add(prop)
        children = feature.get("features")
        if isinstance(children, list):
            keys.update(exposed_properties(children))
    return sorted(keys)
