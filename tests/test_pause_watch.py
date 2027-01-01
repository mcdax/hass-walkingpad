"""Other commands while a rejected pause still watches the belt.

KingSmith pads reject PAUSE at rest and during the start countdown. The library
then watches the belt for about 8 s and pauses it if it moves.
"""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.exceptions import HomeAssistantError

from king_smith import const, walkingpad
from test_smoke import make_pad

CONNECTED = walkingpad.WalkingPadConnectionStatus.CONNECTED


class WatchingPad:
    """A pad that rejects PAUSE, with the library's rules for taking over."""

    def __init__(self, *, accepts: bool = False) -> None:
        self.trace: list[str] = []
        self.pad = make_pad(CONNECTED, False, self.trace)
        self.accepts = accepts  # PAUSE is acknowledged
        self.answered = asyncio.Event()  # the pad has answered the PAUSE
        self.answered.set()
        self.belt_moves = asyncio.Event()
        self.watch_ends = asyncio.Event()
        self.newer = asyncio.Event()
        controller = self.pad._controller
        controller.pause = self.pause
        controller.switch_mode = self.switch_mode
        for name in ("start", "stop", "set_speed"):
            setattr(controller, name, self.command(name))

    def command(self, name):
        async def run(*args):
            self.newer.set()
            self.trace.append(name)
            return True

        return run

    async def switch_mode(self, mode):
        if mode is walkingpad.OperatingMode.STANDBY:
            return await self.pad._controller.stop()
        self.trace.append("switch_mode")
        return True

    async def pause(self, on_watch):
        self.newer.set()
        self.newer = newer = asyncio.Event()
        self.trace.append("pause")
        await self.answered.wait()
        if self.accepts:
            return True
        on_watch()
        events = [newer, self.belt_moves, self.watch_ends]
        waits = [asyncio.create_task(e.wait()) for e in events]
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for wait in waits:
                wait.cancel()
        if newer.is_set():
            return False
        if self.belt_moves.is_set():
            self.trace.append("pause again")
            return True
        return False

    @property
    def commands(self) -> list[str]:
        return [t for t in self.trace if t != "disconnect_after_command"]


async def soon(awaitable):
    return await asyncio.wait_for(awaitable, 0.5)


@pytest.mark.parametrize(
    ("name", "args", "sent"),
    [
        ("start_belt", (), "start"),
        ("set_speed", (3.0,), "set_speed"),
        ("stop_belt", (), "stop"),
    ],
)
def test_newer_command_takes_over_from_a_watching_pause(name, args, sent):
    async def run():
        sim = WatchingPad()
        pause = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        assert not pause.done()
        await soon(getattr(sim.pad, name)(*args))
        await soon(pause)  # superseded, not failed: no HomeAssistantError
        assert sim.commands == ["pause", sent]
        assert not sim.pad._ble_lock.locked()
        assert sim.pad._halts_active == 0

    asyncio.run(run())


def test_second_pause_takes_over_and_reports_for_both():
    async def run():
        sim = WatchingPad()
        first = asyncio.create_task(sim.pad.pause_belt())
        second = asyncio.create_task(sim.pad.pause_belt())
        await soon(first)
        assert not second.done()
        sim.watch_ends.set()
        with pytest.raises(HomeAssistantError):
            await soon(second)

    asyncio.run(run())


def test_belt_started_by_the_countdown_is_still_paused():
    # Issue #43: nothing else is sent, so the watch goes on and halts the belt.
    async def run():
        sim = WatchingPad()
        pause = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        await soon(sim.pad.update_state())  # a poll neither waits nor interferes
        await soon(sim.pad.switch_mode(const.WalkingPadMode.MANUAL))  # nor this
        sim.belt_moves.set()
        await soon(pause)
        assert sim.commands == ["pause", "update_state", "switch_mode", "pause again"]

    asyncio.run(run())


def test_rejected_pause_is_still_reported():
    async def run():
        sim = WatchingPad()
        sim.watch_ends.set()
        with pytest.raises(HomeAssistantError):
            await soon(sim.pad.pause_belt())
        assert not sim.pad._ble_lock.locked()

    asyncio.run(run())


@pytest.mark.parametrize("accepts", [True, False])
def test_nothing_is_sent_before_the_pad_answered_the_pause(accepts):
    async def run():
        sim = WatchingPad(accepts=accepts)
        sim.answered.clear()
        pause = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        start = asyncio.create_task(sim.pad.start_belt())
        await asyncio.sleep(0.01)
        assert sim.commands == ["pause"]
        sim.answered.set()
        await soon(asyncio.gather(pause, start))
        assert sim.commands == ["pause", "start"]

    asyncio.run(run())


def test_start_requested_before_the_pause_is_still_dropped():
    async def run():
        sim = WatchingPad()
        await sim.pad._ble_lock.acquire()  # e.g. a poll
        start = asyncio.create_task(sim.pad.start_belt())
        await asyncio.sleep(0)
        pause = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0)
        sim.pad._ble_lock.release()
        await soon(start)
        await asyncio.sleep(0.01)
        sim.belt_moves.set()
        await soon(pause)
        assert sim.commands == ["pause", "pause again"]

    asyncio.run(run())


def test_link_stays_up_while_the_pause_watches(monkeypatch):
    monkeypatch.setattr(walkingpad, "IDLE_DISCONNECT_TIMEOUT_SECONDS", 0.01)

    async def run():
        sim = WatchingPad()
        pad = sim.pad
        del pad.disconnect_after_command  # the real one
        pad._stay_connected = False

        async def disconnect():
            sim.trace.append("disconnect")

        pad.disconnect = disconnect
        pause = asyncio.create_task(pad.pause_belt())
        await asyncio.sleep(0.01)
        pad._reschedule_idle_disconnect()  # fires while the pause watches
        await asyncio.sleep(0.05)
        assert await soon(pad.disconnect_if(lambda: True)) is False
        assert sim.trace == ["pause"]
        sim.belt_moves.set()
        await soon(pause)
        await asyncio.sleep(0.05)
        assert sim.trace == ["pause", "pause again", "disconnect"]

    asyncio.run(run())


def test_cancelled_pause_leaves_the_lock_to_its_new_owner():
    async def run():
        sim = WatchingPad()
        pause = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        await soon(sim.pad._ble_lock.acquire())
        pause.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pause
        assert sim.pad._ble_lock.locked()

    asyncio.run(run())


@pytest.mark.parametrize("answered", [True, False])
def test_belt_is_still_paused_if_the_replacing_pause_is_cancelled(answered):
    # The first pause gave up for the second, so the second must go on.
    async def run():
        sim = WatchingPad()
        first = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        if not answered:
            sim.answered.clear()
        second = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        sim.answered.set()
        await soon(first)
        assert sim.pad._halts_active == 1  # no idle disconnect yet
        sim.belt_moves.set()
        await asyncio.sleep(0.01)
        assert sim.commands == ["pause", "pause", "pause again"]
        assert sim.pad._halts_active == 0
        assert not sim.pad._ble_lock.locked()

    asyncio.run(run())


@pytest.mark.parametrize("standby", [True, False])
def test_replacing_stop_is_finished_if_its_caller_is_cancelled(standby):
    async def run():
        sim = WatchingPad()

        async def stop():
            sim.newer.set()
            sim.trace.append("stop")
            await sim.belt_moves.wait()
            sim.trace.append("stop again")
            return True

        sim.pad._controller.stop = stop
        first = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        second = asyncio.create_task(
            sim.pad.switch_mode(const.WalkingPadMode.STANDBY)
            if standby
            else sim.pad.stop_belt()
        )
        await asyncio.sleep(0.01)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        # Standby reports nothing itself, so there the pause does.
        assert isinstance(
            (await asyncio.gather(first, return_exceptions=True))[0],
            HomeAssistantError if standby else type(None),
        )
        assert sim.pad._halts_active == 1  # no idle disconnect yet
        sim.belt_moves.set()
        await asyncio.sleep(0.01)
        assert sim.commands == ["pause", "stop", "stop again"]
        assert sim.pad._halts_active == 0

    asyncio.run(run())


def test_speed_zero_is_a_pause():
    async def run():
        sim = WatchingPad()
        sim.pad._remote_control_enabled = False  # halting always works
        pause = asyncio.create_task(sim.pad.set_speed(0))
        await asyncio.sleep(0.01)
        assert not sim.pad._ble_lock.locked()
        sim.belt_moves.set()
        await soon(pause)
        assert sim.commands == ["pause", "pause again"]

    asyncio.run(run())


def test_cancelled_pause_does_not_hold_up_a_later_start():
    async def run():
        sim = WatchingPad()
        pause = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        pause.cancel()
        await soon(sim.pad.start_belt())
        await asyncio.sleep(0.01)
        assert sim.commands == ["pause", "start"]
        assert sim.pad._halts_active == 0

    asyncio.run(run())


def test_bluetooth_error_during_the_watch_is_reported():
    async def run():
        sim = WatchingPad()

        async def pause(on_watch):
            on_watch()
            raise walkingpad.BleakError("boom")

        sim.pad._controller.pause = pause
        with pytest.raises(HomeAssistantError, match="boom"):
            await soon(sim.pad.pause_belt())
        assert not sim.pad._ble_lock.locked()
        assert sim.pad._halts_active == 0

    asyncio.run(run())


def test_pause_overtaking_a_sound_change_is_superseded_quietly():
    async def run():
        sim = WatchingPad()
        release = asyncio.Event()

        async def set_sound(on):
            await release.wait()
            return True

        sim.pad._controller.set_sound = set_sound
        sound = asyncio.create_task(sim.pad.set_sound(True))
        await asyncio.sleep(0.01)
        pause = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        release.set()
        await soon(sound)
        await soon(sim.pad.start_belt())
        await soon(pause)
        assert sim.commands == ["pause", "start"]

    asyncio.run(run())
