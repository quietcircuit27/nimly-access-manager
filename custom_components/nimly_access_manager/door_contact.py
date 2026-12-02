"""Observe an optional Home Assistant door contact and remind once per opening."""
from homeassistant.core import callback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

from .devices import lock_name
from .notifications import notification_service


def lock_summary(telemetry):
    state = str(telemetry.get("lock_state", "")).lower()
    if state in ("lock", "locked"):
        return "Nimly visar låst"
    if state in ("unlock", "unlocked"):
        return "Nimly visar upplåst"
    if state == "not_fully_locked":
        return "Nimly visar att låset inte är helt låst"
    if state == "jammed":
        return "Nimly visar att låset har fastnat"
    return "Låsstatus okänd"


class DoorReminder:
    def __init__(self, hass, entry, runtime):
        self.hass = hass
        self.entry = entry
        self.runtime = runtime
        self.unsubscribe = None
        self.cancel_timer = None

    @callback
    def stop(self):
        if self.unsubscribe:
            self.unsubscribe()
            self.unsubscribe = None
        if self.cancel_timer:
            self.cancel_timer()
            self.cancel_timer = None

    @callback
    def configure(self):
        self.stop()
        config = self.entry.options.get("door_contact") or {}
        if not config.get("target"):
            return
        entity_id = config["entity_id"]
        minutes = config["delay_minutes"]

        @callback
        def observe(state):
            if self.cancel_timer:
                self.cancel_timer()
                self.cancel_timer = None
            if state is None or state.state != "on":
                return

            async def remind(_now):
                # A cancelled timer may already have queued its coroutine.
                if self.cancel_timer is not cancel or self.runtime.get("unloading"):
                    return
                self.cancel_timer = None
                current = self.hass.states.get(entity_id)
                if current is None or current.state != "on" or current.last_changed != state.last_changed:
                    return
                name = lock_name(self.entry)
                duration = "1 minut" if minutes == 1 else f"{minutes} minuter"
                summary = lock_summary(self.runtime["lock"]["telemetry"])
                service = notification_service(self.hass, config["target"])
                if service:
                    data = {"message": f"{name} har stått öppen i {duration}. {summary}."}
                    if service == ("notify", "send_message"):
                        data["entity_id"] = config["target"]
                    else:
                        data["title"] = f"{name} är öppen"
                    await self.hass.services.async_call(*service, data, blocking=True)

            cancel = async_call_later(self.hass, minutes * 60, remind)
            self.cancel_timer = cancel

        @callback
        def changed(event):
            if self.unsubscribe is not unsubscribe:
                return
            old, new = event.data.get("old_state"), event.data.get("new_state")
            if getattr(old, "state", None) != getattr(new, "state", None):
                observe(new)

        unsubscribe = async_track_state_change_event(self.hass, entity_id, changed)
        self.unsubscribe = unsubscribe
        observe(self.hass.states.get(entity_id))
