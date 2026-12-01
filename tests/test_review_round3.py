"""Third review round: option checked at dispatch, one protocol for the platforms."""

from __future__ import annotations

import asyncio
import types

import pytest
from bleak.backends.device import BLEDevice
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.exceptions import HomeAssistantError

import king_smith
from king_smith import const, sensor, walkingpad

from test_review_round2 import BELT_COMMANDS
from test_smoke import make_pad as make_command_pad
from test_startup_protocol import FakeController

MAC = "AA:BB:CC:DD:EE:FF"
CONNECTED = walkingpad.WalkingPadConnectionStatus.CONNECTED
CONNECTING = walkingpad.WalkingPadConnectionStatus.CONNECTING
FTMS_KEYS = {description.key for description in sensor.FTMS_SENSORS}


# --- The option is checked right before the command goes out -------------------


@pytest.mark.parametrize("command", BELT_COMMANDS)
def test_option_turned_off_while_waiting_for_the_reconnect(command, monkeypatch):
    monkeypatch.setattr(walkingpad, "MODE_SWITCH_SETTLE_SECONDS", 0)
    trace: list[str] = []
    pad = make_command_pad(CONNECTING, False, trace)
    pad.set_remote_control_enabled(True)
    pad._connect_done.clear()  # the reconnect loop's connect is running

    async def scenario():
        task = asyncio.create_task(BELT_COMMANDS[command](pad))
        await asyncio.sleep(0.01)  # the command waits for the connect
        pad.set_remote_control_enabled(False)
        pad._connection_status = CONNECTED
        pad._connect_done.set()
        with pytest.raises(HomeAssistantError, match="Remote control is turned off"):
            await task

    asyncio.run(scenario())
    assert [call for call in trace if call != "disconnect_after_command"] == []


# --- Real async_setup_entry with fakes around it ------------------------------


class FakeEntries:
    """Config entries; set-ups of the sensor platform run the real one."""

    def __init__(self, hass):
        self.hass = hass
        self.set_up: list[list[Platform]] = []
        self.sensor_keys: set[str] = set()
        self.during_unload = None  # optional hook

    def async_update_entry(self, entry, **kwargs):
        entry.data = kwargs["data"]

    async def async_unload_platforms(self, entry, platforms):
        if self.during_unload is not None:
            self.during_unload()
        await asyncio.sleep(0)
        return True

    async def async_forward_entry_setups(self, entry, platforms):
        self.set_up.append(list(platforms))
        if Platform.SENSOR in platforms:
            entities: list = []
            await sensor.async_setup_entry(self.hass, entry, entities.extend)
            self.sensor_keys = {description.key for description in entities}


class FakeCoordinator:
    shutting_down = False
    last_update_success = True
    connected = False
    data: dict = {}

    def __init__(self, hass, device, entry_id):
        self.walkingpad_device = device

    def set_idle_disconnect_minutes(self, minutes):
        pass

    def async_add_listener(self, update_callback, context=None):
        return lambda: None


def setup_entry(monkeypatch, stored_protocol):
    """Run async_setup_entry for a nameless device; library 1.2.0 (no hint)."""
    controller = FakeController(known=False)
    controller.protocol = const.ProtocolType.UNKNOWN  # nameless: no protocol yet
    monkeypatch.setattr(walkingpad, "WalkingPadController", lambda **kwargs: controller)
    monkeypatch.setattr(king_smith, "WalkingPadCoordinator", FakeCoordinator)
    monkeypatch.setattr(king_smith, "_async_migrate_entity_ids", lambda hass, entry: None)
    # Only which sensors are set up matters here.
    monkeypatch.setattr(sensor, "WalkingPadSensor", lambda coordinator, description: description)
    # tests/conftest.py stubs the bluetooth component.
    for name, value in {
        "async_ble_device_from_address": lambda *args, **kwargs: BLEDevice(MAC, None, {}),
        "async_last_service_info": lambda *args, **kwargs: None,
        "async_register_callback": lambda *args: lambda: None,
        "BluetoothCallbackMatcher": dict,
        "BluetoothScanningMode": types.SimpleNamespace(PASSIVE="passive"),
    }.items():
        monkeypatch.setattr(king_smith.bluetooth, name, value, raising=False)

    tasks: list[asyncio.Task] = []
    hass = types.SimpleNamespace(data={})
    hass.config_entries = FakeEntries(hass)
    hass.async_create_task = lambda coro, name=None: tasks.append(
        asyncio.get_running_loop().create_task(coro)
    )
    entry = types.SimpleNamespace(
        entry_id="e1",
        title="Pad",
        data={"mac": MAC, "name": "Pad", "protocol": stored_protocol},
        options={},
        state=ConfigEntryState.LOADED,
        async_on_unload=lambda unsub: None,
        add_update_listener=lambda listener: None,
    )
    return hass, entry, controller, tasks


def connect(pad, controller, protocol):
    controller.protocol = const.ProtocolType(protocol)
    pad._connection_status = walkingpad.WalkingPadConnectionStatus.NOT_CONNECTED
    return pad.connect()


# --- Finding 2: stored protocol without the library's set_known_protocol -------


def test_stored_ftms_sets_up_ftms_entities_without_a_library_hint(monkeypatch):
    hass, entry, controller, tasks = setup_entry(monkeypatch, "ftms")

    async def scenario():
        await king_smith.async_setup_entry(hass, entry)
        assert hass.config_entries.sensor_keys >= FTMS_KEYS  # from the start
        pad = hass.data[const.DOMAIN]["e1"]["device"]
        await connect(pad, controller, "ftms")  # confirms the stored value
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert tasks == []  # already right: no reload
    assert hass.config_entries.sensor_keys >= FTMS_KEYS


def test_stored_protocol_contradicted_by_the_connection_is_corrected(monkeypatch):
    hass, entry, controller, tasks = setup_entry(monkeypatch, "wilink")

    async def scenario():
        await king_smith.async_setup_entry(hass, entry)
        assert not FTMS_KEYS & hass.config_entries.sensor_keys
        pad = hass.data[const.DOMAIN]["e1"]["device"]
        await connect(pad, controller, "ftms")
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert entry.data["protocol"] == "ftms"
    assert hass.config_entries.set_up[-1] == [Platform.SENSOR, Platform.NUMBER]
    assert hass.config_entries.sensor_keys >= FTMS_KEYS


# --- Finding 3: a reconnect probing during a reload changes nothing ------------


@pytest.mark.parametrize("probe_starts", ["before the reload", "during the unload"])
def test_reload_while_a_reconnect_probes_keeps_the_learned_protocol(
    monkeypatch, probe_starts
):
    hass, entry, controller, tasks = setup_entry(monkeypatch, "wilink")
    entries = hass.config_entries

    def probe():  # the library's protocol is UNKNOWN while it probes
        controller.protocol = const.ProtocolType.UNKNOWN

    async def scenario():
        await king_smith.async_setup_entry(hass, entry)
        pad = hass.data[const.DOMAIN]["e1"]["device"]
        await connect(pad, controller, "ftms")  # schedules the refresh
        if probe_starts == "before the reload":
            probe()
        else:
            entries.during_unload = probe
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert entries.set_up[-1] == [Platform.SENSOR, Platform.NUMBER]
    assert entries.sensor_keys >= FTMS_KEYS
    assert hass.data[const.DOMAIN]["e1"]["protocol"] == "ftms"
