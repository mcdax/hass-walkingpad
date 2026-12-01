"""Fourth review round: platforms only follow a confirmed protocol."""

from __future__ import annotations

import asyncio

from bleak.exc import BleakError

import king_smith
from king_smith import const

from test_review_round3 import FTMS_KEYS, connect, setup_entry


def test_reload_during_a_failed_probe_keeps_the_confirmed_protocol(monkeypatch):
    # The library exposes the protocol it is probing before the connection
    # succeeds. An options reload then must not set the platforms up with
    # it: confirmed WiLink, a provisional FTMS probe that fails, WiLink again.
    hass, entry, controller, tasks = setup_entry(monkeypatch, "wilink")

    async def scenario():
        await king_smith.async_setup_entry(hass, entry)
        pad = hass.data[const.DOMAIN]["e1"]["device"]
        await connect(pad, controller, "wilink")  # confirmed
        controller.error = BleakError("gone")
        connecting = connect(pad, controller, "ftms")  # provisional probe ...
        entry.options = {"remote_control_enabled": True}
        await king_smith.async_update_options(hass, entry)  # ... during a reload
        await connecting  # ... fails
        controller.error = None
        await connect(pad, controller, "wilink")  # confirmed again
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert not FTMS_KEYS & hass.config_entries.sensor_keys
    assert hass.data[const.DOMAIN]["e1"]["protocol"] == "wilink"
