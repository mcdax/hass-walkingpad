"""Read-only support for the 2019 A1 advertising as ``Walkingpad``.

This device exposes FE01/FE02 under FEE7, rejects Write Requests, and splits
status indications. Only the status request has been verified on hardware.
Keep the transport guard even if remote control is enabled in HA options.
"""

from __future__ import annotations

import time

from bleak.exc import BleakError
from ph4_walkingpad.pad import Controller
from walkingpad_controller import WalkingPadController
from walkingpad_controller.const import ProtocolType
from walkingpad_controller.wilink import WiLinkController

SERVICE_UUID = "0000fee7-0000-1000-8000-00805f9b34fb"
STATUS_UUID = "0000fe01-0000-1000-8000-00805f9b34fb"
COMMAND_UUID = "0000fe02-0000-1000-8000-00805f9b34fb"
STATUS_REQUEST = bytes.fromhex("f7 a2 00 00 a2 fd")
STATUS_FRAME_SIZE = 20


class A1TelemetryController(Controller):
    """Receive legacy A1 status frames and reject all non-status writes."""

    def __init__(self):
        """Initialize the receive buffer."""
        super().__init__()
        self._receive_buffer = bytearray()

    async def run(self, address=None):
        """Connect and subscribe only after validating the known GATT profile."""
        await self.connect(address)
        try:
            service = self.client.services.get_service(SERVICE_UUID)
            self.char_fe01 = service.get_characteristic(STATUS_UUID) if service else None
            self.char_fe02 = service.get_characteristic(COMMAND_UUID) if service else None
            if (
                self.char_fe01 is None
                or self.char_fe02 is None
                or not {"notify", "indicate"}.intersection(self.char_fe01.properties)
                or "write-without-response" not in self.char_fe02.properties
            ):
                raise BleakError("Walkingpad does not expose the supported legacy A1 GATT profile")
            await self.client.start_notify(self.char_fe01, self.notif_handler)
        except Exception:
            await self.disconnect()
            raise

    def notif_handler(self, sender, data):
        """Pass only complete, checksum-valid status frames to ph4's parser."""
        self._receive_buffer.extend(data)
        while self._receive_buffer:
            start = self._receive_buffer.find(b"\xf8\xa2")
            if start < 0:
                # Retain a possible first header byte split across indications.
                self._receive_buffer[:] = (
                    self._receive_buffer[-1:] if self._receive_buffer[-1] == 0xF8 else b""
                )
                return
            del self._receive_buffer[:start]
            if len(self._receive_buffer) < STATUS_FRAME_SIZE:
                return
            frame = self._receive_buffer[:STATUS_FRAME_SIZE]
            if frame[-1] != 0xFD or (sum(frame[1:-2]) & 0xFF) != frame[-2]:
                del self._receive_buffer[0]
                continue
            del self._receive_buffer[:STATUS_FRAME_SIZE]
            super().notif_handler(sender, frame)

    async def send_cmd_raw(self, cmd):
        """Allow only the verified status query, using Write Without Response."""
        if bytes(cmd) != STATUS_REQUEST:
            raise ValueError("Legacy A1 supports telemetry only; control commands are disabled")
        self.last_raw_cmd = cmd
        self.last_cmd_time = time.time()
        return await self.client.write_gatt_char(self.char_fe02, cmd, response=False)


class A1CompatibleController(WalkingPadController):
    """Adapt the verified A1 name while preserving other controller paths."""

    @property
    def supports_remote_control(self) -> bool:
        """Whether commands other than status queries have been supported."""
        return (self._ble_device.name or self._name or "") != "Walkingpad"

    @property
    def supports_sound(self) -> bool:
        """Do not offer a buzzer write on a telemetry-only device."""
        return self.supports_remote_control and super().supports_sound

    def _detect_protocol_from_name(self):
        """Recognize the exact observed legacy name, including at HA restart."""
        if not self.supports_remote_control:
            return ProtocolType.WILINK
        return super()._detect_protocol_from_name()

    async def _connect_wilink(self) -> None:
        """Use the read-only transport only for the verified legacy A1 profile."""
        if self.supports_remote_control:
            await super()._connect_wilink()
            return
        backend = WiLinkController()
        controller = A1TelemetryController()
        controller.log_messages_info = False
        controller.do_read_chars = False
        controller.handler_cur_status = backend._on_status_update
        backend._controller = controller
        backend.register_status_callback(self._on_status_update)
        backend.register_disconnect_callback(self._on_disconnect)
        self._wilink = backend
        await backend.connect(self._ble_device)
