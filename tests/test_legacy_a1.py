"""Legacy A1 transport tests; no Bluetooth adapter or motor is used."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
import pytest
from walkingpad_controller import WalkingPadController
from walkingpad_controller.const import ProtocolType

from king_smith.legacy_a1 import (
    COMMAND_UUID,
    SERVICE_UUID,
    STATUS_REQUEST,
    STATUS_UUID,
    A1CompatibleController,
    A1TelemetryController,
)


def status_frame():
    # Nonzero counters expose truncated frames, wrong offsets and stale defaults.
    frame = bytearray.fromhex("f8 a2 04 00 02 00 00 7b 00 00 2d 00 01 c8 00 00 00 00 00 fd")
    frame[-2] = sum(frame[1:-2]) & 0xFF
    return frame


class FakeClient:
    def __init__(self, *, valid_profile=True, writable=True):
        self.writes = []
        self.notifications = []
        self.disconnected = False
        self.chars = {
            STATUS_UUID: SimpleNamespace(uuid=STATUS_UUID, properties=["indicate"]),
            COMMAND_UUID: SimpleNamespace(uuid=COMMAND_UUID, properties=["write-without-response"] if writable else ["write"]),
        }
        service = SimpleNamespace(get_characteristic=self.chars.get)
        self.services = SimpleNamespace(get_service=lambda uuid: service if valid_profile and uuid == SERVICE_UUID else None)

    async def write_gatt_char(self, characteristic, data, *, response):
        self.writes.append((characteristic, bytes(data), response))

    async def start_notify(self, characteristic, callback):
        self.notifications.append((characteristic, callback))

    async def disconnect(self):
        self.disconnected = True

    def set_disconnected_callback(self, callback):
        self.disconnected_callback = callback


def test_status_query_uses_write_without_response():
    controller = A1TelemetryController()
    controller.client = client = FakeClient()
    controller.char_fe02 = client.chars[COMMAND_UUID]
    asyncio.run(controller.ask_stats())
    assert client.writes == [(controller.char_fe02, STATUS_REQUEST, False)]


@pytest.mark.parametrize("packet", [
    "f7a20401a7fd",  # start
    "f7a2010aadfd",  # speed
    "f7a20100a3fd",  # zero speed / stop
    "f7a20200a4fd",  # operating mode
    "f7a6090000000000affd",  # preferences
    "",  # malformed packet
    "f7a20000a3fd",  # invalid checksum on a status-like request
])
def test_no_non_status_packet_reaches_gatt(packet):
    controller = A1TelemetryController()
    controller.client = client = FakeClient()
    with pytest.raises(ValueError, match="telemetry only"):
        asyncio.run(controller.send_cmd_raw(bytes.fromhex(packet)))
    assert client.writes == []


@pytest.mark.parametrize("cut", range(1, 20))
def test_every_two_fragment_split(cut):
    controller = A1TelemetryController()
    statuses = []
    controller.handler_cur_status = lambda sender, status: statuses.append(status)
    frame = status_frame()
    controller.notif_handler(None, frame[:cut])
    assert statuses == []
    controller.notif_handler(None, frame[cut:])
    assert len(statuses) == 1
    assert (statuses[0].time, statuses[0].dist, statuses[0].steps, statuses[0].manual_mode) == (123, 45, 456, 2)


def test_noise_invalid_frames_and_concatenated_frames():
    controller = A1TelemetryController()
    statuses = []
    controller.handler_cur_status = lambda sender, status: statuses.append(status)
    good = status_frame()
    bad_checksum = bytearray(good)
    bad_checksum[-2] ^= 1
    bad_terminator = bytearray(good)
    bad_terminator[-1] = 0
    controller.notif_handler(None, b"noise" + bad_checksum + bad_terminator + good + good)
    assert len(statuses) == 2
    assert len(controller._receive_buffer) == 0


def test_byte_at_a_time_and_buffer_stays_bounded():
    controller = A1TelemetryController()
    statuses = []
    controller.handler_cur_status = lambda sender, status: statuses.append(status)
    controller.notif_handler(None, b"noise" * 1000)
    assert len(controller._receive_buffer) <= 1
    for byte in status_frame():
        controller.notif_handler(None, bytes([byte]))
        assert len(controller._receive_buffer) < 20
    assert len(statuses) == 1


@pytest.mark.parametrize("valid_profile,writable", [(True, True), (False, True), (True, False)])
def test_connection_validates_profile_and_does_not_send_commands(monkeypatch, valid_profile, writable):
    controller = A1TelemetryController()
    controller.client = client = FakeClient(valid_profile=valid_profile, writable=writable)
    monkeypatch.setattr(controller, "connect", AsyncMock())
    if valid_profile and writable:
        asyncio.run(controller.run("AA:BB:CC:DD:EE:FF"))
        assert client.notifications == [(client.chars[STATUS_UUID], controller.notif_handler)]
        assert not client.disconnected
    else:
        with pytest.raises(BleakError, match="GATT profile"):
            asyncio.run(controller.run("AA:BB:CC:DD:EE:FF"))
        assert client.disconnected
        assert client.notifications == []
    assert client.writes == []


def test_exact_name_and_restart_fallback_select_the_legacy_profile():
    for device_name, fallback in [("Walkingpad", None), (None, "Walkingpad")]:
        controller = A1CompatibleController(BLEDevice("AA:BB:CC:DD:EE:FF", device_name, {}), name=fallback)
        assert controller.protocol == ProtocolType.WILINK
        assert not controller.supports_remote_control
        assert not controller.supports_sound


def test_notification_failure_closes_the_connection(monkeypatch):
    controller = A1TelemetryController()
    controller.client = client = FakeClient()
    monkeypatch.setattr(controller, "connect", AsyncMock())
    monkeypatch.setattr(client, "start_notify", AsyncMock(side_effect=BleakError("subscribe failed")))
    with pytest.raises(BleakError, match="subscribe failed"):
        asyncio.run(controller.run("AA:BB:CC:DD:EE:FF"))
    assert client.disconnected
    assert client.writes == []


def test_other_wilink_devices_keep_the_original_transport(monkeypatch):
    from walkingpad_controller.wilink import WiLinkController

    connect = AsyncMock()
    monkeypatch.setattr(WiLinkController, "connect", connect)
    device = BLEDevice("AA:BB:CC:DD:EE:FF", "WalkingPad", {})
    controller = A1CompatibleController(device)
    asyncio.run(controller._connect_wilink())
    connect.assert_awaited_once_with(device)
    assert not isinstance(controller._wilink._controller, A1TelemetryController)


@pytest.mark.parametrize("name", ["WalkingPad", "KS-HD-Z1D", "SPERAX_P3MAX", "other"])
def test_other_names_keep_upstream_protocol_detection(name):
    device = BLEDevice("AA:BB:CC:DD:EE:FF", name, {})
    adapted = A1CompatibleController(device)
    upstream = WalkingPadController(device)
    assert adapted.protocol == upstream.protocol
    assert adapted.supports_remote_control
    assert adapted.supports_sound == upstream.supports_sound


def test_legacy_frames_reach_the_unified_status_callback(monkeypatch):
    async def connect_without_hardware(self, device):
        self.client = FakeClient()

    monkeypatch.setattr(A1TelemetryController, "run", connect_without_hardware)
    controller = A1CompatibleController(BLEDevice("AA:BB:CC:DD:EE:FF", "Walkingpad", {}))
    statuses = []
    controller.register_status_callback(statuses.append)
    asyncio.run(controller._connect_wilink())
    transport = controller._wilink._controller
    frame = status_frame()
    transport.notif_handler(None, frame[:1])
    transport.notif_handler(None, frame[1:])
    assert len(statuses) == 1
    assert statuses[0].steps == 456
    assert statuses[0].mode == 2
    assert transport.client.writes == []
