"""One identity across doors, with independent slot reservations and credentials."""
from uuid import uuid4

from .const import DOMAIN
from .expiry import is_locked
from .slot_allocator import allocate_slot


class PersonError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def save_person(hass, fields, entry_ids, profile_id=None):
    """Validate every assignment before saving any. This callback never yields or sends MQTT."""
    entries = {e.entry_id: e for e in hass.config_entries.async_entries(DOMAIN)
               if not e.data.get("discovery_only")}
    targets = set(entry_ids)
    if not targets or not targets.issubset(entries):
        raise PersonError("invalid_door", "Välj minst en tillagd dörr.")
    memberships = {}
    for entry_id, entry in entries.items():
        for row in entry.options.get("profiles", []):
            if profile_id and row["id"] == profile_id:
                memberships[entry_id] = row
            elif not profile_id and fields["person_entity_id"] and row.get("person_entity_id") == fields["person_entity_id"]:
                raise PersonError("person_in_use", "Home Assistant-personen är redan kopplad till en användare.")
    if profile_id and not memberships:
        raise PersonError("not_found", "Användaren finns inte längre.")
    person_id = profile_id or uuid4().hex
    updates = []
    slots = {}
    for key in sorted(targets | memberships.keys()):
        entry = entries[key]
        options = entry.options
        runtime = hass.data.get(DOMAIN, {}).get(key, {})
        old = memberships.get(key)
        if old:
            slots[key] = old["slot"]
            if all(old.get(k) == v for k, v in fields.items()):
                continue
        job = options.get("expiry_job") or {}
        intent = options.get("profile_delete_intent") or {}
        if (options.get("rfid_operation") or (old and intent.get("profile_id") == person_id)
                or (is_locked(job) and job.get("profile_id") == person_id)
                or runtime.get("pending") or runtime.get("blocked_operation") or runtime.get("expiry_hold")):
            raise PersonError("operation_active", "Slutför pågående åtkomständring på dörren först.")
        slot = old["slot"] if old else allocate_slot(fields["category"], options, runtime)
        if slot is None:
            raise PersonError("no_free_slots", f"Inga lediga användarplatser på {entry.title}.")
        profiles = options.get("profiles", [])
        if (any(p["slot"] == slot and p["id"] != person_id for p in profiles)
                or options.get("managed_slots", {}).get(str(slot)) not in (None, person_id)):
            raise PersonError("slot_taken", "Platsen är reserverad för en annan användare.")
        updated = {**(old or {}), **fields, "id": person_id, "slot": slot}
        rows = [updated if p["id"] == person_id else p for p in profiles] if old else [*profiles, updated]
        updates.append((entry, rows))
        slots[key] = slot
    for entry, rows in updates:
        hass.config_entries.async_update_entry(entry, options={**entry.options, "profiles": rows})
    return person_id, slots
