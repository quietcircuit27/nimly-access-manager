"""Configure Zigbee2MQTT discovery and profiles for individual locks."""
from __future__ import annotations

from uuid import uuid4
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from .const import DEFAULT_BASE_TOPIC, DOMAIN
from .devices import base_topic, configured_lock
from .pin_ops import get_runtime, submit
from .profiles import managed_status
from .enrollment import profile_has_credentials
from .slot_allocator import allocate_slot


class NimlyAccessManagerConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return NimlyOptionsFlow()

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            base = user_input["base_topic"].strip().strip("/")
            if not base or "+" in base or "#" in base:
                errors["base"] = "invalid_base"
            else:
                await self.async_set_unique_id("nimly_access_manager")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Nimly Access Manager · {base}",
                    data={"base_topic": base, "discovery_only": True},
                )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required("base_topic", default=DEFAULT_BASE_TOPIC): str}),
            errors=errors,
        )

    async def async_step_import(self, user_input):
        """Add a lock selected by an admin from the current bridge inventory."""
        source = self.hass.config_entries.async_get_entry(user_input["entry_id"])
        if source is None or source.domain != DOMAIN:
            return self.async_abort(reason="device_unavailable")
        base = base_topic(source)
        ieee = user_input["ieee_address"]
        await self.async_set_unique_id(f"{base}/{ieee}")
        self._abort_if_unique_id_configured()
        state = get_runtime(self.hass, source) or {}
        device = state.get("inventory", {}).get(ieee)
        if device is None:
            return self.async_abort(reason="device_unavailable")
        if configured_lock(self.hass.config_entries.async_entries(DOMAIN), base, device):
            return self.async_abort(reason="already_configured")
        return self.async_create_entry(title=device["friendly_name"], data={
            "base_topic": base, "ieee_address": ieee, "friendly_name": device["friendly_name"], "model_id": device["model_id"]})


class NimlyOptionsFlow(config_entries.OptionsFlow):
    """Native HA configuration wizard for identity mappings, no lock writes."""

    def _profiles(self):
        return list(self.config_entry.options.get("profiles", []))

    def _choices(self):
        return {p["id"]: f'{p["name"]} (plats {p["slot"]}; {managed_status(self.config_entry.options, p)})' for p in self._profiles()}

    def _store(self, profiles):
        # Preserve other options for forwards compatibility.
        return self.async_create_entry(title="", data={**self.config_entry.options, "profiles": profiles})

    async def async_step_init(self, user_input=None):
        if self.config_entry.data.get("discovery_only"):
            return self.async_abort(reason="select_lock_in_panel")
        actions = {"add": "Lägg till profil", "pin_add": "Programmera PIN på vald plats", "pin_delete": "Radera PIN på vald plats"}
        if self._profiles():
            actions.update({"profile_pin_add": "Profil: skapa eller byt PIN", "profile_pin_delete": "Profil: återkalla PIN"})
        if self._profiles():
            actions.update({"edit": "Redigera profil", "remove": "Ta bort profil"})
        if user_input:
            return await getattr(self, f'async_step_{user_input["operation"]}')()
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({vol.Required("operation"): vol.In(actions)}),
        )

    def _profile_schema(self, profile=None):
        profile = profile or {}
        fields = {
            vol.Required("name", default=profile.get("name", "")): vol.All(str, vol.Length(min=1, max=60)),
            vol.Required("category", default=("family" if profile.get("category") == "other" else profile.get("category", "family"))): vol.In({
                "family": "Användare", "guest": "Gäst", "service": "Service"
            }),
        }
        person = profile.get("person_entity_id")
        if person:
            fields[vol.Optional("person_entity_id", default=person)] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain="person")
            )
        else:
            fields[vol.Optional("person_entity_id")] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain="person")
            )
        return vol.Schema(fields)

    def _validate(self, data, exclude_id=None):
        if not data["name"].strip():
            return {"base": "empty_name"}
        if exclude_id is None and allocate_slot(data["category"], self.config_entry.options) is None:
            return {"base": "slot_taken"}
        return {}

    async def async_step_add(self, user_input=None):
        errors = {}
        if user_input is not None:
            errors = self._validate(user_input)
            if not errors:
                profile = {
                    "id": uuid4().hex,
                    "name": user_input["name"].strip(),
                    "slot": allocate_slot(user_input["category"], self.config_entry.options),
                    "category": user_input["category"],
                    "person_entity_id": user_input.get("person_entity_id") or None,
                }
                return self._store([*self._profiles(), profile])
        return self.async_show_form(step_id="add", data_schema=self._profile_schema(), errors=errors)

    async def async_step_edit(self, user_input=None):
        if not self._profiles():
            return self.async_abort(reason="no_profiles")
        if user_input:
            self._selected = user_input["profile_id"]
            return await self.async_step_edit_details()
        return self.async_show_form(
            step_id="edit",
            data_schema=vol.Schema({vol.Required("profile_id"): vol.In(self._choices())}),
        )

    async def async_step_edit_details(self, user_input=None):
        current = next((p for p in self._profiles() if p["id"] == self._selected), None)
        if current is None:
            return self.async_abort(reason="no_profiles")
        errors = {}
        if user_input is not None:
            errors = self._validate(user_input, self._selected)
            if not errors:
                updated = dict(current)
                updated.update({
                    "name": user_input["name"].strip(),
                    "slot": current["slot"],
                    "category": user_input["category"],
                    "person_entity_id": user_input.get("person_entity_id") or None,
                })
                return self._store([updated if p["id"] == self._selected else p for p in self._profiles()])
        return self.async_show_form(
            step_id="edit_details", data_schema=self._profile_schema(current), errors=errors
        )

    async def async_step_remove(self, user_input=None):
        if not self._profiles():
            return self.async_abort(reason="no_profiles")
        if user_input:
            self._selected = user_input["profile_id"]
            return await self.async_step_remove_confirm()
        return self.async_show_form(
            step_id="remove",
            data_schema=vol.Schema({vol.Required("profile_id"): vol.In(self._choices())}),
        )

    async def async_step_remove_confirm(self, user_input=None):
        if user_input is not None:
            if not user_input["confirm"]:
                return self.async_abort(reason="cancelled")
            profile = next(p for p in self._profiles() if p["id"] == self._selected)
            if profile_has_credentials(self.config_entry.options, profile["id"]):
                return self.async_abort(reason="physical_access_remaining")
            if str(profile["slot"]) in self.config_entry.options.get("managed_slots", {}):
                return self.async_abort(reason="revoke_pin_before_removing_profile")
            return self._store([p for p in self._profiles() if p["id"] != self._selected])
        return self.async_show_form(
            step_id="remove_confirm",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
        )

    async def async_step_pin_add(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "confirmation_required"
            else:
                error = await submit(self.hass, self.config_entry, int(user_input["slot"]), "add", user_input["pin"])
                if error is None:
                    return self.async_abort(reason="pin_submitted")
                errors["base"] = error
        return self.async_show_form(
            step_id="pin_add", errors=errors,
            data_schema=vol.Schema({
                vol.Required("slot"): vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
                vol.Required("pin"): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
                vol.Required("confirm", default=False): bool,
            }),
        )

    async def async_step_pin_delete(self, user_input=None):
        runtime = get_runtime(self.hass, self.config_entry)
        slots = sorted(runtime.get("test_slots", set())) if runtime else []
        managed = {int(slot) for slot in self.config_entry.options.get("managed_slots", {})}
        slots = [slot for slot in slots if slot not in managed]
        if not slots:
            return self.async_abort(reason="no_test_slots")
        errors = {}
        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "confirmation_required"
            else:
                error = await submit(self.hass, self.config_entry, int(user_input["slot"]), "delete")
                if error is None:
                    return self.async_abort(reason="pin_submitted")
                errors["base"] = error
        return self.async_show_form(
            step_id="pin_delete", errors=errors,
            data_schema=vol.Schema({
                vol.Required("slot"): vol.In({str(v): f"Plats {v}" for v in slots}),
                vol.Required("confirm", default=False): bool,
            }),
        )

    async def async_step_profile_pin_add(self, user_input=None):
        """One profile-selected write; slot is NOT independently user-editable."""
        if not self._profiles():
            return self.async_abort(reason="no_profiles")
        errors = {}
        if user_input is not None:
            profile = next((p for p in self._profiles() if p["id"] == user_input["profile_id"]), None)
            if profile is None:
                errors["base"] = "no_profiles"
            elif not user_input.get("confirm"):
                errors["base"] = "confirmation_required"
            else:
                error = await submit(self.hass, self.config_entry, profile["slot"], "add", user_input["pin"], profile_id=profile["id"])
                if error is None:
                    return self.async_abort(reason="pin_submitted")
                errors["base"] = error
        return self.async_show_form(
            step_id="profile_pin_add", errors=errors,
            data_schema=vol.Schema({
                vol.Required("profile_id"): vol.In(self._choices()),
                vol.Required("pin"): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
                vol.Required("confirm", default=False): bool,
            }),
        )

    async def async_step_profile_pin_delete(self, user_input=None):
        """Only allow deleting a slot positively acknowledged as owned by the selected profile."""
        profiles = {p["id"]: p for p in self._profiles()}
        managed = self.config_entry.options.get("managed_slots", {})
        candidates = {p["id"]: f'{p["name"]} (plats {p["slot"]})'
                      for p in profiles.values() if managed.get(str(p["slot"])) == p["id"]}
        if not candidates:
            return self.async_abort(reason="no_managed_profiles")
        errors = {}
        if user_input is not None:
            profile = profiles.get(user_input["profile_id"])
            if profile is None or profile["id"] not in candidates:
                errors["base"] = "not_managed_profile"
            elif not user_input.get("confirm"):
                errors["base"] = "confirmation_required"
            else:
                error = await submit(self.hass, self.config_entry, profile["slot"], "delete", profile_id=profile["id"])
                if error is None:
                    return self.async_abort(reason="pin_submitted")
                errors["base"] = error
        return self.async_show_form(
            step_id="profile_pin_delete", errors=errors,
            data_schema=vol.Schema({
                vol.Required("profile_id"): vol.In(candidates),
                vol.Required("confirm", default=False): bool,
            }),
        )
