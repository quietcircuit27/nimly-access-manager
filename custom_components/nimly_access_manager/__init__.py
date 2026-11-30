"""Guarded Huvudentré writes with read-only external multi-lock access modelling."""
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

from .const import DOMAIN, SIGNAL_UPDATE, TARGET_LOCK
from .safe_data import filter_devices, filter_state
from .events import HISTORY_LIMIT, append_unlock, normalized_event
from .enrollment import observe_unlock
from .profiles import with_identity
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
        module_url="/api/nimly_access_manager/panel.js?v=1.0.0b1",
        require_admin=True,
    )
    return True

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await mqtt.async_wait_for_mqtt_client(hass):
        return False
    # Ignore any old two-door setting from the previous 0.1 prototype.
    # Hard lock the pilot to a single exact-friendly-name MQTT topic.
    name = TARGET_LOCK
    base = entry.data.get("base_topic", "zigbee2mqtt").strip("/")
    interrupted = dict(entry.options.get("pin_inflight") or {})
    state = {name: {"telemetry": {}, "metadata": {}}, "pending": None, "blocked_operation": interrupted or None, "pin_status": ({"state": "uncertain_after_restart", "slot": interrupted.get("slot"), "kind": interrupted.get("kind")} if interrupted else {"state": "idle", "slot": None, "kind": None}), "test_slots": set(entry.options.get("test_slots", [])), "last_rfid_event": None}
    last_event = None  # (action, method, user_slot, monotonic time)
    store = _history_store(hass, entry)
    state["history_store"] = store
    state["unlock_history"] = (await store.async_load() or [])[:HISTORY_LIMIT]
    job = dict(entry.options.get("expiry_job") or {})
    if job.get("state") == "submitted":
        # A crash may have happened before/after MQTT publish: never resend blindly.
        job["state"] = "uncertain"
        hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": job})
        record(hass, entry, "restart_uncertain", slot=job.get("slot"))
    if job.get("state") == "uncertain":
        persistent_notification.async_create(
            hass,
            "Automatisk PIN-radering för Huvudentré har **okänt resultat**. Koden kan fortfarande fungera. Kontrollera låset fysiskt och öppna Nimly Access. Inget kommando skickas om automatiskt.",
            "Nimly: kontrollera utgången kod",
            "nimly_expiry_attention",
        )
    if job.get("state") == "uncertain" and not interrupted:
        state["expiry_hold"] = True
        state["pin_status"] = {"state": "expiry_uncertain", "slot": job.get("slot"), "kind": "delete"}
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = state

    @callback
    def receive_devices(msg) -> None:
        try:
            filtered = filter_devices(json.loads(msg.payload), {name})
        except (ValueError, TypeError):
            return
        if name in filtered:
            state[name]["metadata"] = filtered[name]
            async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")

    @callback
    def receive_state(msg) -> None:
        nonlocal last_event
        if state.get("unloading"):
            return
        try:
            safe = filter_state(json.loads(msg.payload))
        except (ValueError, TypeError):
            return
        state[name]["telemetry"].update(safe)
        receipt = acknowledge(state, safe, retained=getattr(msg, "retain", False))
        if receipt is not None:
            # No PIN value is stored. A matched acknowledgement records the profile/slot binding.
            new_options = {**entry.options, "test_slots": sorted(state["test_slots"])}
            new_options.pop("pin_inflight", None)
            managed = dict(entry.options.get("managed_slots", {}))
            acknowledged = state.get("last_ack_profile")
            if acknowledged is not None:
                profile_id, slot, kind = acknowledged
                matching = next((p for p in entry.options.get("profiles", [])
                                 if p["id"] == profile_id and p["slot"] == slot), None)
                if kind == "add" and matching is not None:
                    managed[str(slot)] = profile_id
                elif kind == "delete" and managed.get(str(slot)) == profile_id:
                    managed.pop(str(slot), None)
                state["last_ack_profile"] = None
            new_options["managed_slots"] = managed
            if acknowledged is not None:
                new_options = put_empty_note(new_options, acknowledged[1], acknowledged[0], "ack" if acknowledged[2] == "delete" else "")
            if acknowledged is not None and acknowledged[2] == "delete":
                new_options = finish_profile_removal(new_options, acknowledged[0], acknowledged[1])
            job = dict(new_options.get("expiry_job") or {})
            if (job.get("state") == "submitted" and receipt == ("delete", job.get("slot"))
                    and acknowledged and acknowledged[0] == job.get("profile_id")):
                job["state"] = "confirmed"
                job["confirmed_at"] = time()
                new_options["expiry_job"] = job
                persistent_notification.async_dismiss(hass, "nimly_expiry_attention")
                hass.bus.async_fire("nimly_access_expiry_confirmed", {"lock_id": "huvudentre", "slot": job["slot"]})
            hass.config_entries.async_update_entry(entry, options=new_options)
            if job.get("state") == "confirmed" and receipt == ("delete", job.get("slot")):
                record(hass, entry, "acknowledged", slot=job.get("slot"))
        async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")

        # A retained MQTT action would be historical, not a new live event.
        if getattr(msg, "retain", False):
            return
        event = normalized_event(safe)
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
        updated = observe_unlock(entry.options, event)
        if updated is not None:
            hass.config_entries.async_update_entry(entry, options=updated)
        event = with_identity(event, entry.options)
        if event["action"] == "unlock":
            at = datetime.now(timezone.utc).isoformat()
            history = append_unlock(state["unlock_history"], event, at)
            state["unlock_history"] = history
            store.async_delay_save(lambda: history, 0)
            event.update(at=at, entry_id=entry.entry_id)
        hass.bus.async_fire("nimly_access_event", event)


    callbacks = [
        await mqtt.async_subscribe(hass, f"{base}/bridge/devices", receive_devices),
        await mqtt.async_subscribe(hass, f"{base}/{name}", receive_state),
    ]
    entry.async_on_unload(lambda: [unsubscribe() for unsubscribe in callbacks])

    @callback
    def check_expiry(_now) -> None:
        job = entry.options.get("expiry_job") or {}
        if job.get("state") == "submitted" and state["pin_status"]["state"] in ("uncertain_timeout", "publish_uncertain"):
            record(hass, entry, "timeout" if state["pin_status"]["state"] == "uncertain_timeout" else "publish_uncertain", slot=job.get("slot"))
            hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": {**job, "state": "uncertain"}})
            state["expiry_hold"] = True
            persistent_notification.async_create(hass, "Tidsstyrd PIN-radering på Huvudentré fick inget säkert svar. Koden kan fortfarande fungera. Verifiera fysiskt i Nimly Access.", "Nimly: återkallelse ej bekräftad", "nimly_expiry_attention")
            hass.bus.async_fire("nimly_access_expiry_attention", {"lock_id": "huvudentre", "slot": job.get("slot"), "reason": "uncertain_timeout"})
            async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
            return
        if not job_due(job):
            return
        if entry.options.get("rfid_operation"):
            # A scheduled PIN expiry must never be silently lost behind an RFID command.
            record(hass, entry, "submit_blocked", slot=job.get("slot"), reason="rfid_operation_active")
            hass.config_entries.async_update_entry(entry, options={**entry.options,
                "expiry_job": {**job, "state": "uncertain"}})
            state["expiry_hold"] = True
            persistent_notification.async_create(hass,
                "RFID-operation pågår när en tidsstyrd PIN ska återkallas. Automatisk återkallelse kan inte garanteras. Kontrollera båda manuellt.",
                "Nimly: tidsstyrd återkallelse blockerad", "nimly_expiry_attention")
            return
        # Persist a durable guard *before* scheduling the network operation.
        # Crash before publish => uncertain rather than accidentally retrying.
        record(hass, entry, "due", slot=job.get("slot"))
        job = {**job, "state": "submitted", "issued_at": time()}
        hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": job})

        async def dispatch() -> None:
            """A failed scheduled task must never silently leave a PIN trusted as expired."""
            record(hass, entry, "dispatch_started", slot=job["slot"])
            try:
                error = await submit(hass, entry, job["slot"], "delete", profile_id=job["profile_id"], scheduled=True)
            except Exception:
                # Never log exception strings: an MQTT exception could contain PIN data.
                _LOGGER.error("Nimly scheduled PIN deletion encountered an unexpected error (details suppressed)")
                error = "unexpected_error"
            if error is None:
                record(hass, entry, "publish_accepted", slot=job["slot"])
                return
            record(hass, entry, "dispatch_exception" if error == "unexpected_error" else "submit_blocked",
                   slot=job["slot"], reason=error)
            current = dict(entry.options.get("expiry_job") or {})
            if current.get("state") == "submitted":
                current["state"] = "uncertain"
                current["error"] = "unexpected_error" if error == "unexpected_error" else error
                hass.config_entries.async_update_entry(entry, options={**entry.options, "expiry_job": current})
            state["expiry_hold"] = True
            persistent_notification.async_create(hass, "Tidsstyrd PIN-radering på Huvudentré kunde inte bekräftas. Koden kan fortfarande fungera. Kontrollera låset fysiskt.", "Nimly: återkallelse ej bekräftad", "nimly_expiry_attention")
            hass.bus.async_fire("nimly_access_expiry_attention", {"lock_id": "huvudentre", "slot": job.get("slot"), "reason": "submit_error"})
            async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
        task = hass.async_create_task(dispatch())
        entry.async_on_unload(task.cancel)

    entry.async_on_unload(async_track_time_interval(hass, check_expiry, timedelta(seconds=15)))
    check_expiry(None)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        state = hass.data[DOMAIN].pop(entry.entry_id)
        state["unloading"] = True
        await state["history_store"].async_save(state["unlock_history"])
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await _history_store(hass, entry).async_remove()
