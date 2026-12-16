"""The print command waits for an MQTT session the staleness check just dropped.

A long FTP upload over weak WiFi can keep a printer silent past STALE_TIMEOUT;
the staleness check in _start_print then forces a reconnect right before the
print command, which failed on the dead socket ("Failed to send print command
to printer") although the file was already on the SD card.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.services.print_scheduler import PrintScheduler


def _status(connected: bool):
    return SimpleNamespace(connected=connected, state="FINISH")


@pytest.mark.asyncio
async def test_waits_until_reconnected():
    statuses = iter([_status(False), _status(False), _status(True)])
    with (
        patch("backend.app.services.print_scheduler.printer_manager") as pm,
        patch("backend.app.services.print_scheduler.asyncio.sleep", new=AsyncMock()) as sleep,
    ):
        pm.get_status.side_effect = lambda _pid: next(statuses)
        status = await PrintScheduler._wait_for_mqtt(15, 1, timeout=20)
    assert status.connected is True
    assert sleep.await_count == 2


@pytest.mark.asyncio
async def test_gives_up_after_timeout():
    with (
        patch("backend.app.services.print_scheduler.printer_manager") as pm,
        patch("backend.app.services.print_scheduler.asyncio.sleep", new=AsyncMock()),
        patch("backend.app.services.print_scheduler.time.monotonic", side_effect=[0.0, 5.0, 25.0]),
    ):
        pm.get_status.return_value = _status(False)
        status = await PrintScheduler._wait_for_mqtt(15, 1, timeout=20)
    assert status.connected is False


@pytest.mark.asyncio
async def test_unknown_printer_returns_none():
    with patch("backend.app.services.print_scheduler.printer_manager") as pm:
        pm.get_status.return_value = None
        assert await PrintScheduler._wait_for_mqtt(99, 1) is None
