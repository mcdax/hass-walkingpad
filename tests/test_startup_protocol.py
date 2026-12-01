"""Stored protocol on startup, and how connection failures are logged.

The end-to-end tests use the real walkingpad-controller with every
``establish_connection`` replaced by a fake (no Bluetooth adapter).
"""

from __future__ import annotations

import asyncio
import logging
import types

import pytest
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError

import king_smith
from king_smith import const, walkingpad

MAC = "AA:BB:CC:DD:EE:FF"
GENERIC_ACCESS = "00001800-0000-1000-8000-00805f9b34fb"
A1_SERVICE = "0000fee7-0000-1000-8000-00805f9b34fb"
FE01 = "0000fe01-0000-1000-8000-00805f9b34fb"
FE02 = "0000fe02-0000-1000-8000-00805f9b34fb"


# --- Fake library controller --------------------------------------------------


class FakeController:
    """Stand-in for WalkingPadController; ``error`` is what connect() raises."""

    def __init__(self, protocol="wilink", error=None, known=True):
        self.protocol = types.SimpleNamespace(value=protocol)
        self.supports_remote_control = True
        self.connected = False
        self.error = error
        self.known: list = []
        if known:
            self.set_known_protocol = self._set_known_protocol

    def _set_known_protocol(self, protocol):
        if protocol not in ("ftms", "wilink", "sperax", "unknown"):
            raise ValueError(protocol)
        self.known.append(protocol)

    def register_status_callback(self, callback):
        pass

    def register_disconnect_callback(self, callback):
        pass

    async def connect(self):
        if self.error is not None:
            raise self.error
        self.connected = True

    async def disconnect(self):
        self.connected = False


def make_pad(monkeypatch, controller, protocol=None):
    monkeypatch.setattr(walkingpad, "WalkingPadController", lambda **kwargs: controller)
    pad = walkingpad.WalkingPad("Walkingpad", BLEDevice(MAC, None, {}), protocol=protocol)
    learned: list[str] = []
    pad.register_protocol_callback(learned.append)
    return pad, learned


def reconnect(pad):
    pad._connection_status = walkingpad.WalkingPadConnectionStatus.NOT_CONNECTED
    asyncio.run(pad.connect())


def test_stored_protocol_reaches_the_library(monkeypatch):
    controller = FakeController()
    make_pad(monkeypatch, controller, protocol="wilink")
    assert controller.known == ["wilink"]


def test_no_stored_protocol_leaves_the_library_alone(monkeypatch):
    controller = FakeController()
    make_pad(monkeypatch, controller)
    assert controller.known == []


def test_older_library_without_set_known_protocol(monkeypatch):
    # walkingpad-controller 1.2.0: no set_known_protocol, it probes as before.
    pad, learned = make_pad(monkeypatch, FakeController(known=False), protocol="wilink")
    asyncio.run(pad.connect())
    # Reported although stored: the integration compares it with what its
    # platforms were set up with, not only with the stored value.
    assert pad.connected and learned == ["wilink"]


def test_unusable_stored_protocol_is_replaced_after_connecting(monkeypatch):
    controller = FakeController(protocol="wilink")
    pad, learned = make_pad(monkeypatch, controller, protocol="bogus")
    assert controller.known == []
    asyncio.run(pad.connect())
    assert learned == ["wilink"]


@pytest.mark.parametrize("stored,connected,expected", [
    (None, "wilink", ["wilink"]),  # first connection of an entry
    ("wilink", "wilink", ["wilink"]),  # whatever is stored
    ("wilink", "ftms", ["ftms"]),  # stale value, corrected by the library
    (None, "ftms", ["ftms"]),  # name-detected protocols are stored too
    (None, "unknown", []),
])
def test_protocol_is_reported_on_every_connection(monkeypatch, stored, connected, expected):
    # The integration compares each confirmed protocol with what the
    # platforms were set up with; reporting only changes could hide one.
    pad, learned = make_pad(monkeypatch, FakeController(protocol=connected), protocol=stored)
    asyncio.run(pad.connect())
    reconnect(pad)
    assert learned == expected * 2


def test_protocol_is_not_reported_after_a_failed_connect(monkeypatch):
    pad, learned = make_pad(monkeypatch, FakeController(error=BleakError("gone")))
    asyncio.run(pad.connect())
    assert learned == []


def test_learned_protocol_is_stored_in_the_entry_data_only():
    updates = []
    hass = types.SimpleNamespace(
        config_entries=types.SimpleNamespace(
            async_update_entry=lambda entry, **kwargs: updates.append(kwargs)
        )
    )
    entry = types.SimpleNamespace(data={"mac": MAC, "protocol": "ftms"}, options={})
    king_smith._async_store_protocol(hass, entry, "ftms")
    assert updates == []
    king_smith._async_store_protocol(hass, entry, "wilink")
    assert updates == [{"data": {"mac": MAC, "protocol": "wilink"}}]


# --- Logging of connection failures ------------------------------------------


def records(caplog, level):
    return [r for r in caplog.records if r.name.startswith("king_smith") and r.levelno == level]


def test_timeout_without_message_names_its_type(monkeypatch, caplog):
    pad, _ = make_pad(monkeypatch, FakeController(error=TimeoutError()))
    with caplog.at_level(logging.DEBUG):
        asyncio.run(pad.connect())
    (warning,) = records(caplog, logging.WARNING)
    assert warning.getMessage() == "Unable to connect to WalkingPad: TimeoutError"


def test_unexpected_errors_keep_the_traceback(monkeypatch, caplog):
    # The safety net for real bugs stays.
    pad, _ = make_pad(monkeypatch, FakeController(error=RuntimeError("bug")))
    asyncio.run(pad.connect())
    (error,) = records(caplog, logging.ERROR)
    assert error.exc_info is not None
    assert pad.connection_status is walkingpad.WalkingPadConnectionStatus.NOT_CONNECTED


# --- End to end with the library ---------------------------------------------


def a1_services():
    def char(uuid, *props):
        return types.SimpleNamespace(uuid=uuid, properties=list(props), descriptors=[],
                                     handle=0, description="")

    return [
        types.SimpleNamespace(uuid=GENERIC_ACCESS, characteristics=[], description=""),
        types.SimpleNamespace(uuid=A1_SERVICE, description="", characteristics=[
            char(FE01, "indicate"), char(FE02, "write-without-response"),
        ]),
    ]


class FakeClient:
    def __init__(self, services):
        self.services = services
        self.is_connected = True

    async def start_notify(self, characteristic, callback):
        pass

    async def disconnect(self):
        self.is_connected = False

    def set_disconnected_callback(self, callback):
        pass


@pytest.fixture
def ble(monkeypatch):
    """The real library; ``ble.log`` lists the connection paths taken."""
    pytest.importorskip("walkingpad_controller.exceptions")  # newer than 1.2.0
    state = types.SimpleNamespace(services=a1_services(), reachable=True, log=[])

    def fake(path):
        async def establish_connection(client_cls, device, name, **kwargs):
            state.log.append(path)
            if not state.reachable:
                raise BleakError(
                    f"{name} - {device.address}: Failed to connect after 9 attempt(s): "
                    "no scanner currently has it in its discovered devices"
                )
            return FakeClient(state.services)

        return establish_connection

    monkeypatch.setattr("walkingpad_controller.controller.establish_connection", fake("probe"))
    monkeypatch.setattr(
        "walkingpad_controller._wilink_transport.establish_connection", fake("wilink")
    )
    return state


def real_pad(protocol=None):
    pad = walkingpad.WalkingPad(
        "Walkingpad", BLEDevice(MAC, "Walkingpad", {}), "Walkingpad", protocol=protocol
    )
    learned: list[str] = []
    pad.register_protocol_callback(learned.append)
    return pad, learned


def test_restart_with_stored_protocol_needs_no_probe(ble):
    pad, learned = real_pad(protocol="wilink")
    assert pad.protocol is const.ProtocolType.WILINK  # known before connecting
    asyncio.run(pad.connect())
    assert pad.connected
    assert ble.log == ["wilink"]
    assert learned == ["wilink"]
    assert pad.supports_remote_control is False  # the live A1 layout decides


def test_first_connection_probes_and_stores_the_protocol(ble):
    pad, learned = real_pad()
    asyncio.run(pad.connect())
    assert ble.log == ["probe", "wilink"]
    assert learned == ["wilink"]


def test_unreachable_device_after_restart_is_a_warning_without_traceback(ble, caplog):
    # The tester's log: right after a restart no scanner had seen the pad yet.
    ble.reachable = False
    pad, learned = real_pad()
    with caplog.at_level(logging.DEBUG):
        asyncio.run(pad.connect())
    assert not pad.connected
    assert records(caplog, logging.ERROR) == []
    (warning,) = records(caplog, logging.WARNING)
    assert "no scanner currently has it" in warning.getMessage()
    assert warning.exc_info is None
    assert pad.protocol is const.ProtocolType.UNKNOWN and learned == []


def test_unsupported_device_is_an_error_once_without_traceback(ble, caplog):
    ble.services = [types.SimpleNamespace(uuid=GENERIC_ACCESS, characteristics=[], description="")]
    pad, _ = real_pad()
    with caplog.at_level(logging.DEBUG):
        asyncio.run(pad.connect())
        reconnect(pad)
    (error,) = records(caplog, logging.ERROR)
    assert "Unknown protocol" in error.getMessage()
    assert error.exc_info is None
    # The repeat is logged at debug level only.
    assert [r.getMessage() for r in records(caplog, logging.DEBUG)
            if "Unknown protocol" in r.getMessage()]
