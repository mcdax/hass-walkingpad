"""Walkingpad number support."""

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfSpeed
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import WalkingPadIntegrationData
from .const import (
    CONF_PREFERRED_MODE,
    CONF_REMOTE_CONTROL_ENABLED,
    DEFAULT_PREFERRED_MODE,
    DOMAIN,
    PREFERRED_MODE_MANUAL,
    BeltState,
    ProtocolType,
)
from .coordinator import WalkingPadCoordinator
from .entity import (
    async_remove_stale_entities,
    walkingpad_device_info,
    walkingpad_unique_id,
)

SPEED_KEY = "walkingpad_speed"
VIBRATION_KEY = "walkingpad_vibration"
INCLINE_KEY = "walkingpad_incline"


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up the WalkingPad number."""

    entry_data: WalkingPadIntegrationData = hass.data[DOMAIN][entry.entry_id]
    # The options these controls are set up with (see async_update_options).
    options = entry_data["options"]
    remote_control_enabled = options.get(CONF_REMOTE_CONTROL_ENABLED, False)
    preferred_mode = options.get(CONF_PREFERRED_MODE, DEFAULT_PREFERRED_MODE)
    coordinator = entry_data["coordinator"]

    if not (
        remote_control_enabled
        and preferred_mode == PREFERRED_MODE_MANUAL
        and coordinator.walkingpad_device.supports_remote_control
    ):
        async_remove_stale_entities(
            hass, entry, "number", (SPEED_KEY, VIBRATION_KEY, INCLINE_KEY)
        )
        return

    entities: list[NumberEntity] = [WalkingPadSpeedNumberEntity(coordinator)]
    # Incline and vibration are Sperax P3 Max (WLT6200) features only.
    # The protocol these platforms are set up with (see sensor.py).
    if entry_data["protocol"] == ProtocolType.SPERAX.value:
        entities.append(WalkingPadInclineNumberEntity(coordinator))
        entities.append(WalkingPadVibrationNumberEntity(coordinator))

    async_add_entities(entities)


class WalkingPadSpeedNumberEntity(
    CoordinatorEntity[WalkingPadCoordinator], NumberEntity
):
    """Represent the WalkingPad speed number."""

    _attr_mode = NumberMode.AUTO
    # Native unit is km/h (what the belt speaks). The SPEED device class lets
    # HA convert the displayed min/max/step/value to the user's preferred unit
    # (e.g. mph on a US unit system, or a per-entity override) and convert the
    # value they set back to km/h before it reaches the device — matching how
    # the "Current speed" sensor already behaves. Note the conversion applies
    # to the whole scale, so the 0.5 km/h step lands on non-round mph values.
    _attr_device_class = NumberDeviceClass.SPEED
    _attr_native_unit_of_measurement = UnitOfSpeed.KILOMETERS_PER_HOUR
    _attr_has_entity_name = True
    _attr_translation_key = SPEED_KEY

    def __init__(self, coordinator: WalkingPadCoordinator) -> None:
        """Initialize the speed number."""
        super().__init__(coordinator)
        device = coordinator.walkingpad_device
        self._attr_unique_id = walkingpad_unique_id(device, SPEED_KEY)
        self._attr_suggested_object_id = SPEED_KEY
        self._attr_device_info = walkingpad_device_info(device)

    @property
    def native_min_value(self) -> float:
        """Return min speed from device capabilities (updates after connection)."""
        return self.coordinator.walkingpad_device.min_speed

    @property
    def native_max_value(self) -> float:
        """Return max speed from device capabilities (updates after connection)."""
        return self.coordinator.walkingpad_device.max_speed

    @property
    def native_step(self) -> float:
        """Return speed increment from device capabilities (updates after connection)."""
        return self.coordinator.walkingpad_device.speed_increment

    @property
    def native_value(self) -> float | None:
        """Return the current speed, or None when disconnected.

        Returning None marks the displayed value as unknown but keeps
        the entity available so the user can still send a target speed
        — see `available` below.
        """
        if not self.coordinator.connected:
            return None
        return self.coordinator.data.get("speed", 0.0)

    async def async_set_native_value(self, value: float) -> None:
        """Set the speed.

        For FTMS devices, setting a target speed also starts the belt
        (the library handles the cold-start sequence), so we accept
        speed changes whether or not the belt is currently running and
        whether or not we are currently connected — the underlying
        WalkingPad wrapper will connect-and-issue as needed.

        For legacy WiLink devices, the firmware only accepts speed
        changes while the belt is moving, so we keep the existing
        belt-state guard for them.
        """
        device = self.coordinator.walkingpad_device
        belt_state = self.coordinator.data.get("belt_state")

        if device.protocol == ProtocolType.WILINK and belt_state not in [
            BeltState.ACTIVE,
            BeltState.STARTING,
        ]:
            return

        await device.set_speed(value)

    @property
    def available(self) -> bool:
        """The slider stays available even when the BLE link is down.

        `set_native_value` connects as needed, so on FTMS and Sperax the
        user can drag the slider to start a walk without first toggling
        Stay-connected on. WiLink only accepts speed changes while the belt
        moves (see `async_set_native_value`). The slider only exists with
        remote control in manual mode.
        """
        return True


class WalkingPadVibrationNumberEntity(
    CoordinatorEntity[WalkingPadCoordinator], NumberEntity
):
    """Vibration level control for Sperax P3 Max (WLT6200) devices.

    Level 0 turns vibration off; 1-4 select the intensity. On the P3 Max the
    belt and the vibration motor are mutually exclusive — selecting a level
    stops the belt.
    """

    _attr_mode = NumberMode.SLIDER
    _attr_native_min_value = 0
    _attr_native_max_value = 4
    _attr_native_step = 1
    _attr_has_entity_name = True
    _attr_translation_key = VIBRATION_KEY

    def __init__(self, coordinator: WalkingPadCoordinator) -> None:
        """Initialize the vibration number."""
        super().__init__(coordinator)
        device = coordinator.walkingpad_device
        self._attr_unique_id = walkingpad_unique_id(device, VIBRATION_KEY)
        self._attr_suggested_object_id = VIBRATION_KEY
        self._attr_device_info = walkingpad_device_info(device, manufacturer="Sperax")

    @property
    def native_value(self) -> float | None:
        """Return the current vibration level, or None when disconnected."""
        if not self.coordinator.connected:
            return None
        return self.coordinator.data.get("vibration_level", 0)

    async def async_set_native_value(self, value: float) -> None:
        """Set the vibration level (0 = off, 1-4)."""
        await self.coordinator.walkingpad_device.set_vibration(int(value))


class WalkingPadInclineNumberEntity(
    CoordinatorEntity[WalkingPadCoordinator], NumberEntity
):
    """Incline level control for Sperax P3 Max (WLT6200) devices.

    Range 0 (flat) to 10 (max). The device has no decline. Incline rides
    inside the run command, so the library only applies it while the belt is
    moving and otherwise caches it for the next start.
    """

    _attr_mode = NumberMode.SLIDER
    _attr_native_min_value = 0
    _attr_native_max_value = 10
    _attr_native_step = 1
    _attr_has_entity_name = True
    _attr_translation_key = INCLINE_KEY

    def __init__(self, coordinator: WalkingPadCoordinator) -> None:
        """Initialize the incline number."""
        super().__init__(coordinator)
        device = coordinator.walkingpad_device
        self._attr_unique_id = walkingpad_unique_id(device, INCLINE_KEY)
        self._attr_suggested_object_id = INCLINE_KEY
        self._attr_device_info = walkingpad_device_info(device, manufacturer="Sperax")

    @property
    def native_value(self) -> float | None:
        """Return the current incline level, or None when disconnected."""
        if not self.coordinator.connected:
            return None
        return self.coordinator.data.get("incline", 0)

    async def async_set_native_value(self, value: float) -> None:
        """Set the incline level (0-10)."""
        await self.coordinator.walkingpad_device.set_incline(int(value))
