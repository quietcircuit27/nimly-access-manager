"""One-lock, explicitly confirmed pilot PIN commands. Never persist the PIN.

MQTT transmissions necessarily contain the PIN; do not enable verbose MQTT logging.
"""
from __future__ import annotations

import asyncio
import json
from math import ceil
from time import time

from homeassistant.components import mqtt
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import DOMAIN, SIGNAL_UPDATE
from .devices import supports_pin
from .pin_inventory import drop_empty_note, put_empty_note
from .people import PersonError, credential_target, other_door_slots, reserved_person_ids, with_access
from .profile_cleanup import finish_profile_removal
from .slot_allocator import MAX_MANAGED_PIN_SLOT, credential_claims

TIMEOUT_SECONDS = 45
MANUAL_RECONCILE_DELAY_SECONDS = 120


def valid_pin(pin: str, minimum: int = 4, maximum: int = 8) -> bool:
    # Z2M exposes PIN as numeric; leading zero would be discarded by conversion.
    return (
        isinstance(pin, str)
        and pin.isascii()
        and pin.isdecimal()
        and minimum <= len(pin) <= maximum
        and not pin.startswith("0")
    )


def get_runtime(hass, entry):
    return hass.data.get(DOMAIN, {}).get(entry.entry_id)


def validate_target(runtime, slot: int, pin: str | None, kind: str) -> str | None:
    if runtime is None:
        return "not_ready"
    lock = runtime["lock"]
    meta = lock["metadata"]
    if not meta.get("ieee_address") or not supports_pin(meta):
        return "unsupported"
    min_slot = 3 if meta.get("model_id") == "NimlyCode" else 1
    if type(slot) is not int or not min_slot <= slot <= MAX_MANAGED_PIN_SLOT:
        return "invalid_slot"
    count = lock["telemetry"].get("num_pin_users")
    if isinstance(count, int) and count > 0 and slot > count:
        return "invalid_slot"
    if runtime.get("pending") is not None:
        return "busy"
    if runtime.get("blocked_operation") is not None:
        return "manual_verification_required"
    if kind == "delete" and slot not in runtime.get("test_slots", set()):
        return "not_test_slot"
    if kind == "add":
        lo = lock["telemetry"].get("min_pin_length")
        hi = lock["telemetry"].get("max_pin_length")
        lo = lo if type(lo) is int and 1 <= lo <= 16 else 4
        hi = hi if type(hi) is int and lo <= hi <= 16 else 8
        if not valid_pin(pin, lo, hi):
            return "invalid_pin"
    return None


def verification_wait(operation):
    """Whole seconds left before the outcome may be confirmed manually."""
    return max(0, ceil(operation["started_at"] + MANUAL_RECONCILE_DELAY_SECONDS - time()))


def acknowledge(runtime, safe: dict, retained: bool = False) -> tuple[str, int] | None:
    """Match a live lock event, including a late reply during the reconciliation delay."""
    operation = runtime.get("pending") or runtime.get("blocked_operation")
    if not operation or retained or operation.get("manual_only") or not verification_wait(operation):
        return None
    kind, slot = operation["kind"], operation["slot"]
    expected = ("pin_code_added", "pin_code_changed") if kind == "add" else ("pin_code_deleted",)
    if safe.get("action") not in expected or safe.get("action_user") != slot:
        return None
    runtime["pending"] = None
    runtime["blocked_operation"] = None
    runtime["last_ack_profile"] = (operation["profile_id"], slot, kind) if operation.get("profile_id") else None
    runtime["pin_status"] = {"state": "acknowledged", "kind": kind, "slot": slot}
    if kind == "add":
        runtime["test_slots"].add(slot)
    else:
        runtime["test_slots"].discard(slot)
    return kind, slot


async def submit(hass, entry, slot: int, kind: str, pin: str | None = None, profile_id: str | None = None, scheduled: bool = False, legacy_confirmed: bool = False) -> str | None:
    """Return error code or None. Sending is NOT confirmation of lock success."""
    runtime = get_runtime(hass, entry)
    if entry.options.get("rfid_operation"):
        return "rfid_unresolved"
    job = entry.options.get("expiry_job") or {}
    if job.get("state") in ("armed", "submitted", "uncertain"):
        if not (scheduled and job.get("state") == "submitted" and kind == "delete"
                and job.get("slot") == slot and job.get("profile_id") == profile_id):
            return "expiry_armed"
    if job.get("state") == "confirmed":
        return "finish_expiry_first"
    if job.get("state") == "failed_open" and not (kind == "delete" and job.get("slot") == slot and job.get("profile_id") == profile_id):
        return "revoke_failed_expiry_first"
    if runtime and runtime["lock"]["metadata"].get("ieee_address") != entry.data.get("ieee_address"):
        return "unsupported"
    intent = entry.options.get("profile_delete_intent")
    if intent and not (kind == "delete" and profile_id == intent["profile_id"] and slot == intent["slot"]):
        return "deletion_pending"
    options = entry.options
    if profile_id is None and (slot in reserved_person_ids(hass) or any(r["slot"] == slot for r in options.get("door_access", []))):
        return "slot_taken"
    if kind == "add" and (profile_id is None or options.get("managed_slots", {}).get(str(slot)) != profile_id):
        if slot in credential_claims(options):
            return "slot_taken"
        if profile_id is None and slot in other_door_slots(hass, entry)[0]:
            return "slot_taken"
    error = validate_target(runtime, slot, pin, kind)
    if profile_id is not None:
        try:
            profile = credential_target(hass, entry, profile_id, allow_new=kind == "add")
        except PersonError as exc:
            return exc.code
        if profile["slot"] != slot:
            return "profile_mismatch"
        owner = entry.options.get("managed_slots", {}).get(str(slot))
        if owner is not None and owner != profile_id:
            return "different_profile_owns_slot"
        if kind == "delete" and owner != profile_id and not (legacy_confirmed and owner is None):
            return "not_managed_profile"
    if error and not (kind == "delete" and error == "not_test_slot" and profile_id is not None and (entry.options.get("managed_slots", {}).get(str(slot)) == profile_id or (legacy_confirmed and entry.options.get("managed_slots", {}).get(str(slot)) is None))):
        return error
    if profile_id is not None:
        options = with_access(options, profile, pin=True)
    pending = {"kind": kind, "slot": slot, "profile_id": profile_id, "started_at": time()}
    runtime["pending"] = pending
    # Durable non-secret write-ahead marker: a restart must never silently clear an unconfirmed write.
    hass.config_entries.async_update_entry(entry, options={**drop_empty_note(options, slot), "pin_inflight": dict(pending)})
    runtime["pin_status"] = {"state": "awaiting_ack", "kind": kind, "slot": slot}
    async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
    data = {"user": slot, "user_type": "unrestricted", "user_enabled": True,
            "pin_code": int(pin) if kind == "add" else None}
    base = entry.data.get("base_topic", "zigbee2mqtt").strip("/")
    try:
        # Do not log payload; never retain access credentials in Mosquitto.
        await mqtt.async_publish(hass, f"{base}/{runtime['lock']['metadata']['ieee_address']}/set",
                                 json.dumps({"pin_code": data}, ensure_ascii=False),
                                 qos=0, retain=False)
    except Exception:  # Do not include exception text: may contain sensitive MQTT payload.
        if runtime.get("pending") is pending:
            runtime["pending"] = None
            runtime["pin_status"] = {"state": "publish_uncertain", "kind": kind, "slot": slot}
            runtime["blocked_operation"] = dict(entry.options.get("pin_inflight", {}))
            async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
        return "publish_uncertain"
    finally:
        # Release the local reference as soon as MQTT accepted publication.
        data.clear()

    async def timeout():
        await asyncio.sleep(TIMEOUT_SECONDS)
        if runtime.get("pending") is pending:
            runtime["pending"] = None
            runtime["blocked_operation"] = dict(entry.options.get("pin_inflight", {}))
            runtime["pin_status"] = {"state": "uncertain_timeout", "kind": kind, "slot": slot}
            async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")

    task = hass.async_create_task(timeout())
    entry.async_on_unload(task.cancel)
    return None


def resolve_uncertain(hass, entry, *, success: bool) -> str | None:
    """Admin-confirmed physical check; does not issue another command or expose a PIN."""
    runtime = get_runtime(hass, entry)
    if runtime is None:
        return "not_ready"
    blocked = runtime.get("blocked_operation")
    if not blocked or runtime.get("pending") is not None:
        return "nothing_to_resolve"
    if verification_wait(blocked):
        return "cooldown_active"
    slot = blocked["slot"]
    kind = blocked["kind"]
    profile_id = blocked.get("profile_id")
    options = dict(entry.options)
    managed = dict(options.get("managed_slots", {}))
    slots = set(runtime.get("test_slots", set()))
    if success:
        if kind == "add":
            slots.add(slot)
            if profile_id and any(p["id"] == profile_id and p["slot"] == slot for p in options.get("door_access", [])):
                managed[str(slot)] = profile_id
        elif kind == "delete":
            slots.discard(slot)
            if profile_id and managed.get(str(slot)) == profile_id:
                managed.pop(str(slot), None)
    options.pop("pin_inflight", None)
    options["managed_slots"] = managed
    options["test_slots"] = sorted(slots)
    if success and (profile_id or kind == "delete"):
        options = put_empty_note(options, slot, profile_id, "manual" if kind == "delete" else "")
    intent = options.get("profile_delete_intent") or {}
    if kind == "delete" and intent.get("profile_id") == profile_id and intent.get("slot") == slot:
        if success:
            options = finish_profile_removal(options, profile_id, slot)
        else:
            # Keep profile but permit an explicitly initiated retry later.
            options.pop("profile_delete_intent", None)
    hass.config_entries.async_update_entry(entry, options=options)
    runtime["test_slots"] = slots
    runtime["blocked_operation"] = None
    runtime["pin_status"] = {"state": "manually_verified" if success else "manually_not_applied", "kind": kind, "slot": slot}
    async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
    return None
