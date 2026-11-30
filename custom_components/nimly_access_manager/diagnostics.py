"""PIN-free, bounded audit trail for expiry operations (no secrets or MQTT payloads)."""
from __future__ import annotations
from .people import options_for_display
from datetime import datetime, timezone

MAX_EVENTS = 40
_ALLOWED = {
    "armed", "due", "dispatch_started", "publish_accepted", "publish_uncertain",
    "submit_blocked", "dispatch_exception", "acknowledged", "timeout",
    "restart_uncertain", "manual_checked_active", "manual_checked_revoked",
    "cancelled", "cleared",
}
_ALLOWED_REASONS = {
    "busy", "manual_verification_required", "expiry_armed", "expiry_exists",
    "not_test_slot", "not_managed_profile", "not_ready", "unsupported",
    "profile_mismatch", "different_profile_owns_slot", "invalid_slot",
    "expiry_revoke_first", "finish_expiry_first", "revoke_failed_expiry_first",
    "publish_uncertain", "unexpected_error", "uncertain_timeout", "other",
}

def expiry_profile_name(options, profile_id):
    return next((p["name"] for p in options.get("profiles", []) if p["id"] == profile_id), None)


def record(hass, entry, event: str, *, job: dict, reason=None):
    """Save a sanitized transition using the HA config entry's existing options."""
    if event not in _ALLOWED:
        raise ValueError("Unknown diagnostic event")
    if reason is not None and reason not in _ALLOWED_REASONS:
        reason = "other"
    item = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": event}
    slot = job.get("slot")
    if type(slot) is int and 1 <= slot <= 50:
        item["slot"] = slot
    name = job.get("profile_name")
    if "profile_name" not in job:  # Job armed before names were saved.
        name = expiry_profile_name(options_for_display(hass, entry), job.get("profile_id"))
    if name:
        item["profile_name"] = name
    if reason is not None:
        item["reason"] = reason
    opts = dict(entry.options)
    history = list(opts.get("expiry_diagnostics", []))
    history.append(item)
    opts["expiry_diagnostics"] = history[-MAX_EVENTS:]
    hass.config_entries.async_update_entry(entry, options=opts)
