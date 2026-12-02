"""Identify supported Nimly locks in a Zigbee2MQTT bridge inventory."""
from __future__ import annotations

from collections import Counter
import json
import re

from homeassistant.components import mqtt
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import DEFAULT_BASE_TOPIC, DOMAIN, SIGNAL_UPDATE
from .safe_data import exposed_properties


def base_topic(entry):
    return entry.data.get("base_topic", DEFAULT_BASE_TOPIC).strip("/")


def lock_name(entry):
    return entry.data.get("friendly_name") or "Huvudentré"  # Pre-discovery pilot entry


def lock_id(entry):
    return "huvudentre" if entry.data.get("legacy") or not entry.data.get("ieee_address") else entry.data["ieee_address"]


def is_mqtt_lock_device(hass, device_id):
    return any(entity.platform == "mqtt" and entity.entity_id.startswith("lock.") and entity.device_id == device_id
               for entity in er.async_entries_for_device(er.async_get(hass), device_id, include_disabled_entities=True))


def mqtt_device_id(hass, entry):
    """Resolve the device page for this door independently of lock commands."""
    override = entry.options.get("mqtt_link_device_id")
    if override and is_mqtt_lock_device(hass, override):
        return override
    ieee = entry.data.get("ieee_address")
    if not ieee:
        return None
    ieee = ieee.lower()
    entities = er.async_get(hass)
    entity_id = entities.async_get_entity_id("lock", "mqtt", f"{ieee}_lock_{base_topic(entry)}")
    if entity_id and (entity := entities.async_get(entity_id)) and entity.device_id:
        return entity.device_id

    # Discovery may publish an endpoint-specific lock or override its unique ID.
    identifier = ("mqtt", f"zigbee2mqtt_{ieee}")
    registry = dr.async_get(hass)
    if hasattr(registry, "async_get_device_by_identifier"):
        matches = [device for broker in hass.config_entries.async_entries("mqtt")
                   if (device := registry.async_get_device_by_identifier(identifier, broker.entry_id))]
        return matches[0].id if len(matches) == 1 else None
    # Older Home Assistant registries have globally unique identifiers.
    device = registry.async_get_device(identifiers={identifier})
    return device.id if device else None


def supports_pin(metadata):
    return (metadata.get("model_id") in ("NimlyCode", "NimlyCodePRO") and bool(metadata.get("supported"))
            and metadata.get("writable_pin", False))


def door_endpoint(endpoints):
    """Only address an endpoint explicitly advertising the Door Lock server."""
    if not isinstance(endpoints, dict):
        return None
    matches = []
    for key, endpoint in endpoints.items():
        if not isinstance(key, str) or not re.fullmatch(r"[0-9]{1,3}", key) or not 1 <= int(key) <= 240:
            continue
        clusters = endpoint.get("clusters") if isinstance(endpoint, dict) else None
        inputs = clusters.get("input") if isinstance(clusters, dict) else None
        if isinstance(inputs, list) and "closuresDoorLock" in inputs:
            matches.append(int(key))
    return matches[0] if len(matches) == 1 else None


def inventory(payload):
    """Return None for malformed messages and an empty mapping for an empty inventory."""
    if not isinstance(payload, list):
        return None
    rows = [r for r in payload if isinstance(r, dict) and isinstance(r.get("friendly_name"), str)
            and isinstance(r.get("ieee_address"), str)]
    names = Counter(r["friendly_name"] for r in rows)
    addresses = Counter(r["ieee_address"].lower() for r in rows)
    devices = {}
    for row in rows:
        name = row["friendly_name"]
        ieee = row["ieee_address"].lower()
        definition = row.get("definition") or {}
        if (names[name] != 1 or addresses[ieee] != 1 or not re.fullmatch(r"0x[0-9a-f]{16}", ieee)
                or not name or any(c in name for c in ("+", "#", "\x00")) or name.split("/")[0] == "bridge"
                or row.get("disabled") or row.get("supported") is not True or not isinstance(definition, dict)):
            continue
        model = row.get("model_id")
        if not isinstance(model, str) or not model.lower().startswith("nimly"):
            continue
        exposes = definition.get("exposes")
        if not isinstance(exposes, list) or not any(isinstance(e, dict) and e.get("type") == "lock" for e in exposes):
            continue
        devices[ieee] = {
            "ieee_address": ieee, "friendly_name": name,
            "model_id": model, "model": str(definition.get("model") or "")[:80],
            "vendor": str(definition.get("vendor") or "")[:80], "supported": True,
            "interview_state": str(row.get("interview_state") or "")[:40],
            "exposes": exposed_properties(exposes), "door_endpoint": door_endpoint(row.get("endpoints")),
            "writable_pin": any(isinstance(e, dict) and e.get("property") == "pin_code"
                                and type(e.get("access")) is int and e["access"] & 2 for e in exposes),
        }
    return devices


def configured_lock(entries, base, device):
    for entry in entries:
        if base_topic(entry) != base or entry.data.get("discovery_only"):
            continue
        if entry.data.get("ieee_address") == device["ieee_address"]:
            return entry
        if not entry.data.get("ieee_address") and device["friendly_name"] == lock_name(entry) and device["model_id"] == "NimlyCodePRO":
            return entry
    return None


def discovery_status(hass, entry):
    entries = hass.config_entries.async_entries(DOMAIN)
    state = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    base = base_topic(entry)
    available = [device for device in state.get("inventory", {}).values()
                 if not configured_lock(entries, base, device)]
    return {
        "inventory_received": "inventory" in state,
        "available_devices": [{k: d[k] for k in ("ieee_address", "friendly_name", "model_id")} for d in available],
        "added_devices": [{"entry_id": e.entry_id, "friendly_name": lock_name(e)}
                          for e in entries if not e.data.get("discovery_only")],
    }

async def async_watch_devices(hass, entry, state, receive_state=None):
    """Follow discovery and subscribe only to the current topic of an added lock."""
    base = base_topic(entry)
    topic = None
    unsubscribe = None
    generation = 0

    @callback
    def select_topic(devices):
        nonlocal topic, unsubscribe, generation
        ieee = entry.data.get("ieee_address")
        if not ieee and entry.data.get("legacy"):
            # Earlier versions only accepted the Code Pro on this exact topic.
            ieee = next((addr for addr, d in devices.items() if d["friendly_name"] == lock_name(entry)
                         and d["model_id"] == "NimlyCodePRO"), None)
        device = devices.get(ieee)
        renamed = device and lock_name(entry) != device["friendly_name"]
        if device and (entry.data.get("ieee_address") != ieee or renamed
                       or entry.data.get("model_id") != device["model_id"]):
            hass.config_entries.async_update_entry(entry, title=device["friendly_name"], data={
                **entry.data, "ieee_address": ieee, "friendly_name": device["friendly_name"], "model_id": device["model_id"]})
            if renamed:
                registry = dr.async_get(hass)
                registered = registry.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
                if registered:
                    registry.async_update_device(registered.id, name=device["friendly_name"])
        new_topic = f"{base}/{device['friendly_name']}" if device else None
        if new_topic == topic:
            if unsubscribe:
                state["lock"]["metadata"] = device
                async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
            return
        generation += 1
        revision = generation
        topic = new_topic
        if unsubscribe:
            unsubscribe()
            unsubscribe = None
        state["lock"] = {"metadata": {}, "telemetry": {}}
        async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
        if not topic:
            return

        @callback
        def receive(msg):
            if revision == generation and not state.get("unloading"):
                receive_state(msg)

        async def subscribe():
            nonlocal unsubscribe, topic
            if revision != generation or state.get("unloading"):
                return
            try:
                cancel = await mqtt.async_subscribe(hass, new_topic, receive)
            except Exception:
                if revision == generation:
                    topic = None
                    state["lock"]["metadata"] = {}
                raise
            if revision != generation or state.get("unloading"):
                cancel()
            else:
                unsubscribe = cancel
                state["lock"]["metadata"] = state["inventory"][ieee]
                async_dispatcher_send(hass, f"{SIGNAL_UPDATE}_{entry.entry_id}")
        hass.async_create_task(subscribe())

    @callback
    def receive_inventory(msg):
        if state.get("unloading"):
            return
        try:
            devices = inventory(json.loads(msg.payload))
        except (ValueError, TypeError):
            return
        if devices is not None:
            state["inventory"] = devices
            if receive_state is not None:
                select_topic(devices)

    entry.async_on_unload(await mqtt.async_subscribe(hass, f"{base}/bridge/devices", receive_inventory))
    entry.async_on_unload(lambda: unsubscribe() if unsubscribe else None)
