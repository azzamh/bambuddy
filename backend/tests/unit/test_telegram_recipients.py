"""Tests for notifying several Telegram subscribers from one provider.

A print farm usually wants the whole team told when a job finishes. Before
this, one provider carried a single chat ID, so each extra person meant another
provider with the same bot token and the same event boxes ticked again.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services.notification_service import NotificationService


def _response(ok: bool = True, status: int = 200, description: str = "") -> MagicMock:
    response = MagicMock()
    response.status_code = status
    response.json.return_value = {"ok": ok, "description": description}
    response.text = description
    return response


class TestParseChatIds:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("123", ["123"]),
            ("123,456", ["123", "456"]),
            ("123, 456 , 789", ["123", "456", "789"]),
            ("123;456", ["123", "456"]),
            ("123\n456", ["123", "456"]),
            ("123 456", ["123", "456"]),
        ],
    )
    def test_accepts_the_usual_separators(self, raw, expected):
        assert NotificationService._parse_chat_ids(raw) == expected

    def test_keeps_group_and_channel_ids_intact(self):
        # Groups are negative, channels are @names — neither must be mangled
        assert NotificationService._parse_chat_ids("-1001234567890, @mychannel") == [
            "-1001234567890",
            "@mychannel",
        ]

    def test_drops_duplicates_so_nobody_is_messaged_twice(self):
        assert NotificationService._parse_chat_ids("123, 456, 123") == ["123", "456"]

    @pytest.mark.parametrize("raw", ["", "   ", ",,", None])
    def test_nothing_configured_yields_nothing(self, raw):
        assert NotificationService._parse_chat_ids(raw) == []


@pytest.mark.asyncio
class TestSendTelegram:
    async def _send(self, chat_id: str, post: AsyncMock):
        service = NotificationService()
        client = MagicMock()
        client.post = post
        with patch.object(service, "_get_client", AsyncMock(return_value=client)):
            return await service._send_telegram({"bot_token": "t", "chat_id": chat_id}, "Print done")

    async def test_messages_every_subscriber(self):
        post = AsyncMock(return_value=_response())
        ok, message = await self._send("111, 222, 333", post)

        assert ok is True
        assert post.await_count == 3
        assert [c.kwargs["json"]["chat_id"] for c in post.await_args_list] == ["111", "222", "333"]
        assert "3 chats" in message

    async def test_one_bad_recipient_does_not_stop_the_others(self):
        post = AsyncMock(side_effect=[_response(), _response(ok=False, description="chat not found"), _response()])
        ok, message = await self._send("111, 222, 333", post)

        # Everyone reachable still got it
        assert post.await_count == 3
        # ...but the miss is reported rather than swallowed
        assert ok is False
        assert "Sent to 2 of 3" in message
        assert "222: chat not found" in message

    async def test_a_raised_error_is_contained_to_that_recipient(self):
        post = AsyncMock(side_effect=[ConnectionError("boom"), _response()])
        ok, message = await self._send("111, 222", post)

        assert post.await_count == 2
        assert ok is False
        assert "111: boom" in message

    async def test_single_recipient_keeps_the_original_message(self):
        post = AsyncMock(return_value=_response())
        ok, message = await self._send("111", post)

        assert (ok, message) == (True, "Message sent successfully")

    async def test_single_recipient_failure_keeps_the_original_message(self):
        post = AsyncMock(return_value=_response(ok=False, description="bad token"))
        ok, message = await self._send("111", post)

        assert ok is False
        assert message == "Telegram error: bad token"

    async def test_photo_notifications_also_reach_everyone(self):
        post = AsyncMock(return_value=_response())
        service = NotificationService()
        client = MagicMock()
        client.post = post
        with patch.object(service, "_get_client", AsyncMock(return_value=client)):
            ok, _ = await service._send_telegram(
                {"bot_token": "t", "chat_id": "111,222"}, "Print done", image_data=b"jpeg"
            )

        assert ok is True
        assert post.await_count == 2
        assert [c.kwargs["data"]["chat_id"] for c in post.await_args_list] == ["111", "222"]

    async def test_missing_configuration_is_rejected(self):
        post = AsyncMock()
        ok, message = await self._send("", post)

        assert ok is False
        assert "required" in message
        post.assert_not_awaited()
