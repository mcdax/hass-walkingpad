"""Second review round: option guard, incomplete reloads, protocol refresh, connect wait."""

from __future__ import annotations

import asyncio
import types

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.exceptions import HomeAssistantError

import king_smith
from king_smith import const, walkingpad
from king_smith.const import WalkingPadMode

from test_review_fixes import _hass_and_entry
from test_smoke import make_pad

CONNECTED = walkingpad.WalkingPadConnectionStatus.CONNECTED
CONNECTING = walkingpad.WalkingPadConnectionStatus.CONNECTING


# --- Belt commands follow the live remote-control option ----------------------


BELT_COMMANDS = {
    "start_belt": lambda pad: pad.start_belt(),
    "start_belt_in_mode": lambda pad: pad.start_belt_in_mode(WalkingPadMode.MANUAL),
    "set_speed": lambda pad: pad.set_speed(3.0),
    "set_incline": lambda pad: pad.set_incline(2),
    "set_vibration": lambda pad: pad.set_vibration(1),
    "switch_mode_auto": lambda pad: pad.switch_mode(WalkingPadMode.AUTO),
}


@pytest.mark.parametrize("command", BELT_COMMANDS)
def test_belt_commands_are_refused_while_remote_control_is_off(command):
    trace: list[str] = []
    pad = make_pad(CONNECTED, False, trace)
    pad.set_remote_control_enabled(False)
    with pytest.raises(HomeAssistantError, match="Remote control is turned off"):
        asyncio.run(BELT_COMMANDS[command](pad))
    assert trace == []  # nothing reached the device


@pytest.mark.parametrize("command", BELT_COMMANDS)
def test_belt_commands_run_while_remote_control_is_on(command, monkeypatch):
    monkeypatch.setattr(walkingpad, "MODE_SWITCH_SETTLE_SECONDS", 0)
    trace: list[str] = []
    pad = make_pad(CONNECTED, False, trace)
    pad.set_remote_control_enabled(True)
    asyncio.run(BELT_COMMANDS[command](pad))
    assert trace and trace[-1] == "disconnect_after_command"


@pytest.mark.parametrize(
    "halt,sent",
    [
        (lambda pad: pad.stop_belt(), "stop"),
        (lambda pad: pad.pause_belt(), "pause"),
        (lambda pad: pad.switch_mode(WalkingPadMode.STANDBY), "switch_mode"),
    ],
)
def test_halts_still_work_while_remote_control_is_off(halt, sent):
    trace: list[str] = []
    pad = make_pad(CONNECTED, False, trace)
    pad.set_remote_control_enabled(False)
    asyncio.run(halt(pad))
    assert sent in trace


def test_a_start_queued_before_the_option_went_off_is_refused():
    trace: list[str] = []
    pad = make_pad(CONNECTED, False, trace)

    async def scenario():
        async with pad._ble_lock:  # e.g. a poll or another command running
            start = asyncio.create_task(pad.start_belt())
            await asyncio.sleep(0)
            pad.set_remote_control_enabled(False)
        with pytest.raises(HomeAssistantError, match="Remote control is turned off"):
            await start

    asyncio.run(scenario())
    assert "start" not in trace


def test_options_listener_hands_the_option_to_the_device_even_if_the_reload_fails():
    hass, entry, entries = _hass_and_entry(
        {"remote_control_enabled": False}, {"remote_control_enabled": True}
    )
    entries.unload_ok = False
    asyncio.run(king_smith.async_update_options(hass, entry))
    assert entries.set_up == []  # the old belt controls survive ...
    device = hass.data[const.DOMAIN]["e1"]["device"]
    assert device.remote_control_enabled == [False]  # ... but can't move the belt


# --- An incomplete reload is retried even if the options switch back ---------


def test_failed_unload_is_retried_after_the_option_is_switched_back():
    hass, entry, entries = _hass_and_entry(
        {"remote_control_enabled": False}, {"remote_control_enabled": True}
    )
    entries.unload_ok = False  # e.g. one of the platforms failed to unload
    asyncio.run(king_smith.async_update_options(hass, entry))
    entries.unload_ok = True
    entry.options = {"remote_control_enabled": True}  # back to the old value
    asyncio.run(king_smith.async_update_options(hass, entry))
    # Others may have unloaded: set them all up again.
    assert entries.set_up == [[Platform.SWITCH, Platform.NUMBER, Platform.BUTTON]]
    data = hass.data[const.DOMAIN]["e1"]
    assert data["incomplete_platforms"] == set()
    # Complete now: the next unchanged update reloads nothing.
    asyncio.run(king_smith.async_update_options(hass, entry))
    assert len(entries.set_up) == 1


def test_raising_setup_is_retried_after_the_option_is_switched_back():
    hass, entry, entries = _hass_and_entry(
        {"remote_control_enabled": False}, {"remote_control_enabled": True}
    )
    real_setup = entries.async_forward_entry_setups

    async def boom(entry_, platforms):
        raise RuntimeError("setup failed")

    entries.async_forward_entry_setups = boom
    with pytest.raises(RuntimeError):
        asyncio.run(king_smith.async_update_options(hass, entry))
    entries.async_forward_entry_setups = real_setup
    entry.options = {"remote_control_enabled": True}
    asyncio.run(king_smith.async_update_options(hass, entry))
    assert entries.set_up == [[Platform.SWITCH, Platform.NUMBER, Platform.BUTTON]]


def test_incomplete_protocol_platforms_are_reloaded_with_the_next_options_update():
    hass, entry, entries = _hass_and_entry(
        {"remote_control_enabled": True}, {"remote_control_enabled": True}
    )
    data = hass.data[const.DOMAIN]["e1"]
    data["incomplete_platforms"].add(Platform.SENSOR)  # a failed protocol refresh
    asyncio.run(king_smith.async_update_options(hass, entry))
    assert entries.set_up == [
        [Platform.SENSOR, Platform.SWITCH, Platform.NUMBER, Platform.BUTTON]
    ]


# --- Protocol learned on connecting refreshes the protocol platforms ----------


def _refresh_env(platform_protocol, protocol_now):
    hass, entry, entries = _hass_and_entry(
        {"remote_control_enabled": True}, {"remote_control_enabled": True}
    )
    entry.title = "WalkingPad"
    data = hass.data[const.DOMAIN]["e1"]
    data["platform_protocol"] = platform_protocol
    data["device"].protocol = types.SimpleNamespace(value=protocol_now)
    updates: list[dict] = []

    def update_entry(entry_, **kwargs):
        updates.append(kwargs)
        entry_.data = kwargs["data"]

    entries.async_update_entry = update_entry
    tasks: list[asyncio.Task] = []

    def create_task(coro, name=None):
        task = asyncio.get_running_loop().create_task(coro)
        tasks.append(task)
        return task

    hass.async_create_task = create_task
    return hass, entry, entries, data, updates, tasks


@pytest.mark.parametrize(
    "setup_with,learned",
    [
        ("wilink", "ftms"),  # stale stored protocol, corrected by the library
        ("unknown", "ftms"),  # new entry: probe-detected FTMS (e.g. Sperax RM-01)
        ("unknown", "sperax"),
        ("ftms", "wilink"),
    ],
)
def test_learned_protocol_reloads_the_protocol_platforms(setup_with, learned):
    hass, entry, entries, data, updates, tasks = _refresh_env(setup_with, learned)

    async def scenario():
        king_smith._async_handle_protocol_learned(hass, entry, data, learned)
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert updates[0]["data"]["protocol"] == learned
    assert entries.unloaded == [[Platform.SENSOR, Platform.NUMBER]]
    assert entries.set_up == [[Platform.SENSOR, Platform.NUMBER]]
    assert data["platform_protocol"] == learned


@pytest.mark.parametrize(
    "setup_with,learned",
    [
        ("ftms", "ftms"),  # name-detected: platforms already right
        ("unknown", "wilink"),  # same (common) entities either way
    ],
)
def test_learned_protocol_without_entity_change_reloads_nothing(setup_with, learned):
    hass, entry, entries, data, updates, tasks = _refresh_env(setup_with, learned)

    async def scenario():
        king_smith._async_handle_protocol_learned(hass, entry, data, learned)
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert updates[0]["data"]["protocol"] == learned  # still stored
    assert tasks == [] and entries.unloaded == []


def test_capability_and_protocol_learned_together_reload_once():
    hass, entry, entries, data, updates, tasks = _refresh_env("wilink", "ftms")

    async def scenario():
        # Both arrive from the same connection (capability first).
        king_smith._async_schedule_platform_refresh(
            hass, entry, data, king_smith.CONTROL_PLATFORMS
        )
        king_smith._async_handle_protocol_learned(hass, entry, data, "ftms")
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert len(tasks) == 1
    assert entries.set_up == [
        [Platform.SENSOR, Platform.SWITCH, Platform.NUMBER, Platform.BUTTON]
    ]


def test_capability_refresh_after_a_protocol_change_includes_the_sensors():
    # The capability refresh reloads the number platform (Sperax numbers
    # depend on the protocol): it records the protocol for all protocol
    # platforms, so the sensors must be set up with it as well.
    hass, entry, entries, data, updates, tasks = _refresh_env("wilink", "ftms")

    async def scenario():
        king_smith._async_schedule_platform_refresh(
            hass, entry, data, king_smith.CONTROL_PLATFORMS
        )
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert entries.set_up == [
        [Platform.SENSOR, Platform.SWITCH, Platform.NUMBER, Platform.BUTTON]
    ]
    assert data["platform_protocol"] == "ftms"


def test_protocol_learned_during_a_running_refresh_is_not_lost():
    hass, entry, entries, data, updates, tasks = _refresh_env("wilink", "wilink")
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_setup(entry_, platforms):
        entries.set_up.append(list(platforms))
        entered.set()
        await release.wait()

    entries.async_forward_entry_setups = slow_setup

    async def scenario():
        king_smith._async_schedule_platform_refresh(
            hass, entry, data, king_smith.CONTROL_PLATFORMS
        )
        await entered.wait()
        data["device"].protocol = types.SimpleNamespace(value="ftms")
        king_smith._async_handle_protocol_learned(hass, entry, data, "ftms")
        release.set()
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert entries.set_up == [
        [Platform.SWITCH, Platform.NUMBER, Platform.BUTTON],
        [Platform.SENSOR, Platform.NUMBER],
    ]


def test_protocol_refresh_waits_for_setup_and_skips_an_unloaded_entry(monkeypatch):
    hass, entry, entries, data, updates, tasks = _refresh_env("wilink", "ftms")
    entry.state = ConfigEntryState.SETUP_IN_PROGRESS
    real_sleep = asyncio.sleep

    async def fast_sleep(seconds):
        assert entries.unloaded == []  # nothing before setup finished
        entry.state = ConfigEntryState.NOT_LOADED  # setup failed / unloaded
        await real_sleep(0)

    monkeypatch.setattr(king_smith.asyncio, "sleep", fast_sleep)

    async def scenario():
        king_smith._async_handle_protocol_learned(hass, entry, data, "ftms")
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert entries.unloaded == [] and entries.set_up == []


def test_protocol_learned_while_shutting_down_is_ignored():
    hass, entry, entries, data, updates, tasks = _refresh_env("wilink", "ftms")
    data["coordinator"].shutting_down = True
    king_smith._async_handle_protocol_learned(hass, entry, data, "ftms")
    assert updates == [] and tasks == []


# --- A halt waiting for a slow connect says so --------------------------------


def test_stop_waiting_for_a_slow_connect_says_still_connecting(monkeypatch):
    # bleak-retry-connector may need longer than the command wait; the
    # connect may still succeed, so "not reachable" would be wrong.
    monkeypatch.setattr(walkingpad, "CONNECT_WAIT_SECONDS", 0.01)
    trace: list[str] = []
    pad = make_pad(CONNECTING, False, trace)
    pad._connect_done.clear()  # the reconnect loop's connect is still running
    with pytest.raises(HomeAssistantError, match="still connecting"):
        asyncio.run(pad.stop_belt())
    assert "stop" not in trace
