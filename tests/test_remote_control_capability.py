"""Remote control support learned from the library (early A1 is telemetry only)."""

from __future__ import annotations

import asyncio
import types

import pytest
from bleak.backends.device import BLEDevice

from king_smith import walkingpad

MAC = "AA:BB:CC:DD:EE:FF"


class FakeController:
    """Library controller stand-in; ``learned`` is what connect() reveals."""

    def __init__(self, learned, sound=True):
        self.supports_remote_control = None
        self._learned = learned
        self._sound = sound
        self.protocol = types.SimpleNamespace(value="wilink")
        self.connected = False

    @property
    def supports_sound(self):
        return self._sound

    def register_status_callback(self, callback):
        pass

    def register_disconnect_callback(self, callback):
        pass

    async def connect(self):
        self.connected = True
        self.supports_remote_control = self._learned


def make_pad(monkeypatch, learned, *, stored_telemetry_only=False, sound=True):
    controller = FakeController(learned, sound)
    monkeypatch.setattr(walkingpad, "WalkingPadController", lambda **kwargs: controller)
    pad = walkingpad.WalkingPad(
        "Living room", BLEDevice(MAC, None, {}), None,
        telemetry_only=stored_telemetry_only,
    )
    seen: list[bool] = []
    pad.register_capability_callback(seen.append)
    return pad, seen


@pytest.mark.parametrize("stored", [False, True])
def test_stored_value_applies_until_the_first_connection(monkeypatch, stored):
    pad, _ = make_pad(monkeypatch, learned=None, stored_telemetry_only=stored)
    assert pad.supports_remote_control is (not stored)
    assert pad.supports_sound is (not stored)


@pytest.mark.parametrize("stored,learned,expected", [
    (False, False, [False]),  # first connection of an A1
    (True, True, [True]),  # stored wrongly, e.g. a device swapped behind the entry
    (False, True, []),
    (True, False, []),
    (False, None, []),  # library could not tell: keep what we know
    (True, None, []),
])
def test_connect_reports_only_a_change(monkeypatch, stored, learned, expected):
    pad, seen = make_pad(monkeypatch, learned, stored_telemetry_only=stored)
    asyncio.run(pad.connect())
    assert seen == expected
    # A second connection with the same result reports nothing new.
    pad._connection_status = walkingpad.WalkingPadConnectionStatus.NOT_CONNECTED
    asyncio.run(pad.connect())
    assert seen == expected


def test_learned_value_wins_over_the_stored_one(monkeypatch):
    pad, _ = make_pad(monkeypatch, learned=False, stored_telemetry_only=False)
    asyncio.run(pad.connect())
    assert pad.supports_remote_control is False
    assert pad.supports_sound is False


def test_a_failing_callback_does_not_break_the_connection(monkeypatch):
    pad, seen = make_pad(monkeypatch, learned=False)

    def boom(_):
        raise RuntimeError("boom")

    pad._capability_callbacks.insert(0, boom)
    asyncio.run(pad.connect())
    assert pad.connection_status == walkingpad.WalkingPadConnectionStatus.CONNECTED
    assert seen == [False]
