"""Application-owned identities and their door-specific credential references."""
import asyncio
from uuid import uuid4

from .const import DOMAIN
from .slot_allocator import SLOT_RANGES, held, slot_claims, tag_id_for

DIRECTORY = f"{DOMAIN}.people"


class PersonError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def other_door_slots(hass, entry=None, shared_tag=None):
    """Find unavailable numbers and existing slots for the same tag on other doors."""
    used, preferred = set(), []
    for other in hass.config_entries.async_entries(DOMAIN):
        if entry and other.entry_id == entry.entry_id:
            continue
        runtime = hass.data.get(DOMAIN, {}).get(other.entry_id)
        used.update(slot_claims(other.options, runtime, shared_tag=shared_tag))
        if shared_tag:
            preferred.extend(row["slot"] for row in held(other.options, "rfid")
                             if row["state"] != "slot_occupied" and (row["profile_id"], tag_id_for(row)) == shared_tag)
    return used, preferred


def _include_legacy_tags(rows, entries):
    """Keep the original credential ID per legacy registration, even for equal labels."""
    updated = dict(rows)
    for entry in entries:
        for grant in held(entry.options, "rfid"):
            pid = grant["profile_id"]
            if pid not in updated or "tag_id" in grant:
                continue
            tags = updated[pid].get("tags", [])
            if all(t["id"] != grant["id"] for t in tags):
                tag = {"id": grant["id"], "label": grant.get("label") or "RFID-bricka"}
                updated[pid] = {**updated[pid], "tags": [*tags, tag]}
    return updated


def _include_unlock_recipients(rows, entries):
    """Keep distinct old routes until the person has a single chosen recipient."""
    by_person = {}
    for entry in entries:
        for ref in entry.options.get("profiles", entry.options.get("door_access", [])):
            if target := ref.get("unlock_notify_target"):
                by_person.setdefault(ref["id"], {})[entry.entry_id] = target
    updated = dict(rows)
    for pid, routes in by_person.items():
        person = rows.get(pid)
        if not person or "unlock_notify_target" in person or "legacy_unlock_notify_targets" in person:
            continue
        targets = set(routes.values())
        if len(targets) == 1:
            updated[pid] = {**person, "unlock_notify_target": targets.pop()}
        else:
            updated[pid] = {**person, "legacy_unlock_notify_targets": routes}
    return updated


async def setup_people(hass, store):
    """Save identities first so an interrupted migration can safely resume."""
    rows = (await store.async_load() or {}).copy()
    entries = sorted(hass.config_entries.async_entries(DOMAIN),
                     key=lambda e: (not e.data.get("legacy"), e.entry_id))
    taken = {p["user_id"] for p in rows.values()}
    occupied, _ = other_door_slots(hass)
    unavailable = taken | occupied
    legacy = {}
    for entry in entries:
        for p in entry.options.get("profiles", []):
            legacy.setdefault(p["id"], []).append(p)
    # First retain an existing slot per identity wherever it is unique.
    for pid, copies in legacy.items():
        if pid in rows:
            continue
        slot = next((p["slot"] for p in copies if p["slot"] not in taken), None)
        first = copies[0]
        if slot is None:
            # Old installations could use the same local ID on many different doors.
            candidates = (*SLOT_RANGES.get(first.get("category"), SLOT_RANGES["family"]), *range(3, 1000))
            slot = next((n for n in candidates if n not in unavailable), None)
            if slot is None:
                raise PersonError("no_free_slots", "Det finns inga lediga användar-ID:n för migreringen.")
        rows[pid] = {"id": pid, "user_id": slot, "name": first["name"],
                     "category": first.get("category", "family"), "person_entity_id": first.get("person_entity_id")}
        taken.add(slot)
        unavailable.add(slot)
    migrated = _include_legacy_tags(rows, entries)
    migrated = _include_unlock_recipients(migrated, entries)
    if legacy or migrated != rows:
        rows = migrated
        await store.async_save(rows)
    for entry in entries:
        options = dict(entry.options)
        if "profiles" in options:
            options["door_access"] = [{"id": p["id"], "slot": p["slot"]} for p in options.pop("profiles")]
        elif "door_access" in options:
            options["door_access"] = [
                {k: v for k, v in ref.items() if k != "unlock_notify_target"} if ref["id"] in rows else ref
                for ref in options["door_access"]
            ]
        if options != entry.options:
            hass.config_entries.async_update_entry(entry, options=options)
    hass.data[DIRECTORY] = {"people": rows, "store": store, "lock": asyncio.Lock(), "reserving": set(), "removing": set()}


def people(hass):
    return hass.data[DIRECTORY]["people"]


async def save_person(hass, fields, profile_id=None):
    state = hass.data[DIRECTORY]
    async with state["lock"]:
        rows = people(hass)
        old = rows.get(profile_id)
        if profile_id is not None and not old:
            raise PersonError("not_found", "Användaren finns inte längre.")
        entity = fields.get("person_entity_id")
        if entity and any(p["id"] != profile_id and p.get("person_entity_id") == entity for p in rows.values()):
            raise PersonError("person_in_use", "Home Assistant-personen är redan kopplad till en användare.")
        if old:
            user_id = old["user_id"]
        else:
            occupied, _ = other_door_slots(hass)
            used = occupied | {p["user_id"] for p in rows.values()}
            user_id = next((n for n in SLOT_RANGES[fields["category"]] if n not in used), None)
            if user_id is None:
                raise PersonError("no_free_slots", "Alla användar-ID:n i kategorin är reserverade.")
        pid = profile_id or uuid4().hex
        person = {**(old or {}), **fields, "id": pid, "user_id": user_id}
        if "unlock_notify_target" in fields:
            person.pop("legacy_unlock_notify_targets", None)
        updated = {**rows, pid: person}
        state["reserving"].add(user_id)
        try:
            await state["store"].async_save(updated)
            state["people"] = updated
        finally:
            state["reserving"].discard(user_id)
        return person


async def save_tag(hass, pid, tag_id, label):
    state = hass.data[DIRECTORY]
    async with state["lock"]:
        rows = people(hass)
        person = rows.get(pid)
        if person is None:
            raise PersonError("not_found", "Användaren finns inte längre.")
        if any(t["id"] == tag_id for other in rows.values() if other["id"] != pid for t in other.get("tags", [])):
            raise PersonError("tag_conflict", "Brickans ID används redan.")
        tags = person.get("tags", [])
        previous = next((t for t in tags if t["id"] == tag_id), None)
        if previous:
            if previous["label"] != label:
                raise PersonError("tag_conflict", "Brickans ID används redan.")
            return previous
        tag = {"id": tag_id, "label": label}
        updated = {**rows, pid: {**person, "tags": [*tags, tag]}}
        await state["store"].async_save(updated)
        state["people"] = updated
        return tag


async def remove_tag(hass, pid, tag_id):
    state = hass.data[DIRECTORY]
    async with state["lock"]:
        rows = people(hass)
        person = rows.get(pid)
        if person is None or not any(t["id"] == tag_id for t in person.get("tags", [])):
            raise PersonError("not_found", "Brickan finns inte hos användaren.")
        for entry in hass.config_entries.async_entries(DOMAIN):
            if any(r["profile_id"] == pid and tag_id_for(r) == tag_id for r in held(entry.options, "rfid")):
                raise PersonError("access_remaining", "Avsluta brickans registrering på dörrarna först.")
        updated = {**rows, pid: {**person, "tags": [t for t in person["tags"] if t["id"] != tag_id]}}
        await state["store"].async_save(updated)
        state["people"] = updated


async def import_door_tags(hass, entry):
    """Called under the directory lock for grants written by older clients."""
    state = hass.data[DIRECTORY]
    rows = people(hass)
    updated = _include_legacy_tags(rows, [entry])
    if updated != rows:
        await state["store"].async_save(updated)
        state["people"] = updated


async def remove_person(hass, pid):
    state = hass.data[DIRECTORY]
    async with state["lock"]:
        rows = people(hass)
        if pid not in rows:
            raise PersonError("not_found", "Användaren finns inte längre.")
        for entry in hass.config_entries.async_entries(DOMAIN):
            if any(ref["id"] == pid for ref in entry.options.get("door_access", [])):
                raise PersonError("access_remaining", "Ta först bort användarens åtkomst på dörrarna.")
        updated = {key: p for key, p in rows.items() if key != pid}
        state["removing"].add(pid)
        try:
            await state["store"].async_save(updated)
            state["people"] = updated
        finally:
            state["removing"].discard(pid)


def reserved_person_ids(hass):
    return hass.data[DIRECTORY]["reserving"] | {p["user_id"] for p in people(hass).values()}


def door_slot_claims(hass, entry):
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    return slot_claims(entry.options, runtime, person_ids=reserved_person_ids(hass))


def door_profiles(hass, entry):
    directory = people(hass)
    profiles = []
    for ref in entry.options.get("door_access", []):
        person = directory.get(ref["id"])
        if person:
            previous_targets = person.get("legacy_unlock_notify_targets", {})
            target = person.get("unlock_notify_target", previous_targets.get(entry.entry_id, ""))
            profiles.append({**person, **ref, "slot": ref["slot"] or person["user_id"],
                             "unlock_notify_target": target,
                             "pin_assigned": ref["slot"] is not None})
    return profiles


def options_for_display(hass, entry):
    return {**entry.options, "profiles": door_profiles(hass, entry)}


def credential_target(hass, entry, pid, *, allow_new=False, physical=False):
    """Resolve the exact slot for this door. Retain historical physical mappings."""
    person = people(hass).get(pid)
    if not person or not entry or pid in hass.data[DIRECTORY]["removing"]:
        raise PersonError("not_found", "Användaren eller låset finns inte längre.")
    refs = entry.options.get("door_access", [])
    ref = next((r for r in refs if r["id"] == pid), None)
    slot = ref["slot"] if ref and ref["slot"] is not None else person["user_id"]
    target = {**person, "slot": slot}
    if physical:
        return target
    has_pin_slot = ref is not None and ref["slot"] is not None
    if not has_pin_slot and not allow_new:
        raise PersonError("not_found", "Användaren har ingen PIN-plats på dörren.")
    owner = entry.options.get("managed_slots", {}).get(str(slot))
    if (owner not in (None, pid) or any(r["slot"] == slot and r["id"] != pid for r in refs)
            or (not has_pin_slot and slot in slot_claims(entry.options, hass.data.get(DOMAIN, {}).get(entry.entry_id)))):
        raise PersonError("slot_taken", f"Plats {slot} är upptagen på den valda dörren.")
    return target


def with_access(options, person, *, pin=False):
    refs = options.get("door_access", [])
    ref = next((r for r in refs if r["id"] == person["id"]), None)
    if ref is None:
        return {**options, "door_access": [*refs, {"id": person["id"], "slot": person["slot"] if pin else None}]}
    if pin and ref["slot"] is None:
        return {**options, "door_access": [{**r, "slot": person["slot"]} if r["id"] == person["id"] else r for r in refs]}
    return options
