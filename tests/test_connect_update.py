"""A new connection updates the entities without waiting for a status update.

An unlocked KS-Z3F (and an R3 or Z1D after the handshake) sends no Treadmill
Data while the belt stands still, so nothing else would refresh them.
"""

from __future__ import annotations

import asyncio

import pytest

from bleak.exc import BleakError
from king_smith import walkingpad
from test_idle_disconnect import make_coordinator


def connect(error: Exception | None = None) -> list[bool]:
    """Connect a silent pad and return ``connected`` as seen at each update."""
    coord, pad, _ = make_coordinator(minutes=0)
    pad._connection_status = walkingpad.WalkingPadConnectionStatus.NOT_CONNECTED
    seen: list[bool] = []
    coord.async_update_listeners = lambda: seen.append(coord.connected)
    pad.register_connect_callback(coord._async_handle_connect)

    async def library_connect():
        if error:
            raise error

    pad._controller.connect = library_connect
    pad._controller.supports_remote_control = None
    pad._protocol_callbacks = []
    pad._capability_callbacks = []
    pad._unknown_protocol_reported = False
    # make_pad() stubs connect(); run the real one.
    asyncio.run(walkingpad.WalkingPad.connect(pad))
    assert pad.connected is (error is None)
    return seen


def test_connection_without_any_data_updates_the_entities():
    assert connect() == [True]


@pytest.mark.parametrize("error", [BleakError("gone"), TimeoutError()])
def test_failed_connection_reports_nothing(error):
    assert connect(error) == []
