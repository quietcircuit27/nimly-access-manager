"""Discover Nimly devices and manage each selected lock independently."""
import json
from pathlib import Path
import logging
from time import monotonic, time
from datetime import timedelta, datetime, timezone
from homeassistant.helpers.event import async_track_time_interval
from .expiry import job_due
from .diagnostics import record
from .pin_ops import submit

from homeassistant.components import mqtt, panel_custom, persistent_notification
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .const import DOMAIN, SIGNAL_UPDATE, LEGACY_EXTERNAL_LOCKS
from .devices import async_watch_devices, lock_id, lock_name
from .door_contact import DoorReminder
from .safe_data import filter_state
from .events import HISTORY_LIMIT, append_unlock, is_thumbturn_unlock, normalized_event
from .notifications import async_send_notification
from .enrollment import observe_unlock
from .profiles import with_identity
from .people import DIRECTORY, setup_people, options_for_display, people, reserved_person_ids
from .pin_ops import acknowledge
from .profile_cleanup import finish_profile_removal
from .pin_inventory import put_empty_note
from .websocket_api import register as register_websocket

_LOGGER = logging.getLogger(__name__)
PLATFORMS = ["sensor"]


def _history_store(hass, entry):
    return Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.unlocks", private=True, atomic_writes=True)

async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register admin API and panel once, also across entry reloads."""
    await setup_people(hass, Store(hass, 1, DIRECTORY, private=True, atomic_writes=True))
    register_websocket(hass)
    await hass.http.async_register_static_paths([
        StaticPathConfig(
            "/api/nimly_access_manager/panel.js",
            str(Path(__file__).parent / "frontend" / "panel.js"),
            False,
        )
    ])
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path="nimly-access",
        webcomponent_name="nimly-access-panel",
        sidebar_title="Nimly Access",
        sidebar_icon="mdi:shield-key",
        module_url="/api/nimly_access_manager/panel.js?v=1.0.0b15",
        require_admin=True,
    )
    return True

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await mqtt.async_wait_for_mqtt_client(hass):
        return False
    state = {}
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = state

    if entry.data.get("discovery_only"):
        await async_watch_devices(hass, entry, state)
        return True
    if not entry.data.get("ieee_address") and not entry.data.get("legacy"):
        notes = entry.options.get("external_access", {}).values()
        external = {key: value for key, value in LEGACY_EXTERNAL_LOCKS.items()
                    if any(isinstance(ids, list) and key in ids for ids in notes)}
        hass.config_entries.async_update_entry(entry, data={
            **entry.data, "legacy": True, "friendly_name": lock_name(entry), "external_locks": external})
    event_lock_id = lock_id(entry)
    alert_id = "nimly_expiry_attention" if entry.data.get("legacy") else f"nimly_expiry_attention_{entry.entry_id}"
    interrupted = dict(entry.options.get("pin_inflight") or {})
    if interrupted and not isinstance(interrupted.get("started_at"), (int, float)):
        # A legacy marker without a send time cannot establish that a reply is fresh.
        interrupted["manual_only"] = True
        interrupted["started_at"] = time()
        hass.config_entries.async_update_entry(entry, options={**entry.options, "pin_inflight": interrupted})
    state.update({"lock": {"telemetry": {}, "metadata": {}}, "pending": None, "blocked_operation": interrupted or None, "pin_status": ({"state": "uncertain_after_restart", "slot": interrupted.get("slot"), "kind": interrupted.get("kind")} if interrupted else {"state": "idle", "slot": None, "kind": None}), "test_slots": set(entry.options.get("test_slots", [])), "last_rfid_event": None})
    last_event = None  # (action, method, user_slot, monotonic time)
    store = _history_store(hass, entry)
    state["history_store"] = store
    state["unlock_history"] = (await store.async_load() or [])[:HISTORY_LIMIT]
    job = dict(entry.options.get("expiry_job") or {})
    if job.get("state") == "submitted":
        # A crash may have happened before/after MQTT publish: never resend blindly.
        job["state"] = "uncertain"
        hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": job})
        record(hass, entry, "restart_uncertain", job=job)
    if job.get("state") == "uncertain":
        persistent_notification.async_create(
            hass,
            f"Automatisk PIN-radering för {lock_name(entry)} har **okänt resultat**. Koden kan fortfarande fungera. Kontrollera låset fysiskt och öppna Nimly Access. Inget kommando skickas om automatiskt.",
            "Nimly: kontrollera utgången kod",
            alert_id,
        )
    if job.get("state") == "uncertain" and not interrupted:
        state["expiry_hold"] = True
        state["pin_status"] = {"state": "expiry_uncertain", "slot": job.get("slot"), "kind": "delete"}

    @callback
    def receive_state(msg) -> None:
        nonlocal last_event
        if state.get("unloading"):
            return
        try:
            safe = filter_state(json.loads(msg.payload))
        except (ValueError, TypeError):
            return
        if "state" in safe and "lock_state" not in safe:
            safe["lock_state"] = safe["state"]
        state["lock"]["telemetry"].update(safe)
        receipt = acknowledge(state, safe, retained=getattr(msg, "retain", False))
        if receipt is not None:
            # No PIN value is stored. A matched acknowledgement records the profile/slot binding.
            new_options = {**entry.options, "test_slots": sorted(state["test_slots"])}
            new_options.pop("pin_inflight", None)
            managed = dict(entry.options.get("managed_slots", {}))
            acknowledged = state.get("last_ack_profile")
            if acknowledged is not None:
                profile_id, slot, kind = acknowledged
                matching = next((p for p in entry.options.get("door_access", [])
                                 if p["id"] == profile_id and p["slot"] == slot), None)
                if kind == "add" and matching is not None:
                    managed[str(slot)] = profile_id
                elif kind == "delete" and managed.get(str(slot)) == profile_id:
                    managed.pop(str(slot), None)
                state["last_ack_profile"] = None
            new_options["managed_slots"] = managed
            if acknowledged is not None:
                new_options = put_empty_note(new_options, acknowledged[1], acknowledged[0], "ack" if acknowledged[2] == "delete" else "")
            elif receipt[0] == "delete":
                new_options = put_empty_note(new_options, receipt[1], None, "ack")
            if acknowledged is not None and acknowledged[2] == "delete":
                new_options = finish_profile_removal(new_options, acknowledged[0], acknowledged[1])
            job = dict(new_options.get("expiry_job") or {})
            expiry_ack = (job.get("state") in ("submitted", "uncertain") and receipt == ("delete", job.get("slot"))
                          and acknowledged and acknowledged[0] == job.get("profile_id"))
            if expiry_ack:
                state["expiry_hold"] = False
                job["state"] = "confirmed"
                job["confirmed_at"] = time()
                new_options["expiry_job"] = job
                persistent_notification.async_dismiss(hass, alert_id)
                hass.bus.async_fire("nimly_access_expiry_confirmed", {"lock_id": event_lock_id, "slot": job["slot"]})
            hass.config_entries.async_update_entry(entry, options=new_options)
            if expiry_ack:
                record(hass, entry, "acknowledged", job=job)
        async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")

        # A retained MQTT action would be historical, not a new live event.
        if getattr(msg, "retain", False):
            return
        event = normalized_event(safe, event_lock_id)
        if event is None:
            return
        signature = (event["action"], event["method"], event["user_slot"])
        now = monotonic()
        if last_event and last_event[:3] == signature and now - last_event[3] < 2.0:
            return  # suppress quick identical duplicates, not every future action
        last_event = (*signature, now)
        if event["action"] == "unlock" and event["method"] == "rfid":
            # Read-only observation of a tag unlock; not a tag UID, no identity assumption.
            state["last_rfid_event"] = {"slot": event["user_slot"], "at": datetime.now(timezone.utc).isoformat()}
            async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
        updated = observe_unlock(entry.options, event, expected_lock_id=event_lock_id,
                                 person_ids=reserved_person_ids(hass))
        if updated is not None:
            hass.config_entries.async_update_entry(entry, options=updated)
        event = with_identity(event, options_for_display(hass, entry))
        if event["action"] == "unlock":
            at = datetime.now(timezone.utc).isoformat()
            history = append_unlock(state["unlock_history"], event, at, entry.options, people(hass))
            state["unlock_history"] = history
            store.async_delay_save(lambda: history, 0)
            event.update(at=at, entry_id=entry.entry_id, lock_name=lock_name(entry))
            target = entry.options.get("thumbturn_notify_target")
            if target and is_thumbturn_unlock(entry.data.get("model_id"), event["method"]):
                name = event["lock_name"]
                hass.async_create_task(async_send_notification(
                    hass, target, f"{name} upplåst", f"{name} låstes upp inifrån med vredet."
                ))
        hass.bus.async_fire("nimly_access_event", event)


    @callback
    def check_expiry(_now) -> None:
        job = entry.options.get("expiry_job") or {}
        if job.get("state") == "submitted" and state["pin_status"]["state"] in ("uncertain_timeout", "publish_uncertain"):
            record(hass, entry, "timeout" if state["pin_status"]["state"] == "uncertain_timeout" else "publish_uncertain", job=job)
            hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": {**job, "state": "uncertain"}})
            state["expiry_hold"] = True
            persistent_notification.async_create(hass, f"Tidsstyrd PIN-radering på {lock_name(entry)} fick inget säkert svar. Koden kan fortfarande fungera. Verifiera fysiskt i Nimly Access.", "Nimly: återkallelse ej bekräftad", alert_id)
            hass.bus.async_fire("nimly_access_expiry_attention", {"lock_id": event_lock_id, "slot": job.get("slot"), "reason": "uncertain_timeout"})
            async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
            return
        if not job_due(job):
            return
        if entry.options.get("rfid_operation"):
            # A scheduled PIN expiry must never be silently lost behind an RFID command.
            record(hass, entry, "submit_blocked", job=job, reason="rfid_operation_active")
            hass.config_entries.async_update_entry(entry, options={**entry.options,
                "expiry_job": {**job, "state": "uncertain"}})
            state["expiry_hold"] = True
            persistent_notification.async_create(hass,
                "RFID-operation pågår när en tidsstyrd PIN ska återkallas. Automatisk återkallelse kan inte garanteras. Kontrollera båda manuellt.",
                "Nimly: tidsstyrd återkallelse blockerad", alert_id)
            return
        # Persist a durable guard *before* scheduling the network operation.
        # Crash before publish => uncertain rather than accidentally retrying.
        record(hass, entry, "due", job=job)
        job = {**job, "state": "submitted", "issued_at": time()}
        hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": job})

        async def dispatch() -> None:
            """A failed scheduled task must never silently leave a PIN trusted as expired."""
            record(hass, entry, "dispatch_started", job=job)
            try:
                error = await submit(hass, entry, job["slot"], "delete", profile_id=job["profile_id"], scheduled=True)
            except Exception:
                # Never log exception strings: an MQTT exception could contain PIN data.
                _LOGGER.error("Nimly scheduled PIN deletion encountered an unexpected error (details suppressed)")
                error = "unexpected_error"
            if error is None:
                record(hass, entry, "publish_accepted", job=job)
                return
            record(hass, entry, "dispatch_exception" if error == "unexpected_error" else "submit_blocked",
                   job=job, reason=error)
            current = dict(entry.options.get("expiry_job") or {})
            if current.get("state") == "submitted":
                current["state"] = "uncertain"
                current["error"] = "unexpected_error" if error == "unexpected_error" else error
                hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": current})
            state["expiry_hold"] = True
            persistent_notification.async_create(hass, f"Tidsstyrd PIN-radering på {lock_name(entry)} kunde inte bekräftas. Koden kan fortfarande fungera. Kontrollera låset fysiskt.", "Nimly: återkallelse ej bekräftad", alert_id)
            hass.bus.async_fire("nimly_access_expiry_attention", {"lock_id": event_lock_id, "slot": job.get("slot"), "reason": "submit_error"})
            async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
        task = hass.async_create_task(dispatch())
        entry.async_on_unload(task.cancel)

    await async_watch_devices(hass, entry, state, receive_state)
    reminder = state["door_reminder"] = DoorReminder(hass, entry, state)
    reminder.configure()
    entry.async_on_unload(reminder.stop)
    entry.async_on_unload(async_track_time_interval(hass, check_expiry, timedelta(seconds=15)))
    if state["lock"]["metadata"]:
        check_expiry(None)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.data.get("discovery_only"):
        hass.data[DOMAIN].pop(entry.entry_id)["unloading"] = True
        return True
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        state = hass.data[DOMAIN].pop(entry.entry_id)
        state["unloading"] = True
        await state["history_store"].async_save(state["unlock_history"])
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await _history_store(hass, entry).async_remove()
