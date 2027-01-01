"""Walking Pad API - Thin wrapper around walkingpad-controller library.

This module provides a WalkingPad class that wraps the walkingpad-controller
library's WalkingPadController, adding Home Assistant-specific features:
  - WalkingPadConnectionStatus enum (tracks connecting vs. connected)
  - stay_connected toggle (persistent BLE vs. connect-per-command)
  - Status mapping from TreadmillStatus -> WalkingPadStatus (TypedDict)

Protocol detection, BLE connection, FTMS/WiLink delegation, cold-start
recovery, and pending speed management are all handled by the library.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from enum import Enum, unique

from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from homeassistant.exceptions import HomeAssistantError

import walkingpad_controller
import walkingpad_controller.controller as _wpc_controller
from walkingpad_controller import (
    BeltState,
    OperatingMode,
    TreadmillStatus,
    WalkingPadController,
)

from .const import WalkingPadMode, WalkingPadStatus

# The library does its own 5-attempt internal retry on connect() with 3 s
# between attempts (~16 s wasted on a single "no-slot" cycle). Our coordinator
# already runs a reconnect loop with backoff, so the library's retry layer
# just slows down the time-to-first-success when the BLE stack briefly has no
# slot. One internal attempt is enough; our loop handles retries. (The
# library reads this module global at call time.)
_wpc_controller.MAX_CONNECT_RETRIES = 1

_LOGGER = logging.getLogger(__name__)

# Reachable device without a supported protocol (walkingpad-controller after
# 1.2.0). Older versions raise a plain RuntimeError for it, which stays in
# the safety net below; an empty tuple catches nothing.
_UNKNOWN_PROTOCOL_ERRORS: type[Exception] | tuple[()] = getattr(
    walkingpad_controller, "UnknownProtocolError", ()
)

# When stay_connected is OFF, disconnect this many seconds after the most
# recent action. Bursts of actions (e.g. start_belt immediately followed by
# set_speed) reset the timer so the BLE link is held for the whole burst,
# avoiding connect/disconnect churn between them.
IDLE_DISCONNECT_TIMEOUT_SECONDS = 5.0

# How long a command waits for a connect that is already in flight (e.g. the
# reconnect loop). It covers a typical connect, not the worst case: one
# bleak-retry-connector connect (used by the library for every protocol) may
# take 4 attempts of up to 20 s plus backoff. A stop or pause still waiting
# then fails with "still connecting" rather than "not reachable".
CONNECT_WAIT_SECONDS = 45.0

# Pause between switching mode and starting the belt in start_belt_in_mode().
MODE_SWITCH_SETTLE_SECONDS = 1.5


def _describe(err: BaseException) -> str:
    """Return the error message, or its type if it has none (e.g. a timeout)."""
    return str(err) or type(err).__name__


@unique
class WalkingPadConnectionStatus(Enum):
    """An enumeration of the possible connection states."""

    NOT_CONNECTED = 0
    CONNECTING = 1
    CONNECTED = 2


class WalkingPad:
    """Home Assistant wrapper around WalkingPadController.

    Adds HA-specific features (stay_connected, connection status enum,
    WalkingPadStatus mapping) on top of the library's unified controller.
    """

    # The user's remote-control option: while off, commands that start or
    # move the belt are refused (see set_remote_control_enabled).
    _remote_control_enabled: bool = True

    def __init__(
        self,
        name: str,
        ble_device: BLEDevice,
        ble_name: str | None = None,
        telemetry_only: bool = False,
        protocol: str | None = None,
    ) -> None:
        """Create a WalkingPad object.

        ``name`` is the user-chosen display name. ``ble_name`` is the name
        the treadmill advertises; the controller falls back to it for
        protocol detection when the BLEDevice arrives without a name.
        ``telemetry_only`` and ``protocol`` (a ProtocolType value) are what
        an earlier connection learned about the device; the capability
        applies until this session's first connection, the protocol spares
        the library its probe connection.
        """
        self._name = name
        self._telemetry_only = telemetry_only
        self._capability_callbacks: list[Callable[[bool], None]] = []
        self._protocol_callbacks: list[Callable[[str], None]] = []
        self._controller = WalkingPadController(
            ble_device=ble_device, name=ble_name or name
        )
        self._apply_known_protocol(protocol)
        # An unsupported device is reported as an error once, not on every
        # reconnect attempt.
        self._unknown_protocol_reported = False
        self._callbacks: list[Callable[[WalkingPadStatus], None]] = []
        self._disconnect_callbacks: list[Callable[[], None]] = []
        self._idle_disconnect_callbacks: list[Callable[[], None]] = []
        self._connect_callbacks: list[Callable[[], None]] = []
        self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED

        # BLE operation lock — serialises all BLE operations so coordinator
        # polls cannot interleave with multi-step command sequences
        # (e.g. switch_mode + sleep + start_belt in manual-mode turn-on).
        self._ble_lock = asyncio.Lock()

        # Stay Connected toggle: when True (default), HA maintains a
        # persistent BLE connection and the coordinator polls every 5s.
        # When False, HA disconnects 5s after the last action, freeing
        # the BLE link so the user's smartphone app can connect.
        self._stay_connected: bool = True

        # Idle-disconnect timer task — schedules a `disconnect()` call
        # IDLE_DISCONNECT_TIMEOUT_SECONDS after the most recent command,
        # when stay_connected is False. Each new command cancels the
        # current timer and (post-command) schedules a fresh one.
        self._disconnect_timer_task: asyncio.Task[None] | None = None
        # Set whenever no connect() is in flight; commands wait on it.
        self._connect_done = asyncio.Event()
        self._connect_done.set()
        # Bumped whenever the idle timer is (re)armed or cancelled; a timer
        # that fired but finds a newer generation under the lock is stale.
        self._idle_generation = 0
        # When the last command started or finished (monotonic clock).
        self._last_command_at: float = float("-inf")
        # Bumped by every stop/pause: a start or speed change requested before
        # it, but not sent yet, is dropped.
        self._halt_generation = 0
        # Counts the starts, speed changes, stops and pauses handed to the
        # library. Each takes over from a pause still watching the belt.
        self._belt_commands = 0
        # A sound change is running (it holds the BLE lock), and the number
        # of stop/pause commands in progress; those may run without the lock.
        self._sound_active = False
        self._halts_active = 0
        # Set by close() on unload: no new connects or commands.
        self._closed = False

        # Register library callbacks
        self._controller.register_status_callback(self._on_library_status_update)
        self._controller.register_disconnect_callback(self._on_library_disconnect)

    # --- Status mapping ---

    def _on_library_status_update(self, status: TreadmillStatus) -> None:
        """Map library TreadmillStatus to HA WalkingPadStatus and fire callbacks."""
        belt_state = (
            BeltState(status.belt_state)
            if status.belt_state in iter(BeltState)
            else BeltState.UNKNOWN
        )

        # Map library OperatingMode int to HA WalkingPadMode enum
        try:
            mode = WalkingPadMode(status.mode)
        except ValueError:
            mode = WalkingPadMode.MANUAL

        ha_status: WalkingPadStatus = {
            "belt_state": belt_state,
            "speed": status.speed,
            "mode": mode,
            "session_distance": status.distance,
            "session_running_time": status.duration,
            "session_steps": status.steps,
            "session_calories": status.calories,
            "session_calories_per_hour": status.calories_per_hour,
            "heart_rate": status.heart_rate,
            "training_status": status.training_status,
            "last_fm_event": status.last_fm_event,
            "vibration_level": getattr(status, "vibration_level", 0),
            "incline": getattr(status, "incline", 0),
            "status_timestamp": status.timestamp,
        }
        self._fire_callbacks(ha_status)

    def _on_library_disconnect(self) -> None:
        """Handle disconnect from the library controller."""
        _LOGGER.warning("Device disconnected, marking as not connected")
        self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED
        self._fire_disconnect_callbacks()

    def _fire_callbacks(self, status: WalkingPadStatus) -> None:
        """Fire all registered status callbacks."""
        for callback in self._callbacks:
            try:
                callback(status)
            except Exception:
                _LOGGER.exception("Error in status callback")

    def _fire_disconnect_callbacks(self) -> None:
        """Fire all registered disconnect callbacks."""
        for callback in self._disconnect_callbacks:
            try:
                callback()
            except Exception:
                _LOGGER.exception("Error in disconnect callback")

    def register_status_callback(
        self, callback: Callable[[WalkingPadStatus], None]
    ) -> None:
        """Register a status callback."""
        self._callbacks.append(callback)

    def register_disconnect_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback fired when the BLE link drops."""
        self._disconnect_callbacks.append(callback)

    def register_connect_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback fired after each successful connection.

        A pad that had to be unlocked sends no data while the belt stands
        still, so a first status update may not follow for a long time.
        """
        self._connect_callbacks.append(callback)

    def _fire_connect_callbacks(self) -> None:
        """Run the connect callbacks; a failing one doesn't stop the others."""
        for callback in self._connect_callbacks:
            try:
                callback()
            except Exception:
                _LOGGER.exception("Error in connect callback")

    def register_idle_disconnect_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback fired after the idle timer closed the link.

        The library need not report a disconnect it was asked for (WiLink
        doesn't), so the caller learns about this one here.
        """
        self._idle_disconnect_callbacks.append(callback)

    def register_capability_callback(self, callback: Callable[[bool], None]) -> None:
        """Register a callback fired when a connection changes remote control support.

        It receives the new ``supports_remote_control`` value.
        """
        self._capability_callbacks.append(callback)

    def _apply_known_protocol(self, protocol: str | None) -> None:
        """Hand a stored protocol to the library.

        walkingpad-controller 1.2.0 has no ``set_known_protocol`` and probes
        as before. A value the library doesn't know is dropped (and replaced
        after the next connection).
        """
        set_known_protocol = getattr(self._controller, "set_known_protocol", None)
        if not protocol or set_known_protocol is None:
            return
        try:
            set_known_protocol(protocol)
        except ValueError:
            _LOGGER.debug("Ignoring unknown stored protocol %r", protocol)

    def register_protocol_callback(self, callback: Callable[[str], None]) -> None:
        """Register a callback fired with the protocol of a connection.

        It receives the ProtocolType value (e.g. ``"wilink"``) after every
        successful connection, never for a protocol the library is still
        probing; the caller decides what to store or reload.
        """
        self._protocol_callbacks.append(callback)

    def _learn_protocol(self) -> None:
        """Report the protocol of the connection that just succeeded."""
        protocol = getattr(self._controller.protocol, "value", None)
        if not protocol or protocol == "unknown":
            return
        for callback in self._protocol_callbacks:
            try:
                callback(protocol)
            except Exception:
                _LOGGER.exception("Error in protocol callback")

    def _learn_capability(self) -> None:
        """Take over what the library learned on connecting; notify on change."""
        supported = self._controller.supports_remote_control
        if supported is None or self._telemetry_only == (not supported):
            return
        self._telemetry_only = not supported
        for callback in self._capability_callbacks:
            try:
                callback(supported)
            except Exception:
                _LOGGER.exception("Error in capability callback")

    # --- Properties ---

    @property
    def mac(self) -> str:
        """Mac address."""
        return self._controller.address

    @property
    def name(self) -> str:
        """Name."""
        return self._name

    def set_ble_name(self, ble_name: str) -> None:
        """Use a newly learned advertised name for the next protocol detection."""
        set_name = getattr(self._controller, "set_name", None)  # library >= 0.6.1
        if set_name is not None:
            set_name(ble_name)

    def update_ble_device(self, ble_device: BLEDevice) -> None:
        """Use a newer BLEDevice for the next connect.

        Fresh advertisements carry the device's own name (the config entry
        name is user-chosen and may not match a protocol prefix) and point
        at the proxy that currently hears the treadmill best.
        """
        self._controller.update_ble_device(ble_device)

    @property
    def protocol(self):
        """The detected protocol type."""
        return self._controller.protocol

    @property
    def supports_sound(self) -> bool:
        """Whether the buzzer can be switched."""
        return self.supports_remote_control and self._controller.supports_sound

    @property
    def supports_remote_control(self) -> bool:
        """Whether the belt can be controlled (False for the early A1).

        The library decides this from the GATT layout once connected; until
        then the value learned on an earlier connection applies.
        """
        supported = self._controller.supports_remote_control
        if supported is None:
            return not self._telemetry_only
        return supported

    @property
    def connection_status(self) -> WalkingPadConnectionStatus:
        """Connection status."""
        return self._connection_status

    @property
    def connected(self) -> bool:
        """Boolean property to check if the device is connected."""
        return self._connection_status == WalkingPadConnectionStatus.CONNECTED

    @property
    def ble_lock(self) -> asyncio.Lock:
        """BLE operation lock for multi-step command sequences."""
        return self._ble_lock

    @property
    def stay_connected(self) -> bool:
        """Whether HA should maintain a persistent BLE connection."""
        return self._stay_connected

    @stay_connected.setter
    def stay_connected(self, value: bool) -> None:
        """Set the stay_connected preference."""
        self._stay_connected = value
        # Either direction invalidates a pending idle-disconnect:
        #   True  → user wants to stay connected, don't drop the link
        #   False → coordinator's set_stay_connected(False) disconnects
        #           directly, no need for the deferred timer
        self._cancel_idle_disconnect()
        _LOGGER.info("Stay connected set to %s", value)

    async def disconnect_after_command(self) -> None:
        """Schedule a deferred disconnect when stay_connected is OFF.

        Bursts of actions reset the timer, so a sequence like
        `start_belt -> set_speed` doesn't disconnect-and-reconnect
        between the two commands. After the timer fires (5s after
        the last action), we disconnect — unless stay_connected has
        been turned back on or another action arrived first.
        """
        if self._stay_connected or self._closed:
            return
        if not self.connected:
            return
        _LOGGER.debug(
            "Stay connected disabled, scheduling disconnect in %ss",
            IDLE_DISCONNECT_TIMEOUT_SECONDS,
        )
        self._reschedule_idle_disconnect()

    def _reschedule_idle_disconnect(self) -> None:
        """Cancel any pending idle-disconnect and start a fresh timer."""
        self._cancel_idle_disconnect()
        self._disconnect_timer_task = asyncio.create_task(
            self._idle_disconnect_after_timeout(self._idle_generation),
            name="walkingpad-idle-disconnect",
        )

    def _cancel_idle_disconnect(self) -> None:
        """Cancel the idle-disconnect timer if it's pending."""
        self._idle_generation += 1
        task = self._disconnect_timer_task
        if task is not None and not task.done():
            task.cancel()
        self._disconnect_timer_task = None

    async def _idle_disconnect_after_timeout(self, generation: int) -> None:
        """Wait for the idle timeout, then disconnect under the BLE lock."""
        try:
            await asyncio.sleep(IDLE_DISCONNECT_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            return
        # Re-check under the BLE lock so we don't race with a command
        # that started during the sleep.
        async with self._ble_lock:
            if generation != self._idle_generation or self._halts_active:
                # A command ran (or a connect started) after this timer was
                # armed, or a stop/pause is running; its newer timer decides.
                return
            # From here on this is a BLE operation, not a pending timer: a
            # connect() arriving now must not cancel it midway.
            if self._disconnect_timer_task is asyncio.current_task():
                self._disconnect_timer_task = None
            if self._stay_connected:
                _LOGGER.debug("Idle timer fired but stay_connected is on; skipping")
                return
            if not self.connected:
                return
            _LOGGER.info(
                "Idle timeout reached after %ss, disconnecting",
                IDLE_DISCONNECT_TIMEOUT_SECONDS,
            )
            await self.disconnect()
        for callback in self._idle_disconnect_callbacks:
            try:
                callback()
            except Exception:
                _LOGGER.exception("Error in idle disconnect callback")

    @property
    def last_command_at(self) -> float:
        """Monotonic time of the last command."""
        return self._last_command_at

    async def disconnect_if(self, still_idle: Callable[[], bool]) -> bool:
        """Disconnect under the BLE lock if ``still_idle()`` holds there.

        The check runs under the lock, so a command that was in flight when
        the caller decided to disconnect is taken into account.
        """
        async with self._ble_lock:
            if not self.connected or self._halts_active or not still_idle():
                return False
            await self.disconnect()
            return True

    # --- Connection ---

    def set_remote_control_enabled(self, enabled: bool) -> None:
        """Follow the remote-control option.

        While off, starting the belt, changing its speed, incline, vibration
        or mode (other than standby) raises HomeAssistantError, also for a
        command already queued. Normally the control entities are gone then;
        this covers ones a failed or still running reload left behind. Halts
        (stop, pause, standby) stay allowed.
        """
        self._remote_control_enabled = enabled

    def close(self) -> None:
        """Refuse new connects and commands (entry unload)."""
        self._closed = True
        self._cancel_idle_disconnect()

    async def connect(self) -> None:
        """Connect to the device."""
        if self._closed:
            return
        # An incoming connection request invalidates any pending
        # idle-disconnect — we're about to use the link.
        self._cancel_idle_disconnect()

        if self._connection_status == WalkingPadConnectionStatus.CONNECTED:
            return
        if self._connection_status == WalkingPadConnectionStatus.CONNECTING:
            _LOGGER.debug("Already connecting to WalkingPad")
            return

        self._connection_status = WalkingPadConnectionStatus.CONNECTING
        self._connect_done.clear()

        try:
            await self._controller.connect()
            if self._closed:
                # Unloaded while connecting: don't leave a link behind.
                await self._controller.disconnect()
                self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED
                return
            self._connection_status = WalkingPadConnectionStatus.CONNECTED
            self._unknown_protocol_reported = False
            self._learn_capability()
            self._learn_protocol()
            _LOGGER.info(
                "Connected to WalkingPad via %s protocol",
                self._controller.protocol.value,
            )
            self._fire_connect_callbacks()
        except (BleakError, TimeoutError) as err:
            _LOGGER.warning("Unable to connect to WalkingPad: %s", _describe(err))
            self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED
        except _UNKNOWN_PROTOCOL_ERRORS as err:
            # The device answered but speaks nothing we support; retrying
            # won't change that, so don't repeat the error every attempt.
            _LOGGER.log(
                logging.DEBUG if self._unknown_protocol_reported else logging.ERROR,
                "Unable to connect to WalkingPad: %s",
                err,
            )
            self._unknown_protocol_reported = True
            self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED
        except Exception:
            _LOGGER.exception("Unable to connect to WalkingPad")
            self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED
        finally:
            # If we exit through CancelledError (BaseException, not Exception)
            # the except clauses don't run and status would stick in CONNECTING
            # forever, jamming all subsequent reconnects.
            if self._connection_status == WalkingPadConnectionStatus.CONNECTING:
                self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED
            self._connect_done.set()

    async def disconnect(self) -> None:
        """Disconnect the device."""
        if self._connection_status == WalkingPadConnectionStatus.NOT_CONNECTED:
            return
        try:
            await self._controller.disconnect()
        except Exception:
            _LOGGER.exception("Error during disconnect")
        finally:
            self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED

    # --- Commands ---

    async def update_state(self) -> None:
        """Update device state by requesting current status.

        Polling does not initiate connects — the coordinator's reconnect
        loop is the sole source of (re)connection attempts, so polling
        and the loop don't race and create back-to-back library cycles.
        """
        async with self._ble_lock:
            if not self.connected:
                return

            try:
                await self._controller.update_state()
                # If the library detects the backend is disconnected, it sets
                # connected=False. Sync our status.
                if not self._controller.connected:
                    self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED
            except BleakError as err:
                _LOGGER.warning("Bluetooth error during state update: %s", err)
                self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED

    async def _run_command(
        self,
        command: Callable[[], Awaitable[object]],
        *,
        required: bool = False,
        halt_generation: int | None = None,
        belt_control: bool = False,
    ) -> None:
        """Run one library command under the BLE lock; see `_run_command_unlocked`."""
        async with self._ble_lock:
            await self._run_command_unlocked(
                command,
                required=required,
                halt_generation=halt_generation,
                belt_control=belt_control,
            )

    async def _belt_command(self, command: Callable[[], Awaitable[object]]) -> object:
        """Hand a start, speed change or stop to the library and count it."""
        self._belt_commands += 1
        return await command()

    async def _finish_halt(self, halt: Callable[[], Awaitable[object]]) -> object:
        """Run a stop/pause in the library to its end, even if cancelled.

        It may have taken over from a pause that was watching the belt, so if
        it gave up with its caller, nobody would halt a belt about to start.
        """

        async def run() -> object:
            self._halts_active += 1  # keeps the link up
            try:
                return await halt()
            finally:
                self._halts_active -= 1
                await self.disconnect_after_command()

        task = asyncio.create_task(run(), name="walkingpad-halt")
        # Nobody else reads the error once the caller is gone.
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return await asyncio.shield(task)

    async def _pause(self, on_watch: Callable[[], None]) -> object:
        """Pause in the library; None if a newer belt command took over.

        ``on_watch`` is called once the pad has rejected the PAUSE (at rest or
        in the start countdown) and the library only watches the belt.
        """
        self._belt_commands += 1
        belt_commands = self._belt_commands
        result = await self._finish_halt(lambda: self._controller.pause(on_watch))
        if result is False and self._belt_commands != belt_commands:
            _LOGGER.debug("Pause superseded by a newer command")
            return None
        return result

    async def _run_halt_locked(
        self, command: Callable[[Callable[[], None]], Awaitable[object]]
    ) -> None:
        """Run a stop/pause under the BLE lock, which it may release early.

        ``command`` gets a callback for that.
        """
        await self._ble_lock.acquire()
        locked = True

        def release() -> None:
            nonlocal locked
            if locked:
                locked = False
                self._ble_lock.release()

        try:
            await self._run_command_unlocked(lambda: command(release), required=True)
        finally:
            release()

    async def _run_halt(
        self, command: Callable[[Callable[[], None]], Awaitable[object]]
    ) -> None:
        """Run a stop/pause; it doesn't wait for a sound change.

        Behind anything else (e.g. a start waiting for the belt to move) it
        queues as usual: some firmware rejects a halt during the start
        countdown and starts the belt anyway. If the link drops meanwhile,
        the normal path reconnects first.
        """
        self._halt_generation += 1
        if not (self._sound_active and self.connected and not self._closed):
            await self._run_halt_locked(command)
            return
        self._halts_active += 1
        try:
            self._last_command_at = time.monotonic()
            result: object = False
            try:
                result = await command(lambda: None)
            except BleakError as err:
                _LOGGER.debug("Bluetooth error during stop/pause: %s", err)
            self._last_command_at = time.monotonic()
            if result is False and self.connected and self._controller.connected:
                raise HomeAssistantError("WalkingPad did not confirm the command")
            if result is False and not self._controller.connected:
                self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED
        finally:
            self._halts_active -= 1
            await self.disconnect_after_command()
        if result is False:
            await self._run_halt_locked(command)

    def _check_remote_control(self, belt_control: bool) -> None:
        """Refuse a ``belt_control`` command while the option is off."""
        if belt_control and not self._remote_control_enabled:
            raise HomeAssistantError(
                "Remote control is turned off in the WalkingPad integration options"
            )

    async def _run_command_unlocked(
        self,
        command: Callable[[], Awaitable[object]],
        *,
        required: bool = False,
        halt_generation: int | None = None,
        belt_control: bool = False,
    ) -> None:
        """Connect if needed, run ``command()``, then schedule the idle disconnect.

        Caller must hold _ble_lock; ``command`` may release it. A connect already in flight (e.g. the
        reconnect loop) is awaited instead of dropping the command; a BLE
        error marks the link down. With ``required`` (stop/pause), not
        reaching the device, a BLE error or a command the library reports as
        failed raises HomeAssistantError, so the user sees it.

        With ``halt_generation``, the command is dropped if a stop/pause was
        requested since that generation. A ``belt_control`` command raises
        HomeAssistantError while the remote-control option is off.
        """
        if self._closed:
            if required:
                raise HomeAssistantError("WalkingPad integration is unloading")
            return
        self._check_remote_control(belt_control)
        self._last_command_at = time.monotonic()
        if self._connection_status == WalkingPadConnectionStatus.CONNECTING:
            try:
                async with asyncio.timeout(CONNECT_WAIT_SECONDS):
                    await self._connect_done.wait()
            except TimeoutError:
                _LOGGER.warning("Connect still in progress after %ss", CONNECT_WAIT_SECONDS)
        if self._connection_status == WalkingPadConnectionStatus.NOT_CONNECTED:
            await self.connect()
        if not self.connected or self._closed:
            if required:
                if (
                    self._connection_status == WalkingPadConnectionStatus.CONNECTING
                    and not self._closed
                ):
                    # The connect may still succeed; don't claim otherwise.
                    raise HomeAssistantError(
                        "WalkingPad is still connecting; try again in a moment"
                    )
                raise HomeAssistantError("WalkingPad is not reachable")
            return

        try:
            if halt_generation is not None and halt_generation != self._halt_generation:
                _LOGGER.info("Stop or pause requested meanwhile; command dropped")
                if required:
                    raise HomeAssistantError("Dropped: stop or pause was requested")
                return
            # Again: the option may have gone off while waiting for the link.
            # This is the last check. A command already handed to the library
            # is not cancelled: walkingpad-controller 1.2.0's FTMS start()
            # may wait for the belt to stand still and set_speed() for it to
            # spin up before writing, and the write still happens if the
            # option goes off meanwhile. Stop and pause always work.
            self._check_remote_control(belt_control)
            result = await command()
        except BleakError as err:
            _LOGGER.warning("Bluetooth error: %s", err)
            self._connection_status = WalkingPadConnectionStatus.NOT_CONNECTED
            if required:
                raise HomeAssistantError(f"WalkingPad Bluetooth error: {err}") from err
            return
        finally:
            self._last_command_at = time.monotonic()
            await self.disconnect_after_command()
        if required and result is False:
            raise HomeAssistantError("WalkingPad did not confirm the command")

    async def start_belt(self) -> None:
        """Start the belt."""
        halt_generation = self._halt_generation
        async with self._ble_lock:
            await self._start_belt_unlocked(halt_generation)

    async def _start_belt_unlocked(self, halt_generation: int) -> None:
        """Start the belt (caller must hold _ble_lock)."""
        await self._run_command_unlocked(
            lambda: self._belt_command(self._controller.start),
            halt_generation=halt_generation,
            belt_control=True,
        )

    async def stop_belt(self) -> None:
        """Stop the belt — full session end. Resets counters.

        Most UI flows should call ``pause_belt()`` instead; that matches
        the phone-app behaviour where the user's stop button preserves
        time/distance/steps across the pause/resume cycle.
        """
        await self._run_halt(
            lambda _release: self._belt_command(
                lambda: self._finish_halt(self._controller.stop)
            )
        )

    async def pause_belt(self) -> None:
        """Pause the belt — session stays live, counters preserved.

        Sends FTMS ``STOP_OR_PAUSE`` with the PAUSE param, matching what
        KS Fit and the physical remote do when the user presses stop.
        A subsequent ``start_belt()`` resumes the session and continues
        accumulating time/distance/steps from where it left off.

        A pad that rejects the PAUSE is at rest or in the start countdown, and
        the library then watches it for about 8 s. Other commands don't wait
        for that; a newer start, speed change or halt takes over.
        """
        await self._run_halt(self._pause)

    async def set_speed(self, speed: float) -> None:
        """Set the belt speed in km/h; 0 pauses the belt."""
        if speed <= 0:
            await self.pause_belt()
            return
        await self._run_command(
            lambda: self._belt_command(lambda: self._controller.set_speed(speed)),
            halt_generation=self._halt_generation,
            belt_control=True,
        )

    async def set_vibration(self, level: int) -> None:
        """Set the vibration level (0 = off, 1-4).

        Sperax / WLT6200 devices only. On the P3 Max the belt and the
        vibration motor are mutually exclusive — turning vibration on stops
        the belt.
        """
        await self._run_command(
            lambda: self._controller.set_vibration(level), belt_control=True
        )

    async def set_incline(self, level: int) -> None:
        """Set the incline level (0 = flat .. 10 = max).

        Sperax / WLT6200 devices only. Incline rides inside the run command,
        so the library only applies it while the belt is moving; when stopped
        it caches the target and applies it on the next start.
        """
        await self._run_command(
            lambda: self._controller.set_incline(level), belt_control=True
        )

    async def set_sound(self, on: bool) -> None:
        """Turn the treadmill's buzzer on or off."""

        async def set_sound() -> bool:
            self._sound_active = True
            try:
                return await self._controller.set_sound(on)
            finally:
                self._sound_active = False

        # Dropped if a stop/pause was requested while it was queued, so that
        # one doesn't have to wait for it.
        await self._run_command(
            set_sound, required=True, halt_generation=self._halt_generation
        )

    async def switch_mode(self, mode: WalkingPadMode) -> None:
        """Switch the WalkingPad mode."""
        if mode is WalkingPadMode.STANDBY:
            # Standby stops the belt.
            self._halt_generation += 1
        halt_generation = self._halt_generation
        async with self._ble_lock:
            await self._switch_mode_unlocked(mode, halt_generation)

    async def _switch_mode_unlocked(
        self, mode: WalkingPadMode, halt_generation: int
    ) -> None:
        """Switch the WalkingPad mode (caller must hold _ble_lock)."""
        # Map HA WalkingPadMode to library OperatingMode inside the command,
        # so it runs within the command's error handling as before.
        def switch() -> Awaitable[object]:
            return self._controller.switch_mode(OperatingMode(mode.value))

        await self._run_command_unlocked(
            # Standby stops an FTMS belt.
            (lambda: self._finish_halt(switch))
            if mode is WalkingPadMode.STANDBY
            else switch,
            # Standby itself is a halt and must never be dropped or refused.
            halt_generation=(
                None if mode is WalkingPadMode.STANDBY else halt_generation
            ),
            belt_control=mode is not WalkingPadMode.STANDBY,
        )

    async def start_belt_in_mode(self, mode: WalkingPadMode) -> None:
        """Switch mode and start the belt atomically.

        Holds the BLE lock across the entire sequence so coordinator polls
        cannot interleave between switch_mode and start_belt.
        """
        halt_generation = self._halt_generation
        async with self._ble_lock:
            await self._switch_mode_unlocked(mode, halt_generation)
            await asyncio.sleep(MODE_SWITCH_SETTLE_SECONDS)
            await self._start_belt_unlocked(halt_generation)

    # --- Speed properties (delegated to library) ---

    @property
    def min_speed(self) -> float:
        """Minimum speed in km/h."""
        return self._controller.min_speed

    @property
    def max_speed(self) -> float:
        """Maximum speed in km/h."""
        return self._controller.max_speed

    @property
    def speed_increment(self) -> float:
        """Speed step size in km/h."""
        return self._controller.speed_increment

    @property
    def firmware_version(self) -> str:
        """Firmware version reported by the device (FTMS only; empty otherwise)."""
        return self._controller.firmware_version
