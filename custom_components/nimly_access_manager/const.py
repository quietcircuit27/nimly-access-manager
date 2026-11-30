DOMAIN = "nimly_access_manager"
DEFAULT_BASE_TOPIC = "zigbee2mqtt"
SIGNAL_UPDATE = "nimly_access_manager_update"
# Local access notes from installations predating MQTT discovery.
LEGACY_EXTERNAL_LOCKS = {
    "groventre": {
        "id": "groventre",
        "name": "Groventré",
        "management": "external",
        "provider": "Nimly Connect",
        "controllable": False,
    }
}
