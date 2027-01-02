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
    """A pad that rejects PAUSE, with the library's rules for the watch.

    A start or speed change ends it (False), and so does a halt that took
    effect (True).
    """

    def __init__(self, *, accepts: bool = False) -> None:
        self.trace: list[str] = []
        self.pad = make_pad(CONNECTED, False, self.trace)
        self.accepts = accepts  # PAUSE is acknowledged
        self.answered = asyncio.Event()  # the pad has answered the PAUSE
        self.answered.set()
        self.watches: list[asyncio.Future[bool]] = []
        controller = self.pad._controller
        controller.pause = self.pause
        controller.switch_mode = self.switch_mode
        controller.start = lambda: self.command("start", False)
        controller.set_speed = lambda _speed: self.command("set_speed", False)
        controller.stop = lambda: self.command("stop", True)

    async def command(self, name: str, halted: bool) -> bool:
        self.trace.append(name)
        self.end_watches(halted)
        return True

    async def switch_mode(self, mode) -> bool:
        if mode is walkingpad.OperatingMode.AUTO:
            return await self.command("start", False)
        if mode is walkingpad.OperatingMode.STANDBY:
            return await self.command("stop", True)
        self.trace.append("switch_mode")
        return True

    async def pause(self, on_watch) -> bool:
        self.trace.append("pause")
        await self.answered.wait()
        if self.accepts:
            self.end_watches(True)
            return True
        on_watch()
        watch = asyncio.get_running_loop().create_future()
        self.watches.append(watch)
        try:
            return await watch
        finally:
            self.watches.remove(watch)

    def end_watches(self, halted: bool) -> None:
        for watch in self.watches:
            if not watch.done():
                watch.set_result(halted)

    def belt_moves(self) -> None:
        if self.watches:
            self.trace.append("pause again")
            self.end_watches(True)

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
        ("switch_mode", (const.WalkingPadMode.AUTO,), "start"),
        ("switch_mode", (const.WalkingPadMode.STANDBY,), "stop"),
    ],
)
def test_newer_command_does_not_wait_for_a_watching_pause(name, args, sent):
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


def test_second_pause_watches_as_well():
    async def run():
        sim = WatchingPad()
        pauses = [asyncio.create_task(sim.pad.pause_belt()) for _ in range(2)]
        await asyncio.sleep(0.01)
        assert sim.commands == ["pause", "pause"]
        sim.belt_moves()
        await soon(asyncio.gather(*pauses))
        assert sim.commands == ["pause", "pause", "pause again"]

    asyncio.run(run())


@pytest.mark.parametrize("newer", ["pause_belt", "stop_belt"])
def test_cancelled_newer_halt_leaves_the_watch_alone(newer):
    async def run():
        sim = WatchingPad()
        pause = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        sim.pad._controller.stop = asyncio.Event().wait  # never answers
        other = asyncio.create_task(getattr(sim.pad, newer)())
        await asyncio.sleep(0.01)
        other.cancel()
        await asyncio.wait([other])
        assert not pause.done()
        assert sim.pad._halts_active == 1  # no idle disconnect yet
        assert not sim.pad._ble_lock.locked()
        sim.belt_moves()
        await soon(pause)
        assert sim.commands[-1] == "pause again"
        assert sim.pad._halts_active == 0

    asyncio.run(run())


def test_belt_started_by_the_countdown_is_still_paused():
    # Issue #43: nothing else is sent, so the watch goes on and halts the belt.
    async def run():
        sim = WatchingPad()
        pause = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        await soon(sim.pad.update_state())  # a poll neither waits nor interferes
        await soon(sim.pad.switch_mode(const.WalkingPadMode.MANUAL))  # nor this
        sim.belt_moves()
        await soon(pause)
        assert sim.commands == ["pause", "update_state", "switch_mode", "pause again"]

    asyncio.run(run())


def test_rejected_pause_is_still_reported():
    async def run():
        sim = WatchingPad()
        pause = asyncio.create_task(sim.pad.pause_belt())
        await asyncio.sleep(0.01)
        sim.end_watches(False)  # the belt stayed at rest
        with pytest.raises(HomeAssistantError):
            await soon(pause)
        assert not sim.pad._ble_lock.locked()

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


@pytest.mark.parametrize(
    ("name", "args"), [("start_belt", ()), ("set_speed", (3.0,))]
)
def test_command_waiting_for_the_repeated_pause_is_dropped_by_a_halt(name, args):
    async def run():
        sim = WatchingPad()
        answered = asyncio.Event()
        sim.pad._controller.wait_for_pending_pause = answered.wait
        on = asyncio.create_task(getattr(sim.pad, name)(*args))
        await asyncio.sleep(0.01)
        off = asyncio.create_task(sim.pad.stop_belt())
        await asyncio.sleep(0.01)
        answered.set()
        await soon(asyncio.gather(on, off))
        assert sim.commands == ["stop"]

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
        sim.belt_moves()
        await soon(pause)
        assert sim.commands == ["pause", "pause again"]

    asyncio.run(run())


def test_speed_zero_is_a_pause():
    async def run():
        sim = WatchingPad()
        sim.pad._remote_control_enabled = False  # halting always works
        pause = asyncio.create_task(sim.pad.set_speed(0))
        await asyncio.sleep(0.01)
        assert not sim.pad._ble_lock.locked()
        sim.belt_moves()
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
        sim.belt_moves()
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
