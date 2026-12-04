"""Guarded RFID bindings and one-shot revocation for the selected Code Pro.

No RFID UID is stored, and publishing is NOT treated as a lock acknowledgement.
"""
from __future__ import annotations
import json
from time import time
from uuid import uuid4
from homeassistant.components import mqtt

from .slot_allocator import LIMIT, forget_observed_slot, slot_claims

MIN_VERIFY_SECONDS = 120


def credentials(options):
    return list(options.get("rfid_credentials", []))


def link(options, profile_id, slot, label, *, runtime=None, unavailable=()):
    if type(slot) is not int or not 1 <= slot <= LIMIT["rfid"]:
        return None, "invalid_slot"
    # The administrator has confirmed this existing RFID registration at the door.
    options = forget_observed_slot(options, "rfid", slot)
    if slot in unavailable or slot in slot_claims(options, runtime):
        return None, "slot_already_linked"
    item = {"id": uuid4().hex, "profile_id": profile_id, "slot": slot, "label": label,
            "state": "linked_unverified", "added_at": time()}
    return {**options, "rfid_credentials": [*credentials(options), item]}, None


def can_revoke(hass, entry, runtime, credential_id):
    item = next((r for r in credentials(entry.options) if r["id"] == credential_id), None)
    if item is None or item["state"] == "revoked":
        return None, "not_found"
    if item["state"] not in {"verified", "linked_unverified"}:
        return None, "registration_incomplete"
    if entry.options.get("rfid_operation"):
        return None, "rfid_unresolved"
    if not runtime or runtime.get("pending") or runtime.get("blocked_operation") or runtime.get("expiry_hold"):
        return None, "pin_busy"
    if entry.options.get("pin_inflight") or entry.options.get("profile_delete_intent") or entry.options.get("expiry_job"):
        return None, "other_operation_active"
    return item, None


async def revoke(hass, entry, runtime, credential_id):
    item, error = can_revoke(hass, entry, runtime, credential_id)
    if error:
        return error
    meta = runtime.get("lock", {}).get("metadata", {})
    if (meta.get("model_id") != "NimlyCodePRO" or not meta.get("supported")
            or not meta.get("ieee_address") or meta["ieee_address"] != entry.data.get("ieee_address")
            or not meta.get("door_endpoint")):
        return "unsupported_lock"
    # Durable intent goes to HA config storage before the unacknowledged MQTT publication.
    operation = {"credential_id": item["id"], "slot": item["slot"],
                 "started_at": time(), "state": "dispatching"}
    hass.config_entries.async_update_entry(entry, options={**entry.options, "rfid_operation": operation})
    base = entry.data.get("base_topic", "zigbee2mqtt").strip("/")
    # Address the same lock whose metadata was checked above, on its Door Lock endpoint.
    topic = f"{base}/{meta['ieee_address']}/{meta['door_endpoint']}/set"
    payload = json.dumps({"command": {"cluster": "closuresDoorLock", "command": "clearRfidCode",
                                     "payload": {"userid": item["slot"]}}})
    try:
        await mqtt.async_publish(hass, topic, payload, qos=0, retain=False)
    except Exception:
        # Do not include exception messages (may contain broker credentials or sensitive payloads).
        op = dict(entry.options.get("rfid_operation") or operation)
        if op.get("credential_id") == item["id"]:
            op["state"] = "uncertain"
            hass.config_entries.async_update_entry(entry, options={**entry.options, "rfid_operation": op})
        return "publish_uncertain"
    op = dict(entry.options.get("rfid_operation") or operation)
    if op.get("credential_id") == item["id"]:
        op["state"] = "verify_required"
        hass.config_entries.async_update_entry(entry, options={**entry.options, "rfid_operation": op})
    return None


def resolve(options, success, now=None):
    op = options.get("rfid_operation") or {}
    if not op:
        return None, "no_pending_operation"
    if (now if now is not None else time()) - op.get("started_at", 0) < MIN_VERIFY_SECONDS:
        return None, "wait_two_minutes"
    creds = credentials(options)
    found = any(r["id"] == op.get("credential_id") and r["slot"] == op.get("slot") for r in creds)
    if not found:
        return None, "credential_missing"
    if success:
        creds = [{**r, "state": "revoked", "verified_at": time()} if r["id"] == op["credential_id"] else r for r in creds]
    updated = {**options, "rfid_credentials": creds}
    updated.pop("rfid_operation", None)
    if success:
        updated = forget_observed_slot(updated, "rfid", op["slot"])
    return updated, None
