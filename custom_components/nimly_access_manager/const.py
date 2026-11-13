DOMAIN = "nimly_access_manager"
DEFAULT_BASE_TOPIC = "zigbee2mqtt"
SIGNAL_UPDATE = "nimly_access_manager_update"
# Hardcoded for the unused pilot door. No operation on Groventre.
TARGET_LOCK = "Huvudentré"


# Read-only/external locks shown in the access model. No network commands are ever sent to these.
EXTERNAL_LOCKS = {
    "groventre": {
        "id": "groventre",
        "name": "Groventré",
        "management": "external",
        "provider": "Nimly Connect",
        "controllable": False,
    }
}
