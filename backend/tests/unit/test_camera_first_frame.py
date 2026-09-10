"""Tests for how a silent camera is reported.

A printer whose live view is off still accepts the TCP connection on port 6000
and completes the handshake — it simply never sends a frame. Treating that the
same as a mid-stream drop meant a 30 second stall followed by a silent retry
loop, with nothing in the log or the UI saying what was wrong.
"""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.api.routes import camera as camera_route


class _FakeWriter:
    def close(self):
        pass

    async def wait_closed(self):
        pass


async def _collect(gen) -> list[bytes]:
    return [chunk async for chunk in gen]


@pytest.mark.asyncio
class TestSilentCamera:
    async def test_reports_a_printer_that_sends_no_video(self):
        # Connection succeeds, no frame ever arrives
        with (
            patch.object(
                camera_route,
                "generate_chamber_image_stream",
                AsyncMock(return_value=(object(), _FakeWriter())),
            ),
            patch.object(camera_route, "read_next_chamber_frame", AsyncMock(return_value=None)),
        ):
            chunks = await _collect(camera_route.generate_chamber_mjpeg_stream("10.0.0.5", "code", "A1 Mini"))

        body = b"".join(chunks)
        assert b"accepted the camera connection but sent no video" in body
        # The message has to be actionable, not just "failed"
        assert b"live view" in body

    async def test_waits_only_the_short_timeout_for_the_first_frame(self):
        read = AsyncMock(return_value=None)
        with (
            patch.object(
                camera_route,
                "generate_chamber_image_stream",
                AsyncMock(return_value=(object(), _FakeWriter())),
            ),
            patch.object(camera_route, "read_next_chamber_frame", read),
        ):
            await _collect(camera_route.generate_chamber_mjpeg_stream("10.0.0.5", "code", "A1 Mini"))

        assert read.await_args.kwargs["timeout"] == camera_route.FIRST_FRAME_TIMEOUT

    async def test_allows_a_longer_gap_once_frames_are_flowing(self):
        frames = [b"\xff\xd8jpeg\xff\xd9", None]
        read = AsyncMock(side_effect=frames)
        with (
            patch.object(
                camera_route,
                "generate_chamber_image_stream",
                AsyncMock(return_value=(object(), _FakeWriter())),
            ),
            patch.object(camera_route, "read_next_chamber_frame", read),
        ):
            chunks = await _collect(camera_route.generate_chamber_mjpeg_stream("10.0.0.5", "code", "A1 Mini"))

        timeouts = [c.kwargs["timeout"] for c in read.await_args_list]
        assert timeouts == [camera_route.FIRST_FRAME_TIMEOUT, camera_route.FRAME_TIMEOUT]
        # A stream that delivered frames and then stopped is an ordinary drop,
        # not the "no video at all" case, so it must not claim otherwise
        assert b"sent no video" not in b"".join(chunks)

    async def test_a_stream_that_works_yields_the_frame(self):
        read = AsyncMock(side_effect=[b"\xff\xd8jpeg\xff\xd9", None])
        with (
            patch.object(
                camera_route,
                "generate_chamber_image_stream",
                AsyncMock(return_value=(object(), _FakeWriter())),
            ),
            patch.object(camera_route, "read_next_chamber_frame", read),
        ):
            body = b"".join(await _collect(camera_route.generate_chamber_mjpeg_stream("10.0.0.5", "code", "A1 Mini")))

        assert b"Content-Type: image/jpeg" in body
        assert b"\xff\xd8jpeg\xff\xd9" in body

    async def test_connection_failure_still_reports_separately(self):
        with patch.object(camera_route, "generate_chamber_image_stream", AsyncMock(return_value=None)):
            body = b"".join(await _collect(camera_route.generate_chamber_mjpeg_stream("10.0.0.5", "code", "A1 Mini")))

        # Could not connect at all — a different problem from a silent camera
        assert b"Camera connection failed" in body
        assert b"sent no video" not in body


@pytest.mark.asyncio
async def test_client_disconnect_is_not_reported_as_a_silent_camera():
    event = asyncio.Event()
    event.set()
    with (
        patch.object(
            camera_route,
            "generate_chamber_image_stream",
            AsyncMock(return_value=(object(), _FakeWriter())),
        ),
        patch.object(camera_route, "read_next_chamber_frame", AsyncMock(return_value=None)),
    ):
        body = b"".join(
            await _collect(
                camera_route.generate_chamber_mjpeg_stream("10.0.0.5", "code", "A1 Mini", disconnect_event=event)
            )
        )

    assert body == b""
