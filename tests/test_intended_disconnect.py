"""A disconnect HA asked for updates the entities, whatever the library reports.

walkingpad-controller reports such a disconnect through the disconnect
callback for FTMS and Sperax, but not for WiLink (since 1.2.1b1). Without
an update of its own, "Connected" stayed on and the live sensors available.
"""

from __future__ import annotations

import asyncio

import pytest

from king_smith import coordinator as coordinator_mod, walkingpad
from test_idle_disconnect import make_coordinator


def report_intended_disconnect(pad, reports: bool) -> None:
    """Let the library disconnect report (FTMS, Sperax) or not (WiLink)."""

    async def disconnect():
        if reports:
            pad._on_library_disconnect()

    pad._controller.disconnect = disconnect


def spy_on_listeners(coord) -> list[int]:
    updates: list[int] = []
    coord.async_update_listeners = lambda: updates.append(1)
    return updates


@pytest.mark.parametrize("library_reports", [True, False])
def test_stay_connected_off_updates_the_entities(library_reports):
    coord, pad, spawned = make_coordinator(minutes=0)
    updates = spy_on_listeners(coord)
    report_intended_disconnect(pad, library_reports)
    pad.register_disconnect_callback(coord._async_handle_disconnect)

    asyncio.run(coord.async_set_stay_connected(False))

    assert not coord.connected
    assert updates  # once without a library report, twice with one
    assert spawned == []  # an intended disconnect starts no reconnect


@pytest.mark.parametrize("library_reports", [True, False])
def test_idle_timer_disconnect_updates_the_entities(monkeypatch, library_reports):
    monkeypatch.setattr(walkingpad, "IDLE_DISCONNECT_TIMEOUT_SECONDS", 0.01)
    coord, pad, spawned = make_coordinator(minutes=0)
    pad._stay_connected = False
    updates = spy_on_listeners(coord)
    report_intended_disconnect(pad, library_reports)
    pad.register_disconnect_callback(coord._async_handle_disconnect)
    pad.register_idle_disconnect_callback(coord._async_handle_intended_disconnect)

    async def run():
        pad._reschedule_idle_disconnect()  # as after a command
        await asyncio.sleep(0.05)

    asyncio.run(run())
    assert not pad.connected
    assert updates
    assert spawned == []


def test_idle_timer_that_disconnects_nothing_still_reports_nothing_wrong(monkeypatch):
    # The timer gives up when stay_connected came back on: no update needed.
    monkeypatch.setattr(walkingpad, "IDLE_DISCONNECT_TIMEOUT_SECONDS", 0.01)
    coord, pad, _ = make_coordinator(minutes=0)
    updates = spy_on_listeners(coord)
    pad.register_idle_disconnect_callback(coord._async_handle_intended_disconnect)

    async def run():
        pad._reschedule_idle_disconnect()
        await asyncio.sleep(0.05)

    asyncio.run(run())  # stay_connected is on
    assert pad.connected
    assert updates == []


def test_failing_idle_callback_does_not_break_the_timer(monkeypatch):
    monkeypatch.setattr(walkingpad, "IDLE_DISCONNECT_TIMEOUT_SECONDS", 0.01)
    _, pad, _ = make_coordinator(minutes=0)
    pad._stay_connected = False
    calls: list[str] = []

    def broken():
        calls.append("broken")
        raise RuntimeError("boom")

    pad.register_idle_disconnect_callback(broken)
    pad.register_idle_disconnect_callback(lambda: calls.append("next"))

    async def run():
        pad._reschedule_idle_disconnect()
        await asyncio.sleep(0.05)

    asyncio.run(run())
    assert calls == ["broken", "next"]
    assert not pad.connected


def test_coordinator_listens_for_idle_timer_disconnects(monkeypatch):
    registered: dict[str, object] = {}

    class Pad:
        def register_status_callback(self, callback):
            registered["status"] = callback

        def register_disconnect_callback(self, callback):
            registered["disconnect"] = callback

        def register_connect_callback(self, callback):
            registered["connect"] = callback

        def register_idle_disconnect_callback(self, callback):
            registered["idle"] = callback

    monkeypatch.setattr(
        coordinator_mod.DataUpdateCoordinator, "__init__", lambda self, *a, **k: None
    )
    coord = coordinator_mod.WalkingPadCoordinator(None, Pad(), "e1")
    assert registered["idle"] == coord._async_handle_intended_disconnect
    assert registered["connect"] == coord._async_handle_connect


def test_stay_connected_back_on_during_disconnect_reconnects_at_once():
    # WiLink doesn't report the intended disconnect, so the coordinator has to
    # restart the reconnect itself when Stay Connected is back on by then.
    coord, pad, spawned = make_coordinator(minutes=0)
    spy_on_listeners(coord)
    report_intended_disconnect(pad, reports=False)

    async def run():
        await coord.async_set_stay_connected(False)
        pad._stay_connected = True  # switched back on in the meantime
        coord._async_handle_intended_disconnect()

    asyncio.run(run())
    assert len(spawned) == 1


def test_intended_disconnect_with_stay_connected_off_starts_no_reconnect():
    coord, pad, spawned = make_coordinator(minutes=0)
    spy_on_listeners(coord)
    report_intended_disconnect(pad, reports=False)
    asyncio.run(coord.async_set_stay_connected(False))
    coord._async_handle_intended_disconnect()
    assert spawned == []
