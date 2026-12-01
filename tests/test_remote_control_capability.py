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


# --- Refreshing the control platforms after learning ---------------------------

from homeassistant.config_entries import ConfigEntryState  # noqa: E402

import king_smith  # noqa: E402


class FakeConfigEntries:
    def __init__(self):
        self.calls: list[str] = []

    async def async_unload_platforms(self, entry, platforms):
        self.calls.append("unload")
        return True

    async def async_forward_entry_setups(self, entry, platforms):
        self.calls.append("setup")


def refresh_env(state, *, shutting_down=False):
    entries = FakeConfigEntries()
    hass = types.SimpleNamespace(config_entries=entries)
    entry = types.SimpleNamespace(entry_id="e1", state=state)
    data = {
        "coordinator": types.SimpleNamespace(shutting_down=shutting_down),
        "controls_lock": asyncio.Lock(),
        "device": types.SimpleNamespace(protocol=types.SimpleNamespace(value="wilink")),
        "incomplete_platforms": set(),
        "platform_protocol": "wilink",
        # As scheduled by a learned capability.
        "pending_refresh": set(king_smith.CONTROL_PLATFORMS),
        "refresh_task": None,
    }
    return hass, entry, data, entries


def test_refresh_waits_for_setup_to_finish(monkeypatch):
    hass, entry, data, entries = refresh_env(ConfigEntryState.SETUP_IN_PROGRESS)
    real_sleep = asyncio.sleep

    async def fast_sleep(seconds):
        # Setup finishes while the refresh waits; nothing reloaded before.
        assert entries.calls == []
        entry.state = ConfigEntryState.LOADED
        await real_sleep(0)

    monkeypatch.setattr(king_smith.asyncio, "sleep", fast_sleep)
    asyncio.run(king_smith._async_refresh_platforms(hass, entry, data))
    assert entries.calls == ["unload", "setup"]


@pytest.mark.parametrize("state,shutting_down", [
    (ConfigEntryState.NOT_LOADED, False),  # unloaded meanwhile
    (ConfigEntryState.SETUP_ERROR, False),
    (ConfigEntryState.LOADED, True),
])
def test_refresh_skips_an_entry_that_is_going_away(state, shutting_down):
    hass, entry, data, entries = refresh_env(state, shutting_down=shutting_down)
    asyncio.run(king_smith._async_refresh_platforms(hass, entry, data))
    assert entries.calls == []


def test_refresh_is_serialized_with_options_reloads():
    hass, entry, data, entries = refresh_env(ConfigEntryState.LOADED)

    async def scenario():
        await data["controls_lock"].acquire()
        task = asyncio.create_task(
            king_smith._async_refresh_platforms(hass, entry, data)
        )
        await asyncio.sleep(0)
        assert entries.calls == []  # waits for the options reload
        data["controls_lock"].release()
        await task

    asyncio.run(scenario())
    assert entries.calls == ["unload", "setup"]


def test_refresh_does_nothing_after_a_concurrent_unload():
    hass, entry, data, entries = refresh_env(ConfigEntryState.LOADED)
    hass.data = {king_smith.DOMAIN: {"e1": {**data, "device": types.SimpleNamespace(close=lambda: None)}}}
    unload_started = asyncio.Event()
    release = asyncio.Event()

    async def slow_unload(entry_, platforms):
        entries.calls.append("unload-entry")
        unload_started.set()
        await release.wait()
        return True

    entries.async_unload_platforms = slow_unload

    async def shutdown():
        data["coordinator"].shutting_down = True

    data["coordinator"].async_shutdown = shutdown
    hass.data[king_smith.DOMAIN]["e1"]["coordinator"] = data["coordinator"]

    async def scenario():
        unload = asyncio.create_task(king_smith.async_unload_entry(hass, entry))
        await unload_started.wait()
        entry.state = ConfigEntryState.UNLOAD_IN_PROGRESS
        refresh = asyncio.create_task(
            king_smith._async_refresh_platforms(hass, entry, data)
        )
        await asyncio.sleep(0)
        release.set()
        assert await unload is True
        entry.state = ConfigEntryState.NOT_LOADED
        await refresh

    asyncio.run(scenario())
    assert entries.calls == ["unload-entry"]  # no second unload, no setup
