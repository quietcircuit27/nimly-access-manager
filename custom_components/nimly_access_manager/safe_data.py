"""Explicit allowlist. Never save PIN digits or raw MQTT payloads."""
from __future__ import annotations

NUMERIC = {"battery", "num_pin_users", "min_pin_length", "max_pin_length", "linkquality", "voltage", "auto_relock_time", "action_user"}
STATUS = {"state", "lock_state", "last_unlock_source", "last_lock_source", "last_unlock_user", "last_lock_user", "action_source_name", "action"}
ALLOWED_ACTIONS = {"lock", "unlock", "pin_code_added", "pin_code_deleted"}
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
        if key == "action" and value in ALLOWED_ACTIONS:
            out[key] = value
        elif key.endswith("source") or key == "action_source_name":
            if isinstance(value, str) and value in ALLOWED_SOURCES:
                out[key] = value
        elif key in ("last_unlock_user", "last_lock_user"):
            if isinstance(value, (str, int)) and str(value).isdigit() and len(str(value)) <= 5:
                out[key] = str(value)
        elif key in ("state", "lock_state"):
            if isinstance(value, str) and value.upper() in {"LOCK", "UNLOCK", "LOCKED", "UNLOCKED", "JAMMED", "UNKNOWN"}:
                out[key] = value
    return out

def filter_devices(payload: object, names: set[str]) -> dict[str, dict]:
    if not isinstance(payload, list):
        return {}
    found = {}
    for dev in payload:
        if not isinstance(dev, dict) or dev.get("friendly_name") not in names:
            continue
        definition = dev.get("definition") or {}
        if not isinstance(definition, dict):
            definition = {}
        exposes = definition.get("exposes") or []
        exposed_keys = set()
        def walk(node: object) -> None:
            if isinstance(node, dict):
                prop = node.get("property")
                if isinstance(prop, str) and prop.isidentifier() and len(prop) < 100:
                    exposed_keys.add(prop)
                for child in node.get("features", []):
                    walk(child)
            elif isinstance(node, list):
                for child in node:
                    walk(child)
        walk(exposes)
        found[dev["friendly_name"]] = {
            "model_id": str(dev.get("model_id") or "")[:80],
            "model": str(definition.get("model") or "")[:80],
            "vendor": str(definition.get("vendor") or "")[:80],
            "supported": bool(dev.get("supported", False)),
            "interview_state": str(dev.get("interview_state") or "")[:40],
            "exposes": sorted(exposed_keys),
        }
    return found
