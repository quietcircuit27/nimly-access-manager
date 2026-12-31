"""Admin-only websocket API for Nimly pilot profiles and controlled PIN operations."""
from __future__ import annotations

from time import time

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .devices import supports_pin, configured_lock, base_topic, discovery_status, lock_name, lock_id, mqtt_device_id, is_mqtt_lock_device
from .door_contact import lock_summary
from .notifications import notification_service
from .events import HISTORY_LIMIT, history_for_display
from .pin_ops import get_runtime, submit, resolve_uncertain, verification_wait
from .slot_allocator import SLOT_RANGES
from .people import (DIRECTORY, PersonError, credential_target, door_profiles, door_slot_claims,
                     import_door_tags, options_for_display, other_door_slots, people, remove_person,
                     remove_tag, reserved_person_ids, save_person, save_tag, with_access)
from .profiles import managed_status
from .profile_cleanup import remove_door_access
from .pin_inventory import pin_inventory_state, put_empty_note
from .schedules import validate_schedule, preview
from .expiry import arm_check, is_locked
from .diagnostics import record
from . import enrollment
from .rfid_ops import credentials, link as link_rfid, revoke as revoke_rfid, resolve as resolve_rfid


def _entry(hass, msg, *, status=False):
    entries = hass.config_entries.async_entries(DOMAIN)
    if "entry_id" in msg:
        entry = next((e for e in entries if e.entry_id == msg["entry_id"]), None)
        return entry if entry and (status or not entry.data.get("discovery_only")) else None
    # Older clients only knew about the original pilot lock.
    legacy = next((e for e in entries if e.data.get("legacy")), None)
    if legacy or not status:
        return legacy
    return next((e for e in entries if not e.data.get("discovery_only")), entries[0] if entries else None)


def _external_access(entry, profile_id: str) -> list[str]:
    """Return locally recorded external lock access; this never queries or controls a lock."""
    raw = entry.options.get("external_access", {}).get(profile_id, [])
    if not isinstance(raw, list):
        return []
    return [lock_id for lock_id in raw if lock_id in entry.data.get("external_locks", {})]


def _status(hass, entry):
    options = options_for_display(hass, entry)
    runtime = get_runtime(hass, entry)
    lock = runtime.get("lock", {}) if runtime else {}
    metadata = lock.get("metadata", {})
    model = metadata.get("model_id") or entry.data.get("model_id")
    telemetry = lock.get("telemetry", {})
    # Hide superseded Connect notes in the view. A name match never grants access.
    configured_names = {lock_name(e).casefold() for e in hass.config_entries.async_entries(DOMAIN)
                        if not e.data.get("discovery_only") and base_topic(e) == base_topic(entry)}
    external = {key: door for key, door in entry.data.get("external_locks", {}).items()
                if door["name"].casefold() not in configured_names}
    claims = door_slot_claims(hass, entry)

    def credential_status(row):
        return {**row, "slot_conflict": row["state"] in enrollment.PENDING and claims[row["slot"]] > 1}

    return {
        "lock_name": lock_name(entry) if not entry.data.get("discovery_only") else "",
        "lock_id": lock_id(entry) if not entry.data.get("discovery_only") else None,
        "mqtt_device_id": mqtt_device_id(hass, entry),
        "mqtt_link_device_id": entry.options.get("mqtt_link_device_id"),
        "discovery_only": bool(entry.data.get("discovery_only")),
        "present": entry.data.get("ieee_address") in (runtime or {}).get("inventory", {}),
        **discovery_status(hass, entry),
        "entry_id": entry.entry_id,
        "unlock_history": history_for_display(runtime["unlock_history"], entry.options, people(hass), model)
                          if runtime and "unlock_history" in runtime else None,
        "history_limit": HISTORY_LIMIT,
        "locks": [
            {
                "id": lock_id(entry),
                "name": lock_name(entry),
                "management": "managed",
                "provider": "Zigbee2MQTT",
                "controllable": supports_pin(metadata),
                "model": model,
                "battery": telemetry.get("battery"),
                "linkquality": telemetry.get("linkquality"),
                "lock_state": telemetry.get("lock_state"),
            },
            *external.values(),
        ] if not entry.data.get("discovery_only") else [],
        "model": model,
        "supported": bool(metadata.get("supported")),
        "supports_pin": supports_pin(metadata),
        "battery": telemetry.get("battery"),
        "linkquality": telemetry.get("linkquality"),
        "lock_state": telemetry.get("lock_state"),
        "lock_summary": lock_summary(telemetry),
        "door_contact": entry.options.get("door_contact", {}),
        "thumbturn_notify_target": entry.options.get("thumbturn_notify_target", "") if model == "NimlyCode" else None,
        "pin_status": runtime.get("pin_status", {"state":"unavailable"}) if runtime else {"state":"unavailable"},
        "last_rfid_event": runtime.get("last_rfid_event") if runtime else None,
        "rfid_operation": entry.options.get("rfid_operation"),
        "pin_blocked": bool(runtime and (runtime.get("blocked_operation") or runtime.get("expiry_hold"))),
        "pin_verify_wait": verification_wait(runtime["blocked_operation"]) if runtime and runtime.get("blocked_operation") else None,
        "expiry_job": entry.options.get("expiry_job"),
        "profile_delete_intent": entry.options.get("profile_delete_intent"),
        "expiry_diagnostics": entry.options.get("expiry_diagnostics", []),
        "slot_ranges": {category: [min(slots), max(slots)] for category, slots in SLOT_RANGES.items()},
        "profiles": [{**p, "external_access": [key for key in _external_access(entry, p["id"]) if key in external],
                      "fingerprints": [credential_status(r) for r in enrollment.held(entry.options, "fingerprintsensor") if r["profile_id"] == p["id"]],
                      "rfid_tags": [credential_status(r) for r in credentials(entry.options) if r.get("profile_id") == p["id"]],
                      "schedule": entry.options.get("schedules", {}).get(p["id"], {"mode":"permanent"}),
                      "schedule_preview": preview(entry.options.get("schedules", {}).get(p["id"])),
                      "pin_status": managed_status(entry.options, p),
                      "pin_inventory_state": pin_inventory_state(entry.options, p),
                      "managed": entry.options.get("managed_slots", {}).get(str(p["slot"])) == p["id"],
                      "expiry_eligibility": arm_check(options, p["id"])[0]}
                     for p in options["profiles"]],
    }


@callback
@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "nimly_access_manager/status", vol.Optional("entry_id"): str, vol.Optional("overview"): bool})
def ws_status(hass, connection, msg):
    entry = _entry(hass, msg, status=True)
    if not entry:
        if msg.get("overview") and "entry_id" not in msg:
            connection.send_result(msg["id"], {"discovery_only": True, "people": list(people(hass).values()),
                                               "doors": [], "available_devices": [], "inventory_received": False})
            return
        connection.send_error(msg["id"], "not_found", "Nimly integration not configured")
        return
    result = _status(hass, entry)
    if msg.get("overview"):
        doors = []
        available = {}
        inventory_received = False
        for other in hass.config_entries.async_entries(DOMAIN):
            status = result if other.entry_id == entry.entry_id else _status(hass, other)
            if not other.data.get("discovery_only"):
                doors.append(dict(status))
            inventory_received |= status["inventory_received"]
            for device in status["available_devices"]:
                available[(base_topic(other), device["ieee_address"])] = {**device, "source_entry_id": other.entry_id}
        result.update(people=list(people(hass).values()), doors=doors, available_devices=list(available.values()), inventory_received=inventory_received)
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "nimly_access_manager/device_add",
    vol.Required("entry_id"): str,
    vol.Required("ieee_address"): str,
})
@websocket_api.async_response
async def ws_device_add(hass, connection, msg):
    source = _entry(hass, msg, status=True)
    state = get_runtime(hass, source) if source else None
    device = (state or {}).get("inventory", {}).get(msg["ieee_address"])
    if device is None:
        connection.send_error(msg["id"], "device_unavailable", "Låset finns inte i den aktuella MQTT-listan.")
        return
    entries = hass.config_entries.async_entries(DOMAIN)
    existing = configured_lock(entries, base_topic(source), device)
    if existing:
        connection.send_result(msg["id"], {"entry_id": existing.entry_id})
        return
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "import"}, data={
        "entry_id": source.entry_id, "ieee_address": device["ieee_address"]})
    added = configured_lock(hass.config_entries.async_entries(DOMAIN), base_topic(source), device)
    if not added:
        connection.send_error(msg["id"], result.get("reason", "not_added"), "Låset kunde inte läggas till. Uppdatera listan.")
        return
    connection.send_result(msg["id"], {"entry_id": added.entry_id})


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "nimly_access_manager/profile_save",
    vol.Optional("profile_id"): str,
    vol.Required("name"): vol.All(str, vol.Length(min=1, max=60)),
    vol.Required("category"): vol.In(["family", "guest", "service"]),
    vol.Optional("person_entity_id", default=""): str,
})
@websocket_api.async_response
async def ws_profile_save(hass, connection, msg):
    name = msg["name"].strip()
    if not name:
        connection.send_error(msg["id"], "invalid_name", "Name is empty")
        return
    person = msg.get("person_entity_id", "").strip()
    if person and (not person.startswith("person.") or hass.states.get(person) is None):
        connection.send_error(msg["id"], "invalid_person", "Unknown Home Assistant person")
        return
    try:
        row = await save_person(hass, {"name": name, "category": msg["category"], "person_entity_id": person or None},
                                msg.get("profile_id"))
    except PersonError as exc:
        connection.send_error(msg["id"], exc.code, str(exc))
        return
    connection.send_result(msg["id"], {"profile_id": row["id"], "user_id": row["user_id"]})


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "nimly_access_manager/person_remove",
    vol.Required("profile_id"): str,
    vol.Required("confirm"): vol.Equal(True),
})
@websocket_api.async_response
async def ws_person_remove(hass, connection, msg):
    try:
        await remove_person(hass, msg["profile_id"])
    except PersonError as exc:
        connection.send_error(msg["id"], exc.code, str(exc))
        return
    connection.send_result(msg["id"])


@callback
@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "nimly_access_manager/door_contact",
    vol.Required("entry_id"): str,
    vol.Required("entity_id"): str,
    vol.Optional("mqtt_link_device_id"): str,
    vol.Optional("thumbturn_notify_target"): str,
    vol.Required("target"): str,
    vol.Required("delay_minutes"): vol.All(int, vol.Range(min=1, max=1440)),
})
def ws_door_contact(hass, connection, msg):
    entry = _entry(hass, msg)
    runtime = get_runtime(hass, entry) if entry else None
    if not runtime or "door_reminder" not in runtime:
        connection.send_error(msg["id"], "not_found", "Dörren är inte tillgänglig.")
        return
    old = entry.options.get("door_contact", {})
    entity_id, target = msg["entity_id"], msg["target"]
    if entity_id and entity_id != old.get("entity_id"):
        sensor = hass.states.get(entity_id)
        if (not entity_id.startswith("binary_sensor.") or sensor is None
                or sensor.attributes.get("device_class") not in (None, "door", "garage_door", "opening", "window")):
            connection.send_error(msg["id"], "invalid_sensor", "Välj en dörrkontakt som finns i Home Assistant.")
            return
    if target and (not entity_id or not notification_service(hass, target)):
        connection.send_error(msg["id"], "invalid_target", "Välj en dörrkontakt och en tillgänglig notismottagare.")
        return
    config = {"entity_id": entity_id, "target": target, "delay_minutes": msg["delay_minutes"]} if entity_id else {}
    options = dict(entry.options)
    if "thumbturn_notify_target" in msg:
        recipient = msg["thumbturn_notify_target"]
        if recipient:
            if entry.data.get("model_id") != "NimlyCode":
                connection.send_error(msg["id"], "unsupported", "Notis för vredet kräver Nimly Code.")
                return
            if recipient != options.get("thumbturn_notify_target") and not notification_service(hass, recipient):
                connection.send_error(msg["id"], "invalid_target", "Välj en tillgänglig notismottagare för vredet.")
                return
            options["thumbturn_notify_target"] = recipient
        else:
            options.pop("thumbturn_notify_target", None)
    if "mqtt_link_device_id" in msg and msg["mqtt_link_device_id"] != options.get("mqtt_link_device_id", ""):
        device_id = msg["mqtt_link_device_id"]
        if device_id and not is_mqtt_lock_device(hass, device_id):
            connection.send_error(msg["id"], "invalid_device", "Välj en MQTT-enhet med ett registrerat lås.")
            return
        if device_id:
            options["mqtt_link_device_id"] = device_id
        else:
            options.pop("mqtt_link_device_id", None)
    if config:
        options["door_contact"] = config
    else:
        options.pop("door_contact", None)
    if options != entry.options:
        hass.config_entries.async_update_entry(entry, options=options)
    if old != config:
        runtime["door_reminder"].configure()
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/unlock_notifications",
    vol.Required("profile_id"): str,
    vol.Required("target"): str,
})
@websocket_api.async_response
async def ws_unlock_notifications(hass, connection, msg):
    target = msg["target"]
    if target and not notification_service(hass, target):
        connection.send_error(msg["id"], "invalid_target", "Notismottagaren är inte tillgänglig i Home Assistant.")
        return
    try:
        await save_person(hass, {"unlock_notify_target": target}, msg["profile_id"])
    except PersonError as exc:
        connection.send_error(msg["id"], exc.code, str(exc))
        return
    connection.send_result(msg["id"])



@callback
@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/profile_mark_empty",
    vol.Required("profile_id"): str,
    vol.Required("confirm_physical_check"): vol.Equal(True),
})
def ws_profile_mark_empty(hass, connection, msg):
    """Annotate an unknown legacy PIN slot; never send a lock command."""
    entry = _entry(hass, msg)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Not configured")
        return
    profile = next((p for p in door_profiles(hass, entry) if p["id"] == msg["profile_id"]), None)
    if profile is None:
        connection.send_error(msg["id"], "not_found", "Profile not found")
        return
    runtime = get_runtime(hass, entry)
    if (not runtime or runtime.get("pending") or runtime.get("blocked_operation")
            or runtime.get("expiry_hold") or entry.options.get("pin_inflight")
            or entry.options.get("profile_delete_intent") or entry.options.get("expiry_job")):
        connection.send_error(msg["id"], "operation_active", "Resolve PIN and expiry operations first")
        return
    slot = profile["slot"]
    owner = entry.options.get("managed_slots", {}).get(str(slot))
    if owner is not None:
        connection.send_error(msg["id"], "managed_slot", "Use lock revocation for a managed PIN")
        return
    hass.config_entries.async_update_entry(
        entry,
        options=put_empty_note(entry.options, slot, profile["id"], "manual"),
    )
    connection.send_result(msg["id"], {"marked": True, "lock_command_sent": False})

@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/profile_delete",
    vol.Required("profile_id"): str,
    vol.Required("confirm"): vol.Equal(True),
    vol.Required("confirm_slot_owner"): vol.Equal(True),
})
@websocket_api.async_response
async def ws_profile_delete(hass, connection, msg):
    """Request PIN revocation first; retain profile until matching ACK or manual check."""
    entry = _entry(hass, msg)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Not configured")
        return
    profile = next((p for p in door_profiles(hass, entry) if p["id"] == msg["profile_id"]), None)
    if not profile:
        connection.send_error(msg["id"], "not_found", "Profile not found")
        return
    if entry.options.get("profile_delete_intent"):
        connection.send_error(msg["id"], "deletion_pending", "Finish previous profile deletion")
        return
    if entry.options.get("rfid_operation") or enrollment.profile_has_credentials(entry.options, profile["id"]):
        connection.send_error(msg["id"], "rfid_still_linked", "Slutför eller avsluta personens brickor och fingeravtryck före borttagning.")
        return
    if entry.options.get("expiry_job"):
        connection.send_error(msg["id"], "expiry_close_first", "Finish/close expiry before deleting profiles")
        return
    runtime = get_runtime(hass, entry)
    if not runtime or runtime.get("pending") or runtime.get("blocked_operation") or runtime.get("expiry_hold"):
        connection.send_error(msg["id"], "pin_busy", "Resolve PIN operation first")
        return
    slot = profile["slot"]
    owner = entry.options.get("managed_slots", {}).get(str(slot))
    if not profile["pin_assigned"] or (owner is None and pin_inventory_state(entry.options, profile) in ("marked_empty", "cleared_ack")):
        hass.config_entries.async_update_entry(entry, options=remove_door_access(entry.options, profile["id"], slot))
        connection.send_result(msg["id"], {"submitted": False, "awaiting_ack": False})
        return
    if owner is not None and owner != profile["id"]:
        connection.send_error(msg["id"], "slot_owned_by_other", "Slot is owned by another profile")
        return
    # Durable intent is stored BEFORE publish. Losing connection cannot silently
    # remove the profile while a live credential may still exist.
    intent = {"profile_id": profile["id"], "slot": slot, "requested_at": time()}
    hass.config_entries.async_update_entry(entry, options={**entry.options, "profile_delete_intent": intent})
    try:
        error = await submit(hass, entry, slot, "delete", profile_id=profile["id"], legacy_confirmed=(owner is None))
    except Exception:
        # Command may have been published: never clear the intent on unexpected errors.
        connection.send_error(msg["id"], "uncertain", "PIN removal uncertain. Profile kept; inspect PIN operation")
        return
    if error:
        # If publish was uncertain, leave marker so physical verification can reconcile.
        if error != "publish_uncertain":
            options = dict(entry.options)
            if options.get("profile_delete_intent") == intent:
                options.pop("profile_delete_intent", None)
                hass.config_entries.async_update_entry(entry, options=options)
        connection.send_error(msg["id"], error, "Profile kept; PIN removal not confirmed: " + error)
        return
    connection.send_result(msg["id"], {"submitted": True, "awaiting_ack": True, "profile_deleted": False})


@callback
@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/profile_delete_cancel",
    vol.Required("confirm"): vol.Equal(True),
})
def ws_profile_delete_cancel(hass, connection, msg):
    entry = _entry(hass, msg)
    if not entry or not entry.options.get("profile_delete_intent"):
        connection.send_error(msg["id"], "not_pending", "No pending profile removal")
        return
    runtime = get_runtime(hass, entry)
    if (not runtime or runtime.get("pending") or runtime.get("blocked_operation")
            or runtime.get("expiry_hold") or entry.options.get("pin_inflight")):
        connection.send_error(msg["id"], "pin_busy", "Resolve/verify the PIN operation before cancelling request")
        return
    opts = dict(entry.options)
    opts.pop("profile_delete_intent", None)
    hass.config_entries.async_update_entry(entry, options=opts)
    connection.send_result(msg["id"], {"cancelled": True, "profile_preserved": True})


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/pin_submit",
    vol.Required("profile_id"): str,
    vol.Required("operation"): vol.In(["add", "delete"]),
    vol.Optional("pin"): str,
    vol.Required("confirm"): vol.Equal(True),
    vol.Optional("confirm_legacy_slot", default=False): bool,
})
@websocket_api.async_response
async def ws_pin_submit(hass, connection, msg):
    entry = _entry(hass, msg)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Not configured")
        return
    try:
        p = credential_target(hass, entry, msg["profile_id"], allow_new=msg["operation"] == "add")
    except PersonError as exc:
        connection.send_error(msg["id"], exc.code, str(exc))
        return
    if entry.options.get("rfid_operation"):
        connection.send_error(msg["id"], "rfid_unresolved", "Verify RFID operation first")
        return
    job = entry.options.get("expiry_job") or {}
    if is_locked(job):
        connection.send_error(msg["id"], "expiry_armed", "A timed expiry is armed or unresolved; do not change PINs")
        return
    if job.get("state") == "confirmed":
        connection.send_error(msg["id"], "expiry_close_first", "Close the confirmed expiry before creating more codes")
        return
    if job.get("state") == "failed_open" and not (msg["operation"] == "delete" and p["id"] == job.get("profile_id") and p["slot"] == job.get("slot")):
        connection.send_error(msg["id"], "expiry_revoke_first", "Revoke failed expiry code first")
        return
    if entry.options.get("profile_delete_intent"):
        connection.send_error(msg["id"], "deletion_pending", "Profile removal in progress")
        return
    owner = entry.options.get("managed_slots", {}).get(str(p["slot"]))
    if msg["operation"] == "delete" and owner != p["id"]:
        if owner is not None:
            connection.send_error(msg["id"], "slot_owned_by_other", "Wrong profile for slot")
            return
        if msg.get("confirm_legacy_slot") is not True:
            connection.send_error(msg["id"], "confirm_legacy_required", "Confirm legacy PIN slot belongs to this profile")
            return
    # No PIN, even in exception messages, is echoed back to browser or logger.
    error = await submit(hass, entry, p["slot"], msg["operation"], msg.get("pin"), profile_id=p["id"], legacy_confirmed=(msg["operation"] == "delete" and owner is None and msg.get("confirm_legacy_slot") is True))
    if error:
        connection.send_error(msg["id"], error, "PIN operation not submitted: " + error)
        return
    connection.send_result(msg["id"], {"submitted": True, "status": "awaiting_ack"})


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/pin_resolve",
    vol.Required("success"): bool,
    vol.Required("confirm"): vol.Equal(True),
})
@websocket_api.async_response
async def ws_pin_resolve(hass, connection, msg):
    entry = _entry(hass, msg)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Not configured")
        return
    result = resolve_uncertain(hass, entry, success=msg["success"])
    if result:
        if result == "cooldown_active":
            remaining = verification_wait(get_runtime(hass, entry)["blocked_operation"])
            message = f"Väntar fortfarande på låsets kvittens. Manuell kontroll blir tillgänglig om {remaining} s."
        elif result == "nothing_to_resolve":
            message = "Ingen PIN-ändring väntar på manuell kontroll. Uppdatera panelen för att se aktuell status."
        else:
            message = "Låset är inte tillgängligt i Nimly Access just nu."
        connection.send_error(msg["id"], result, message)
        return
    job = dict(entry.options.get("expiry_job") or {})
    if job.get("state") == "uncertain":
        job["state"] = "confirmed" if msg["success"] else "failed_open"
        hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": job})
        runtime = get_runtime(hass, entry)
        if runtime:
            runtime["expiry_hold"] = False
    connection.send_result(msg["id"], {"resolved": True})


@callback
@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/schedule_save",
    vol.Required("profile_id"): str,
    vol.Required("schedule"): dict,
})
def ws_schedule_save(hass, connection, msg):
    entry = _entry(hass, msg)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Not configured")
        return
    if not any(p["id"] == msg["profile_id"] for p in door_profiles(hass, entry)):
        connection.send_error(msg["id"], "not_found", "Profile not found")
        return
    try:
        schedule = validate_schedule(msg["schedule"])
    except ValueError as exc:
        connection.send_error(msg["id"], "invalid_schedule", str(exc))
        return
    job = entry.options.get("expiry_job") or {}
    if is_locked(job) and job.get("profile_id") == msg["profile_id"]:
        connection.send_error(msg["id"], "expiry_armed", "Resolve the expiry before editing this schedule")
        return
    schedules = dict(entry.options.get("schedules", {}))
    schedules[msg["profile_id"]] = schedule
    hass.config_entries.async_update_entry(entry, options={**entry.options, "schedules": schedules})
    connection.send_result(msg["id"], {"saved":True, "enforced":False})



@callback
@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/expiry_arm",
    vol.Required("profile_id"): str,
    vol.Required("confirm"): vol.Equal(True),
})
def ws_expiry_arm(hass, connection, msg):
    entry = _entry(hass, msg)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Not configured")
        return
    runtime = get_runtime(hass, entry)
    if not runtime or runtime.get("pending") or runtime.get("blocked_operation") or runtime.get("expiry_hold"):
        connection.send_error(msg["id"], "pin_busy", "Resolve pending PIN operation first")
        return
    meta = runtime.get("lock", {}).get("metadata", {})
    if not supports_pin(meta):
        connection.send_error(msg["id"], "unsupported", "Låsets PIN-stöd kunde inte verifieras.")
        return
    error, end, slot = arm_check(options_for_display(hass, entry), msg["profile_id"])
    if error:
        connection.send_error(msg["id"], error, "Cannot arm: " + error)
        return
    profile_id = msg["profile_id"]
    job = {"profile_id": profile_id, "profile_name": people(hass)[profile_id]["name"],
           "slot": slot, "end": entry.options["schedules"][profile_id]["end"], "state": "armed"}
    hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": job})
    record(hass, entry, "armed", job=job)
    connection.send_result(msg["id"], {"armed": True, "end": job["end"]})


@callback
@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/expiry_cancel",
    vol.Required("confirm"): vol.Equal(True),
})
def ws_expiry_cancel(hass, connection, msg):
    entry = _entry(hass, msg)
    job = dict(entry.options.get("expiry_job") or {}) if entry else {}
    if job.get("state") not in ("armed", "confirmed", "failed_open"):
        connection.send_error(msg["id"], "not_cancellable", "An expiry is being processed or is unresolved")
        return
    if job["state"] == "failed_open" and entry.options.get("managed_slots", {}).get(str(job["slot"])) == job["profile_id"]:
        connection.send_error(msg["id"], "still_active", "Revoke and verify the PIN before clearing this warning")
        return
    hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": None})
    record(hass, entry, "cancelled" if job.get("state") == "armed" else "cleared", job=job)
    connection.send_result(msg["id"], {"cleared": True})


@callback
@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/expiry_reconcile",
    vol.Required("success"): bool,
    vol.Required("confirm"): vol.Equal(True),
})
def ws_expiry_reconcile(hass, connection, msg):
    entry = _entry(hass, msg)
    job = dict(entry.options.get("expiry_job") or {}) if entry else {}
    runtime = get_runtime(hass, entry) if entry else None
    if not runtime or job.get("state") != "uncertain" or runtime.get("pending"):
        connection.send_error(msg["id"], "not_uncertain", "No unresolved expiry")
        return
    if time() - job.get("issued_at", time()) < 120:
        connection.send_error(msg["id"], "cooldown", "Wait at least 2 minutes")
        return
    if runtime.get("blocked_operation"):
        error = resolve_uncertain(hass, entry, success=msg["success"])
        if error:
            connection.send_error(msg["id"], error, error)
            return
    elif msg["success"]:
        # Explicit physical verification is required. No PIN is stored or published.
        options = dict(entry.options)
        managed = dict(options.get("managed_slots", {}))
        if managed.get(str(job["slot"])) == job["profile_id"]:
            managed.pop(str(job["slot"]), None)
        options["managed_slots"] = managed
        options = put_empty_note(options, job["slot"], job.get("profile_id"), "manual")
        options["test_slots"] = [x for x in options.get("test_slots", []) if x != job["slot"]]
        hass.config_entries.async_update_entry(entry, options=options)
        runtime["test_slots"].discard(job["slot"])
    job["state"] = "confirmed" if msg["success"] else "failed_open"
    hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": job})
    record(hass, entry, "manual_checked_revoked" if msg["success"] else "manual_checked_active", job=job)
    runtime["expiry_hold"] = False
    connection.send_result(msg["id"], {"resolved": True, "state": job["state"]})


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "nimly_access_manager/tag_create",
    vol.Required("profile_id"): str,
    vol.Required("tag_id"): vol.All(str, vol.Match(r"^[0-9a-f]{32}$")),
    vol.Required("label"): vol.All(str, str.strip, vol.Length(min=1, max=60)),
})
@websocket_api.async_response
async def ws_tag_create(hass, connection, msg):
    try:
        tag = await save_tag(hass, msg["profile_id"], msg["tag_id"], msg["label"])
    except PersonError as exc:
        connection.send_error(msg["id"], exc.code, str(exc))
        return
    connection.send_result(msg["id"], tag)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "nimly_access_manager/tag_remove",
    vol.Required("profile_id"): str,
    vol.Required("tag_id"): str,
})
@websocket_api.async_response
async def ws_tag_remove(hass, connection, msg):
    try:
        await remove_tag(hass, msg["profile_id"], msg["tag_id"])
    except PersonError as exc:
        connection.send_error(msg["id"], exc.code, str(exc))
        return
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/enroll",
    vol.Required("method"): vol.In(list(enrollment.REGISTER)),
    vol.Required("profile_id"): str,
    vol.Optional("label"): vol.All(str, str.strip, vol.Length(min=1, max=60)),
    vol.Optional("tag_id"): str,
    vol.Optional("request_id"): vol.All(str, vol.Match(r"^[0-9a-f]{32}$")),
})
@websocket_api.async_response
async def ws_enroll(hass, connection, msg):
    async with hass.data[DIRECTORY]["lock"]:
        entry = _entry(hass, msg)
        try:
            profile = credential_target(hass, entry, msg["profile_id"], physical=True)
        except PersonError as exc:
            connection.send_error(msg["id"], exc.code, str(exc))
            return
        runtime = get_runtime(hass, entry) or {}
        metadata = runtime.get("lock", {}).get("metadata", {})
        model = metadata.get("model_id")
        if (not metadata.get("supported") or model not in ("NimlyCodePRO", "NimlyCode")
                or (msg["method"] == "fingerprintsensor" and model != "NimlyCodePRO")):
            connection.send_error(msg["id"], "unsupported_lock", "Låset saknar stöd för den valda metoden.")
            return
        if entry.options.get("profile_delete_intent") or entry.options.get("rfid_operation"):
            connection.send_error(msg["id"], "operation_active", "Slutför pågående borttagning först.")
            return
        tag_id = msg.get("tag_id")
        label = msg.get("label")
        if tag_id is not None:
            tag = next((t for t in profile.get("tags", []) if t["id"] == tag_id), None)
            if msg["method"] != "rfid" or tag is None:
                connection.send_error(msg["id"], "unknown_tag", "Välj en bricka som tillhör användaren.")
                return
            label = tag["label"]
        if not label:
            connection.send_error(msg["id"], "missing_label", "Ange ett namn.")
            return
        shared_tag = (profile["id"], tag_id) if tag_id is not None else None
        other_slots, preferred = other_door_slots(hass, entry, shared_tag)
        try:
            options, row = enrollment.reserve(with_access(entry.options, profile), msg["method"], profile, label,
                                              min_slot=3 if model == "NimlyCode" else 1, tag_id=tag_id,
                                              request_id=msg.get("request_id"), claims=door_slot_claims(hass, entry),
                                              other_slots=other_slots, preferred=preferred)
        except enrollment.SlotConflict as exc:
            connection.send_error(msg["id"], "slot_conflict", str(exc))
            return
        except enrollment.NoFreeSlot as exc:
            connection.send_error(msg["id"], "no_free_slot", str(exc))
            return
        hass.config_entries.async_update_entry(entry, options=options)
        if msg["method"] == "rfid" and tag_id is None:
            await import_door_tags(hass, entry)
        connection.send_result(msg["id"], row)


@callback
@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/enrollment_change",
    vol.Required("method"): vol.In(list(enrollment.REGISTER)),
    vol.Required("credential_id"): str,
    vol.Required("operation"): vol.In(["ready", "release", "occupied", "reassign", "resume", "cancel"]),
    vol.Optional("confirm_slot_empty"): vol.Equal(True),
})
def ws_enrollment_change(hass, connection, msg):
    entry = _entry(hass, msg)
    if not entry or entry.options.get("profile_delete_intent") or entry.options.get("rfid_operation"):
        connection.send_error(msg["id"], "unavailable", "Accessregistret är upptaget.")
        return
    operation, method = msg["operation"], msg["method"]
    if operation in ("release", "resume", "reassign") and not msg.get("confirm_slot_empty"):
        connection.send_error(msg["id"], "confirmation_required", "Bekräfta kontrollen vid dörren.")
        return
    row = next((r for r in enrollment.held(entry.options, method) if r["id"] == msg["credential_id"]), None)
    shared_tag = (row["profile_id"], enrollment.tag_id_for(row)) if row and method == "rfid" else None
    other_slots, preferred = other_door_slots(hass, entry, shared_tag)
    runtime = get_runtime(hass, entry) or {}
    model = runtime.get("lock", {}).get("metadata", {}).get("model_id") or entry.data.get("model_id")
    try:
        options, row = enrollment.change(entry.options, method, msg["credential_id"], operation,
                                         min_slot=3 if model == "NimlyCode" else 1, claims=door_slot_claims(hass, entry),
                                         other_slots=other_slots, preferred=preferred)
    except enrollment.SlotConflict as exc:
        connection.send_error(msg["id"], "slot_conflict", str(exc))
        return
    except enrollment.NoFreeSlot as exc:
        connection.send_error(msg["id"], "no_free_slot", str(exc))
        return
    except ValueError as exc:
        connection.send_error(msg["id"], "invalid_operation", str(exc))
        return
    hass.config_entries.async_update_entry(entry, options=options)
    connection.send_result(msg["id"], row)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/rfid_link",
    vol.Required("profile_id"): str,
    vol.Required("slot"): vol.All(vol.Coerce(int), vol.Range(min=1, max=999)),
    vol.Optional("label", default="RFID-bricka"): vol.All(str, vol.Length(min=1, max=60)),
    vol.Required("confirm_registered"): vol.Equal(True),
})
@websocket_api.async_response
async def ws_rfid_link(hass, connection, msg):
    async with hass.data[DIRECTORY]["lock"]:
        entry = _entry(hass, msg)
        try:
            profile = credential_target(hass, entry, msg["profile_id"], physical=True)
        except PersonError as exc:
            connection.send_error(msg["id"], exc.code, str(exc))
            return
        if entry.options.get("profile_delete_intent") or entry.options.get("rfid_operation"):
            connection.send_error(msg["id"], "operation_active", "Finish current operation first")
            return
        runtime = get_runtime(hass, entry) or {}
        model = runtime.get("lock", {}).get("metadata", {}).get("model_id") or entry.data.get("model_id")
        if model == "NimlyCode" and msg["slot"] < 3:
            connection.send_error(msg["id"], "invalid_slot", "Användarbrickor på Nimly Code börjar på plats 003.")
            return
        used, _ = other_door_slots(hass, entry)
        opts, error = link_rfid(with_access(entry.options, profile), msg["profile_id"], msg["slot"], msg["label"].strip(),
                                runtime=runtime, unavailable=used | reserved_person_ids(hass))
        if error:
            connection.send_error(msg["id"], error, "Platsen är ogiltig eller används redan av en annan behörighet.")
            return
        hass.config_entries.async_update_entry(entry, options=opts)
        await import_door_tags(hass, entry)
        connection.send_result(msg["id"], {"linked": True, "credential_id": opts["rfid_credentials"][-1]["id"]})


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/rfid_revoke",
    vol.Required("credential_id"): str,
    vol.Required("confirm_slot_owner"): vol.Equal(True),
})
@websocket_api.async_response
async def ws_rfid_revoke(hass, connection, msg):
    entry = _entry(hass, msg)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Not configured")
        return
    error = await revoke_rfid(hass, entry, get_runtime(hass, entry), msg["credential_id"])
    if error:
        connection.send_error(msg["id"], error, "RFID operation uncertain or blocked: " + error)
        return
    connection.send_result(msg["id"], {"submitted": True, "physical_verification_required": True})


@callback
@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/rfid_resolve",
    vol.Required("success"): bool,
    vol.Required("confirm_physical_test"): vol.Equal(True),
})
def ws_rfid_resolve(hass, connection, msg):
    entry = _entry(hass, msg)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Not configured")
        return
    options, error = resolve_rfid(entry.options, msg["success"])
    if error:
        connection.send_error(msg["id"], error, error)
        return
    hass.config_entries.async_update_entry(entry, options=options)
    connection.send_result(msg["id"], {"verified": True, "revoked": msg["success"]})


@callback
@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Optional("entry_id"): str,
    vol.Required("type"): "nimly_access_manager/external_access_set",
    vol.Required("profile_id"): str,
    vol.Required("lock_id"): str,
    vol.Required("has_access"): bool,
    vol.Required("confirm_external"): vol.Equal(True),
})
def ws_external_access_set(hass, connection, msg):
    """Record external access locally. This command never talks to MQTT, Zigbee, or the lock."""
    entry = _entry(hass, msg)
    if not entry:
        connection.send_error(msg["id"], "not_found", "Not configured")
        return
    if not any(p.get("id") == msg["profile_id"] for p in door_profiles(hass, entry)):
        connection.send_error(msg["id"], "not_found", "Profile not found")
        return
    if msg["lock_id"] not in entry.data.get("external_locks", {}):
        connection.send_error(msg["id"], "unknown_lock", "Okänt externt lås.")
        return
    mapping = {k: list(v) for k, v in entry.options.get("external_access", {}).items() if isinstance(v, list)}
    current = {lock_id for lock_id in mapping.get(msg["profile_id"], []) if lock_id in entry.data.get("external_locks", {})}
    if msg["has_access"]:
        current.add(msg["lock_id"])
    else:
        current.discard(msg["lock_id"])
    if current:
        mapping[msg["profile_id"]] = sorted(current)
    else:
        mapping.pop(msg["profile_id"], None)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "external_access": mapping})
    connection.send_result(msg["id"], {
        "saved": True,
        "lock_id": msg["lock_id"],
        "has_access": msg["has_access"],
        "lock_command_sent": False,
    })


def register(hass: HomeAssistant):
    websocket_api.async_register_command(hass, ws_door_contact)
    websocket_api.async_register_command(hass, ws_unlock_notifications)
    for command in (ws_tag_create, ws_tag_remove, ws_person_remove, ws_device_add, ws_enroll, ws_enrollment_change, ws_external_access_set, ws_rfid_link, ws_rfid_revoke, ws_rfid_resolve, ws_status, ws_profile_save, ws_profile_mark_empty, ws_profile_delete, ws_profile_delete_cancel, ws_pin_submit, ws_pin_resolve, ws_schedule_save, ws_expiry_arm, ws_expiry_cancel, ws_expiry_reconcile):
        websocket_api.async_register_command(hass, command)
