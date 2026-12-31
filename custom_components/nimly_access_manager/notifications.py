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


async def async_send_notification(hass, target, title, message):
    """Send a door notification to a configured service or notify entity."""
    service = notification_service(hass, target)
    if not service:
        return
    data = {"message": message}
    if service == ("notify", "send_message"):
        data["entity_id"] = target
    else:
        data["title"] = title
    await hass.services.async_call(*service, data, blocking=True)
