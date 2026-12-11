"""The walkingpad integration."""

from __future__ import annotations

import asyncio
import logging
from typing import TypedDict

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_BLE_NAME,
    CONF_IDLE_DISCONNECT_MINUTES,
    CONF_MAC,
    CONF_NAME,
    CONF_PROTOCOL,
    CONF_REMOTE_CONTROL_ENABLED,
    CONF_TELEMETRY_ONLY,
    DEFAULT_IDLE_DISCONNECT_MINUTES,
    DOMAIN,
)
from .coordinator import WalkingPadCoordinator
from .walkingpad import WalkingPad

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.BUTTON,
]
# Platforms whose entities depend on the options or the remote-control
# capability.
CONTROL_PLATFORMS: frozenset[Platform] = frozenset(
    {Platform.SWITCH, Platform.NUMBER, Platform.BUTTON}
)
# Platforms whose entities depend on the protocol (FTMS / Sperax sensors,
# Sperax incline and vibration).
PROTOCOL_PLATFORMS: frozenset[Platform] = frozenset({Platform.SENSOR, Platform.NUMBER})
# Protocols that add entities; any other protocol gets the common set only.
_PROTOCOLS_WITH_EXTRA_ENTITIES = frozenset({"ftms", "sperax"})


class WalkingPadIntegrationData(TypedDict):
    """A type to represent the data stored by the integration per config entry."""

    device: WalkingPad
    coordinator: WalkingPadCoordinator
    # What the platforms were last set up with. They read both from here,
    # not from entry.options or the device, so their entities match these
    # values even if the live ones change while a reload is running.
    options: dict
    protocol: str  # ProtocolType value, see _startup_protocol
    # The protocol the platforms should have: the startup one until a
    # connection succeeds, then that connection's. Never the library's live
    # value, which may be a protocol it is only probing.
    confirmed_protocol: str
    # Serializes platform reloads (options, capability, protocol) and the
    # unload.
    controls_lock: asyncio.Lock


_LOGGER = logging.getLogger(__name__)


def _control_options(options: dict) -> dict:
    """Return the options that decide which control entities exist."""
    return {k: v for k, v in options.items() if k != CONF_IDLE_DISCONNECT_MINUTES}


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update options and reload platforms.

    The platforms reloaded here are the ones whose entity set depends on
    options (specifically `remote_control_enabled`). The button platform
    is in this list so the Stop button appears / disappears alongside
    the belt switch when the user toggles remote-control.
    """
    integration_data: WalkingPadIntegrationData | None = hass.data[DOMAIN].get(
        entry.entry_id
    )
    if integration_data is None:
        return
    if dict(entry.options) != integration_data["options"]:
        # Takes the latest entry.options, whatever the cache says.
        _apply_idle_disconnect(integration_data["coordinator"], entry)
    # At once, not after the reload: control entities that survive a failed
    # or still running reload must not move the belt any more.
    _apply_remote_control_option(integration_data["device"], entry)
    # Compare under the lock, with the options read there: a reload still in
    # progress (an earlier change, or a capability refresh) may set up other
    # options than the cache held before it. Every change fires this
    # listener, and the lock runs them in order, so the last one leaves the
    # controls matching the latest options.
    async with integration_data["controls_lock"]:
        options = dict(entry.options)
        # The listener also fires for entry.data updates (learned BLE name,
        # capability, protocol); reloading the controls then would interrupt
        # a running walk.
        if _control_options(options) == _control_options(integration_data["options"]):
            integration_data["options"] = options
            return
        if _controls_reloadable(entry, integration_data):
            await _async_reload_platforms(
                hass, entry, integration_data, CONTROL_PLATFORMS, options
            )


def _controls_reloadable(
    entry: ConfigEntry, integration_data: WalkingPadIntegrationData
) -> bool:
    """Whether the control platforms may be reloaded now.

    Check with controls_lock held: async_unload_entry holds it while
    unloading, and afterwards the entry is no longer LOADED.
    """
    return (
        entry.state is ConfigEntryState.LOADED
        and not integration_data["coordinator"].shutting_down
    )


async def _async_reload_platforms(
    hass: HomeAssistant,
    entry: ConfigEntry,
    integration_data: WalkingPadIntegrationData,
    platforms: frozenset[Platform],
    options: dict | None = None,
) -> None:
    """Set up ``platforms`` again with ``options`` and the current protocol.

    ``options`` defaults to the ones in use. If the protocol changed which
    entities exist, all protocol-dependent platforms are reloaded. Keeps the
    coordinator and its BLE connection. Call with controls_lock held.

    Not handled: Home Assistant logs a platform whose setup fails but does
    not report it here, so that platform lacks entities until the entry is
    reloaded. That is safe: the device checks the remote-control option for
    every belt command, whatever controls exist.
    """
    previous = integration_data["options"], integration_data["protocol"]
    protocol = integration_data["confirmed_protocol"]
    if _protocol_changes_entities(integration_data["protocol"], protocol):
        platforms = platforms | PROTOCOL_PLATFORMS
    # Before the first await: a protocol learned meanwhile is compared with
    # the one these platforms get (see _async_handle_protocol_learned).
    if options is not None:
        integration_data["options"] = options
    integration_data["protocol"] = protocol
    ordered = [platform for platform in PLATFORMS if platform in platforms]
    if not await hass.config_entries.async_unload_platforms(entry, ordered):
        _LOGGER.warning("Could not unload the %s platforms; not reloading them", ordered)
        # The old entities remain; the next options change tries again.
        integration_data["options"], integration_data["protocol"] = previous
        return
    await hass.config_entries.async_forward_entry_setups(entry, ordered)


@callback
def _async_schedule_platform_refresh(
    hass: HomeAssistant,
    entry: ConfigEntry,
    integration_data: WalkingPadIntegrationData,
    platforms: frozenset[Platform],
    *,
    protocol_only: bool = False,
) -> None:
    """Reload ``platforms`` after a fact learned on connecting changed them.

    Not an entry task: unloading the platforms may cancel those. An unload
    meanwhile is caught by the state and shutdown checks. See
    _async_refresh_platforms for ``protocol_only``.
    """
    hass.async_create_task(
        _async_refresh_platforms(
            hass, entry, integration_data, platforms, protocol_only=protocol_only
        ),
        f"king_smith refresh platforms {entry.entry_id}",
    )


async def _async_refresh_platforms(
    hass: HomeAssistant,
    entry: ConfigEntry,
    integration_data: WalkingPadIntegrationData,
    platforms: frozenset[Platform],
    *,
    protocol_only: bool = False,
) -> None:
    """Reload ``platforms`` once the entry has finished setting up.

    The first connection can complete while platforms are still being set
    up; unloading them then would fail, so wait for LOADED first. An entry
    that is unloaded meanwhile (state other than in progress) needs nothing:
    its next setup reads the stored capability and protocol.

    ``protocol_only``: the refresh is only for a learned protocol. Skip it
    if the platforms have the entities of the confirmed protocol by now,
    e.g. set up by a capability refresh or an earlier protocol refresh that
    held the lock before.
    """
    while entry.state is ConfigEntryState.SETUP_IN_PROGRESS:
        await asyncio.sleep(1)
    async with integration_data["controls_lock"]:
        if protocol_only and not _protocol_changes_entities(
            integration_data["protocol"], integration_data["confirmed_protocol"]
        ):
            return
        if _controls_reloadable(entry, integration_data):
            await _async_reload_platforms(hass, entry, integration_data, platforms)


def _startup_protocol(entry: ConfigEntry, device: WalkingPad) -> str:
    """Return the protocol (ProtocolType value) to set the platforms up with first.

    Call before the first connection: the device's (from its name, or the
    stored one handed to the library); if it has none, the stored one.
    """
    protocol = getattr(device.protocol, "value", None)
    if protocol and protocol != "unknown":
        return protocol
    return entry.data.get(CONF_PROTOCOL) or "unknown"


def _protocol_changes_entities(old: str, new: str) -> bool:
    """Whether platforms set up for protocol ``old`` lack or have extra entities for ``new``."""
    return old != new and bool({old, new} & _PROTOCOLS_WITH_EXTRA_ENTITIES)


@callback
def _apply_remote_control_option(device: WalkingPad, entry: ConfigEntry) -> None:
    """Let the device refuse belt commands while the option is off."""
    device.set_remote_control_enabled(
        entry.options.get(CONF_REMOTE_CONTROL_ENABLED, False)
    )


@callback
def _apply_idle_disconnect(
    coordinator: WalkingPadCoordinator, entry: ConfigEntry
) -> None:
    """Hand the idle-disconnect option to the coordinator."""
    coordinator.set_idle_disconnect_minutes(
        entry.options.get(CONF_IDLE_DISCONNECT_MINUTES, DEFAULT_IDLE_DISCONNECT_MINUTES)
    )


def _advertised_name(hass: HomeAssistant, address: str) -> str | None:
    """Return the name the treadmill advertises, if HA has seen it.

    HA merges the scan response into its service info, so this can know
    the name while the BLEDevice handed out still has none.
    """
    info = bluetooth.async_last_service_info(hass, address, connectable=True)
    if info is None or not info.name or info.name == info.address:
        return None
    return info.name


@callback
def _async_store_ble_name(
    hass: HomeAssistant, entry: ConfigEntry, ble_name: str | None
) -> None:
    """Remember the advertised name for protocol detection.

    After a restart the proxy often hands over a nameless BLEDevice, and the
    entry name is free text that need not match a protocol prefix.
    """
    if ble_name and ble_name != entry.data.get(CONF_BLE_NAME):
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_BLE_NAME: ble_name}
        )


@callback
def _async_store_protocol(
    hass: HomeAssistant, entry: ConfigEntry, protocol: str
) -> None:
    """Remember the protocol, so the next startup needs no probe connection.

    Only entry.data changes; the update listener reloads nothing for it.
    """
    if entry.data.get(CONF_PROTOCOL) != protocol:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PROTOCOL: protocol}
        )


@callback
def _async_handle_protocol_learned(
    hass: HomeAssistant,
    entry: ConfigEntry,
    integration_data: WalkingPadIntegrationData,
    protocol: str,
) -> None:
    """Remember the protocol a successful connection used; fix the entities.

    Called for every successful connection. The platforms may have been set
    up with another protocol: UNKNOWN for a new entry without a telling
    name, a stale stored one, or an earlier connection's. If the confirmed
    protocol has other entities (e.g. the first probe of an FTMS device
    without a KingSmith name), reload the platforms it affects; the
    connection stays.
    """
    if integration_data["coordinator"].shutting_down:
        return
    integration_data["confirmed_protocol"] = protocol
    _async_store_protocol(hass, entry, protocol)
    if _protocol_changes_entities(integration_data["protocol"], protocol):
        _LOGGER.info(
            "%s: protocol is %s, not %s; updating the entities",
            entry.title,
            protocol,
            integration_data["protocol"],
        )
        _async_schedule_platform_refresh(
            hass, entry, integration_data, PROTOCOL_PLATFORMS, protocol_only=True
        )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up walkingpad from a config entry."""

    hass.data.setdefault(DOMAIN, {})
    address = entry.data.get(CONF_MAC)

    ble_device = bluetooth.async_ble_device_from_address(
        hass, address, connectable=True
    )
    if ble_device is None:
        # Check if any HA scanner on:
        count_scanners = bluetooth.async_scanner_count(hass, connectable=True)
        if count_scanners < 1:
            raise ConfigEntryNotReady(
                "No bluetooth scanner detected. \
                Enable the bluetooth integration or ensure an esphome device \
                is running as a bluetooth proxy"
            )
        raise ConfigEntryNotReady(f"Could not find Walkingpad with address {address}")

    name = entry.data.get(CONF_NAME) or DOMAIN
    _async_migrate_entity_ids(hass, entry)
    _async_store_ble_name(hass, entry, _advertised_name(hass, address))
    walkingpad_device = WalkingPad(
        name,
        ble_device,
        entry.data.get(CONF_BLE_NAME),
        telemetry_only=entry.data.get(CONF_TELEMETRY_ONLY, False),
        protocol=entry.data.get(CONF_PROTOCOL),
    )
    coordinator = WalkingPadCoordinator(hass, walkingpad_device, entry.entry_id)
    _apply_idle_disconnect(coordinator, entry)
    _apply_remote_control_option(walkingpad_device, entry)

    startup_protocol = _startup_protocol(entry, walkingpad_device)
    integration_data: WalkingPadIntegrationData = {
        "device": walkingpad_device,
        "coordinator": coordinator,
        "options": dict(entry.options),
        "protocol": startup_protocol,
        "confirmed_protocol": startup_protocol,
        "controls_lock": asyncio.Lock(),
    }
    hass.data[DOMAIN][entry.entry_id] = integration_data

    @callback
    def _async_update_ble_device(
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        if coordinator.shutting_down:
            return
        walkingpad_device.update_ble_device(service_info.device)
        ble_name = _advertised_name(hass, address)
        if ble_name and ble_name != entry.data.get(CONF_BLE_NAME):
            walkingpad_device.set_ble_name(ble_name)
        _async_store_ble_name(hass, entry, ble_name)

    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass,
            _async_update_ble_device,
            bluetooth.BluetoothCallbackMatcher(address=address, connectable=True),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )
    )

    @callback
    def _async_remote_control_learned(supported: bool) -> None:
        """Remember the capability and show or hide the controls to match.

        The library knows it only after connecting (from the GATT layout),
        so the first connection of a new entry, or of an entry set up by an
        older version, may change which control entities exist. This
        happens once: afterwards the stored value applies from the start.
        Only the control platforms are reloaded; the connection stays.
        """
        if coordinator.shutting_down:
            return
        _LOGGER.info(
            "%s: remote control %s; updating the controls",
            entry.title,
            "supported" if supported else "not supported (telemetry only)",
        )
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_TELEMETRY_ONLY: not supported}
        )
        _async_schedule_platform_refresh(
            hass, entry, integration_data, CONTROL_PLATFORMS
        )

    walkingpad_device.register_capability_callback(_async_remote_control_learned)

    @callback
    def _async_protocol_learned(protocol: str) -> None:
        _async_handle_protocol_learned(hass, entry, integration_data, protocol)

    walkingpad_device.register_protocol_callback(_async_protocol_learned)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(async_update_options))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    data: WalkingPadIntegrationData | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    if data is None:
        unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    else:
        # Not while a reload of the control platforms runs, which could
        # otherwise unload the same platform twice.
        async with data["controls_lock"]:
            unload_ok = await hass.config_entries.async_unload_platforms(
                entry, PLATFORMS
            )
    if unload_ok:
        integration_data: WalkingPadIntegrationData | None = hass.data[DOMAIN].pop(
            entry.entry_id, None
        )
        # Shut the coordinator down so its reconnect task and BLE
        # disconnect callback don't leak across reloads — otherwise the
        # next coordinator's events fire 2x, 3x, … per reload.
        if integration_data is not None:
            # No new connects or commands (e.g. a stop waiting for a
            # reconnect) while and after the coordinator shuts down.
            integration_data["device"].close()
            await integration_data["coordinator"].async_shutdown()

    return unload_ok


# Entity_id migration, run on every setup (idempotent). Earlier versions of this integration registered
# entities with HA-auto-generated entity_ids derived from the localized
# friendly_name, leading to inconsistent / collision-prone IDs like
# `sensor.state`, `switch.stay_connected`, and `sensor.walkingpad_kalorienrate`
# (German). New installs use `_attr_suggested_object_id` to land on canonical
# English IDs from the start; this migration brings existing installs in line.
#
# Maps unique_id key → desired entity_id slug (no platform prefix).
_ENTITY_ID_MIGRATIONS: dict[str, str] = {
    "walkingpad_distance": "walkingpad_distance",
    "walkingpad_duration": "walkingpad_duration",
    "walkingpad_current_speed": "walkingpad_current_speed",
    "walkingpad_state": "walkingpad_state",
    "walkingpad_mode": "walkingpad_mode",
    "walkingpad_steps": "walkingpad_steps",
    "walkingpad_calories": "walkingpad_calories",
    "walkingpad_calories_per_hour": "walkingpad_calories_per_hour",
    "walkingpad_heart_rate": "walkingpad_heart_rate",
    "walkingpad_training_status": "walkingpad_training_status",
    "walkingpad_last_event": "walkingpad_last_event",
    "walkingpad_firmware_version": "walkingpad_firmware_version",
    "walkingpad_protocol": "walkingpad_protocol",
    "walkingpad_min_speed": "walkingpad_min_speed",
    "walkingpad_max_speed": "walkingpad_max_speed",
    "walkingpad_speed_increment": "walkingpad_speed_increment",
    "walkingpad_speed": "walkingpad_speed",
    "walkingpad_belt_switch": "walkingpad_belt",
    "walkingpad_stay_connected": "walkingpad_stay_connected",
    "walkingpad_connected": "walkingpad_connected",
}

# Translation_key migrations: collapse the manual/auto belt switch variants
# into a single `walkingpad_belt` so the friendly_name no longer carries a
# misleading mode suffix when the user changes preferred_mode.
_TRANSLATION_KEY_MIGRATIONS: dict[str, str] = {
    "walkingpad_belt_switch": "walkingpad_belt",
    "walkingpad_belt_switch_manual": "walkingpad_belt",
    "walkingpad_belt_switch_auto": "walkingpad_belt",
}


def _async_migrate_entity_ids(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Bring legacy entity_ids and translation_keys onto the new canonical scheme."""
    entity_registry = er.async_get(hass)
    mac = entry.data.get(CONF_MAC)
    if not mac:
        return

    entries = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    for registry_entry in entries:
        # Each unique_id is `{MAC}-{key}`. Pull the key.
        if not registry_entry.unique_id.startswith(f"{mac}-"):
            continue
        key = registry_entry.unique_id[len(mac) + 1 :]

        desired_slug = _ENTITY_ID_MIGRATIONS.get(key)
        if desired_slug is None:
            continue
        desired_entity_id = f"{registry_entry.domain}.{desired_slug}"

        new_translation_key = _TRANSLATION_KEY_MIGRATIONS.get(
            registry_entry.translation_key or "", registry_entry.translation_key
        )

        updates: dict[str, str] = {}
        if (
            registry_entry.entity_id != desired_entity_id
            and entity_registry.async_get(desired_entity_id) is None
        ):
            _LOGGER.info(
                "Migrating entity_id %s -> %s", registry_entry.entity_id, desired_entity_id
            )
            updates["new_entity_id"] = desired_entity_id
        if (
            new_translation_key is not None
            and registry_entry.translation_key != new_translation_key
        ):
            _LOGGER.info(
                "Migrating translation_key on %s: %s -> %s",
                registry_entry.entity_id,
                registry_entry.translation_key,
                new_translation_key,
            )
            updates["translation_key"] = new_translation_key

        if updates:
            try:
                entity_registry.async_update_entity(registry_entry.entity_id, **updates)
            except ValueError as err:
                # An orphan from a previous registration of the same device
                # may already occupy the canonical entity_id. Skipping the
                # rename here keeps the integration loadable; the orphan can
                # be cleaned up manually from Settings → Entities.
                _LOGGER.warning(
                    "Skipping entity_id migration for %s: %s",
                    registry_entry.entity_id,
                    err,
                )
