"""Resolve the notification destinations offered by the panel."""
import re

FAMILY_TARGET = "notify.familjens_telefoner"


def notification_service(hass, target):
    """Return the registered service for a configured recipient, or None."""
    if target == FAMILY_TARGET:
        if hass.states.get(target) is not None and hass.services.has_service("notify", "send_message"):
            return ("notify", "send_message")
    elif target != "persistent_notification.create" and not re.fullmatch(r"notify\.mobile_app_[a-z0-9_]+", target):
        return None
    domain, service = target.split(".", 1)
    if hass.services.has_service(domain, service):
        return (domain, service)
    return None
