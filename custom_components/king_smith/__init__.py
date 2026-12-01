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
    # Options the control platforms were last set up with. The platforms
    # read their options from here, not from entry.options, so this is
    # exactly what the current control entities reflect.
    options: dict
    # Serializes reloads of platforms (options, capability, protocol).
    controls_lock: asyncio.Lock
    # Platforms whose last reload did not complete (failed or raised): their
    # entities may not match the options. Reloaded with the next options
    # update even if the options look unchanged.
    incomplete_platforms: set[Platform]
    # Protocol (ProtocolType value) the protocol-dependent platforms were
    # last set up with.
    platform_protocol: str
    # Platforms to reload once facts learned on connecting changed them, and
    # the one task doing it (see _async_schedule_platform_refresh).
    pending_refresh: set[Platform]
    refresh_task: asyncio.Task[None] | None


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
        previous = integration_data["options"]
        incomplete = set(integration_data["incomplete_platforms"])
        # The listener also fires for entry.data updates (learned BLE name,
        # capability, protocol); reloading the controls then would interrupt
        # a running walk.
        if _control_options(options) == _control_options(previous) and not incomplete:
            integration_data["options"] = options
            return
        if not _controls_reloadable(entry, integration_data):
            return
        # The platforms set up from this snapshot.
        integration_data["options"] = options
        reloaded = False
        try:
            reloaded = await _async_reload_platforms(
                hass, entry, integration_data, CONTROL_PLATFORMS | incomplete
            )
        finally:
            if not reloaded:
                # The old controls (partly) remain; the next update retries
                # (incomplete_platforms forces it even if the options are
                # switched back meanwhile).
                integration_data["options"] = previous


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
    platforms: set[Platform] | frozenset[Platform],
) -> bool:
    """Set up ``platforms`` again; return whether that completed.

    Keeps the coordinator and its BLE connection. Call with controls_lock
    held. Until it completes, the platforms count as incomplete (see
    incomplete_platforms), also if it raises.
    """
    protocol = _protocol_value(integration_data["device"])
    if PROTOCOL_PLATFORMS & platforms and _protocol_changes_entities(
        integration_data["platform_protocol"], protocol
    ):
        # platform_protocol holds for all of them, so set them all up with it.
        platforms = platforms | PROTOCOL_PLATFORMS
    ordered = [platform for platform in PLATFORMS if platform in platforms]
    integration_data["incomplete_platforms"].update(ordered)
    if not await hass.config_entries.async_unload_platforms(entry, ordered):
        _LOGGER.warning("Could not unload the %s platforms; not reloading them", ordered)
        return False
    if PROTOCOL_PLATFORMS & platforms:
        # What the platforms set up below see.
        integration_data["platform_protocol"] = protocol
    await hass.config_entries.async_forward_entry_setups(entry, ordered)
    integration_data["incomplete_platforms"].difference_update(ordered)
    return True


@callback
def _async_schedule_platform_refresh(
    hass: HomeAssistant,
    entry: ConfigEntry,
    integration_data: WalkingPadIntegrationData,
    platforms: frozenset[Platform],
) -> None:
    """Reload ``platforms`` soon, after facts learned on connecting changed.

    One task serves all such facts (capability, protocol): learned on the
    same connection, they cost one reload of the union of their platforms.
    Not an entry task: unloading the platforms may cancel those. An unload
    meanwhile is caught by the state and shutdown checks.
    """
    integration_data["pending_refresh"].update(platforms)
    task = integration_data["refresh_task"]
    if task is None or task.done():
        integration_data["refresh_task"] = hass.async_create_task(
            _async_refresh_platforms(hass, entry, integration_data),
            f"king_smith refresh platforms {entry.entry_id}",
        )


async def _async_refresh_platforms(
    hass: HomeAssistant, entry: ConfigEntry, integration_data: WalkingPadIntegrationData
) -> None:
    """Reload the pending platforms once the entry has finished setting up.

    The first connection can complete while platforms are still being set
    up; unloading them then would fail, so wait for LOADED first. An entry
    that is unloaded meanwhile (state other than in progress) needs nothing:
    its next setup reads the stored capability and protocol. Platforms that
    become pending while a reload runs are picked up by the next round.
    """
    while entry.state is ConfigEntryState.SETUP_IN_PROGRESS:
        await asyncio.sleep(1)
    while integration_data["pending_refresh"]:
        async with integration_data["controls_lock"]:
            platforms = set(integration_data["pending_refresh"])
            integration_data["pending_refresh"].clear()
            if not _controls_reloadable(entry, integration_data):
                return
            await _async_reload_platforms(hass, entry, integration_data, platforms)


def _protocol_value(device: WalkingPad) -> str:
    """Return the protocol the device currently uses, as ProtocolType value."""
    return getattr(device.protocol, "value", None) or "unknown"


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
    """Remember the protocol; add or drop protocol-specific entities.

    The platforms were set up with the stored protocol, or UNKNOWN for a new
    entry without a telling name. If the connection used another one (a
    stale stored protocol, or the first probe of e.g. an FTMS device without
    a KingSmith name) that changes the entities, reload the platforms it
    affects, once, like for the capability; the connection stays.
    """
    if integration_data["coordinator"].shutting_down:
        return
    _async_store_protocol(hass, entry, protocol)
    if _protocol_changes_entities(integration_data["platform_protocol"], protocol):
        _LOGGER.info(
            "%s: protocol is %s, not %s; updating the entities",
            entry.title,
            protocol,
            integration_data["platform_protocol"],
        )
        _async_schedule_platform_refresh(
            hass, entry, integration_data, PROTOCOL_PLATFORMS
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

    integration_data: WalkingPadIntegrationData = {
        "device": walkingpad_device,
        "coordinator": coordinator,
        "options": dict(entry.options),
        "controls_lock": asyncio.Lock(),
        "incomplete_platforms": set(),
        "platform_protocol": _protocol_value(walkingpad_device),
        "pending_refresh": set(),
        "refresh_task": None,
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
