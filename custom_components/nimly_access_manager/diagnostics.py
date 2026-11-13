"""PIN-free, bounded audit trail for expiry operations (no secrets or MQTT payloads)."""
from __future__ import annotations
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

def record(hass, entry, event: str, *, slot=None, reason=None):
    """Save a sanitized transition using the HA config entry's existing options."""
    if event not in _ALLOWED:
        raise ValueError("Unknown diagnostic event")
    if slot is not None and (type(slot) is not int or not 1 <= slot <= 50):
        slot = None
    if reason is not None and reason not in _ALLOWED_REASONS:
        reason = "other"
    item = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": event}
    if slot is not None:
        item["slot"] = slot
    if reason is not None:
        item["reason"] = reason
    opts = dict(entry.options)
    history = list(opts.get("expiry_diagnostics", []))
    history.append(item)
    opts["expiry_diagnostics"] = history[-MAX_EVENTS:]
    hass.config_entries.async_update_entry(entry, options=opts)
