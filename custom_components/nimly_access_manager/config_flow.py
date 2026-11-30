"""Configure Zigbee2MQTT discovery and manage PINs for existing users."""
from __future__ import annotations

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from .const import DEFAULT_BASE_TOPIC, DOMAIN
from .devices import base_topic, configured_lock
from .pin_ops import get_runtime, submit
from .people import PersonError, credential_target, door_profiles, people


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
    """Select an existing application user when managing a PIN from HA settings."""

    def _legacy_pin_slots(self):
        options = self.config_entry.options
        used = {p["user_id"] for p in people(self.hass).values()}
        used.update(ref["slot"] for ref in options.get("door_access", []))
        used.update(int(slot) for slot in options.get("managed_slots", {}))
        return sorted(set(options.get("test_slots", [])) - used)

    async def async_step_init(self, user_input=None):
        if self.config_entry.data.get("discovery_only"):
            return self.async_abort(reason="select_lock_in_panel")
        actions = {}
        if people(self.hass):
            actions.update(profile_pin_add="Programmera användarens PIN", profile_pin_delete="Återkalla användarens PIN")
        if self._legacy_pin_slots():
            actions["pin_delete"] = "Radera äldre PIN utan användare"
        if not actions:
            return self.async_abort(reason="no_profiles")
        if user_input and user_input["operation"] in actions:
            return await getattr(self, f'async_step_{user_input["operation"]}')()
        return self.async_show_form(step_id="init", data_schema=vol.Schema({vol.Required("operation"): vol.In(actions)}))

    async def async_step_pin_delete(self, user_input=None):
        slots = self._legacy_pin_slots()
        if not slots:
            return self.async_abort(reason="no_test_slots")
        errors = {}
        if user_input:
            slot = int(user_input["slot"])
            if not user_input["confirm"]:
                errors["base"] = "confirmation_required"
            elif slot not in slots:
                errors["base"] = "not_test_slot"
            else:
                error = await submit(self.hass, self.config_entry, slot, "delete")
                if not error:
                    return self.async_abort(reason="pin_submitted")
                errors["base"] = error
        return self.async_show_form(step_id="pin_delete", errors=errors, data_schema=vol.Schema({
            vol.Required("slot"): vol.In({str(n): str(n) for n in slots}), vol.Required("confirm", default=False): bool,
        }))

    async def async_step_profile_pin_add(self, user_input=None):
        """One profile-selected write; slot is NOT independently user-editable."""
        choices = {}
        for person in people(self.hass).values():
            try:
                target = credential_target(self.hass, self.config_entry, person["id"], allow_new=True)
            except PersonError:
                continue
            choices[person["id"]] = f'{person["name"]} (ID {person["user_id"]}, PIN-plats {target["slot"]})'
        if not choices:
            return self.async_abort(reason="no_eligible_people")
        errors = {}
        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "confirmation_required"
            else:
                try:
                    target = credential_target(self.hass, self.config_entry, user_input["profile_id"], allow_new=True)
                    error = await submit(self.hass, self.config_entry, target["slot"], "add", user_input["pin"], profile_id=target["id"])
                except PersonError as exc:
                    error = exc.code
                if not error:
                    return self.async_abort(reason="pin_submitted")
                errors["base"] = error
        return self.async_show_form(
            step_id="profile_pin_add", errors=errors,
            data_schema=vol.Schema({
                vol.Required("profile_id"): vol.In(choices),
                vol.Required("pin"): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
                vol.Required("confirm", default=False): bool,
            }),
        )

    async def async_step_profile_pin_delete(self, user_input=None):
        """Only allow deleting a slot positively acknowledged as owned by the selected profile."""
        profiles = {p["id"]: p for p in door_profiles(self.hass, self.config_entry)}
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
