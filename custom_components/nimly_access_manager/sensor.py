"""Read-only diagnostics for each added lock."""
from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from .people import door_profiles
from .const import DOMAIN, SIGNAL_UPDATE
from .devices import lock_name

METRICS = (
    ("battery", "%"),
    ("num_pin_users", None),
    ("min_pin_length", None),
    ("max_pin_length", None),
    ("linkquality", None),
    ("action", None),
    ("action_user", None),
    ("action_source_name", None),
    ("last_unlock_user", None),
    ("last_unlock_source", None),
    ("pin_operation_status", None),
    ("profiles_summary", None),
)

async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([NimlyDiagnosticSensor(entry, metric, unit) for metric, unit in METRICS])

class NimlyDiagnosticSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry, metric, unit):
        self._entry = entry
        self._metric = metric
        self._attr_name = metric.replace("_", " ")
        self._attr_device_info = {"identifiers": {(DOMAIN, entry.entry_id)}, "name": lock_name(entry)}
        prefix = f"{entry.entry_id}_Huvudentré" if entry.data.get("legacy") else entry.entry_id
        self._attr_unique_id = f"{prefix}_{metric}"
        self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self):
        lock = self.hass.data[DOMAIN][self._entry.entry_id]["lock"]
        if self._metric == "pin_operation_status":
            return self.hass.data[DOMAIN][self._entry.entry_id]["pin_status"]["state"]
        if self._metric == "profiles_summary":
            return len(door_profiles(self.hass, self._entry))
        return lock["telemetry"].get(self._metric)

    @property
    def extra_state_attributes(self):
        lock = self.hass.data[DOMAIN][self._entry.entry_id]["lock"]
        if self._metric == "pin_operation_status":
            return dict(self.hass.data[DOMAIN][self._entry.entry_id]["pin_status"])
        if self._metric == "profiles_summary":
            from .profiles import managed_status
            return {"profiles": [
                {"name": p["name"], "slot": p["slot"], "category": p["category"],
                 "person_entity_id": p.get("person_entity_id"), "pin_status": managed_status(self._entry.options, p)}
                for p in door_profiles(self.hass, self._entry)
            ]}
        return dict(lock["metadata"])

    async def async_added_to_hass(self):
        @callback
        def update():
            self.async_write_ha_state()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, f"{SIGNAL_UPDATE}_{self._entry.entry_id}", update
        ))
