"""Tests for taking print-finished Telegram messages back down.

Finished-print notifications accumulate in the chat until somebody collects the
plate. Acknowledging the plate as cleared removes them, so what is left in the
chat is exactly the set of prints still waiting to be picked up.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.models.notification import SentTelegramMessage
from backend.app.services.notification_service import (
    DELETABLE_ON_PLATE_CLEAR,
    NotificationService,
)


def _ok_response(message_id: int | None = None) -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    payload: dict = {"ok": True}
    if message_id is not None:
        payload["result"] = {"message_id": message_id}
    response.json.return_value = payload
    response.text = ""
    return response


def _refusal(description: str = "message can't be deleted") -> MagicMock:
    response = MagicMock()
    response.status_code = 400
    response.json.return_value = {"ok": False, "description": description}
    response.text = description
    return response


class TestTrackedEvents:
    def test_only_finished_print_events_are_tracked(self):
        # A start or error message is not about an uncollected plate
        assert {"print_complete", "print_failed", "print_stopped"} == DELETABLE_ON_PLATE_CLEAR


@pytest.mark.asyncio
class TestCapturingMessageIds:
    async def _send(self, post: AsyncMock, sent: list):
        service = NotificationService()
        client = MagicMock()
        client.post = post
        with patch.object(service, "_get_client", AsyncMock(return_value=client)):
            return await service._send_telegram(
                {"bot_token": "t", "chat_id": "-100123, -100456"}, "Print done", sent=sent
            )

    async def test_records_the_id_of_every_delivered_message(self):
        post = AsyncMock(side_effect=[_ok_response(11), _ok_response(22)])
        sent: list[tuple[str, int]] = []
        ok, _ = await self._send(post, sent)

        assert ok is True
        assert sent == [("-100123", 11), ("-100456", 22)]

    async def test_a_chat_that_failed_leaves_nothing_to_delete(self):
        post = AsyncMock(side_effect=[_ok_response(11), _refusal("chat not found")])
        sent: list[tuple[str, int]] = []
        await self._send(post, sent)

        # Only the message that actually landed is tracked
        assert sent == [("-100123", 11)]

    async def test_callers_that_do_not_care_are_unaffected(self):
        service = NotificationService()
        client = MagicMock()
        client.post = AsyncMock(return_value=_ok_response(11))
        with patch.object(service, "_get_client", AsyncMock(return_value=client)):
            ok, message = await service._send_telegram({"bot_token": "t", "chat_id": "-100123"}, "hi")

        assert (ok, message) == (True, "Message sent successfully")


@pytest.mark.asyncio
class TestDeleteOnPlateClear:
    def _service_with(self, post: AsyncMock):
        service = NotificationService()
        client = MagicMock()
        client.post = post
        return service, client

    async def _run(self, rows, post: AsyncMock):
        service, client = self._service_with(post)
        db = MagicMock()
        db.execute = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=rows)))
        db.delete = AsyncMock()
        db.commit = AsyncMock()
        with patch.object(service, "_get_client", AsyncMock(return_value=client)):
            deleted = await service.delete_printer_messages(db, printer_id=6)
        return deleted, db

    @staticmethod
    def _row(message_id: int, chat_id: str = "-100123"):
        sent = SentTelegramMessage(
            provider_id=1, printer_id=6, chat_id=chat_id, message_id=message_id, event_type="print_complete"
        )
        provider = MagicMock()
        provider.config = json.dumps({"bot_token": "t", "chat_id": chat_id})
        return (sent, provider)

    async def test_deletes_every_outstanding_message_for_the_printer(self):
        post = AsyncMock(return_value=_ok_response())
        deleted, db = await self._run([self._row(11), self._row(22)], post)

        assert deleted == 2
        assert [c.kwargs["json"]["message_id"] for c in post.await_args_list] == [11, 22]
        assert db.delete.await_count == 2

    async def test_nothing_outstanding_makes_no_api_call(self):
        post = AsyncMock()
        deleted, db = await self._run([], post)

        assert deleted == 0
        post.assert_not_awaited()

    async def test_a_message_too_old_to_delete_is_not_retried_forever(self):
        # Telegram refuses anything a bot sent over 48 hours ago
        post = AsyncMock(return_value=_refusal())
        deleted, db = await self._run([self._row(11)], post)

        assert deleted == 0
        # The row still goes, otherwise every future clear repeats the failure
        assert db.delete.await_count == 1

    async def test_one_failure_does_not_strand_the_others(self):
        post = AsyncMock(side_effect=[ConnectionError("boom"), _ok_response()])
        deleted, db = await self._run([self._row(11), self._row(22)], post)

        assert deleted == 1
        assert db.delete.await_count == 2

    async def test_a_provider_without_a_token_is_skipped_cleanly(self):
        post = AsyncMock()
        sent = SentTelegramMessage(
            provider_id=1, printer_id=6, chat_id="-100123", message_id=11, event_type="print_complete"
        )
        provider = MagicMock()
        provider.config = json.dumps({"chat_id": "-100123"})
        deleted, db = await self._run([(sent, provider)], post)

        assert deleted == 0
        post.assert_not_awaited()
        assert db.delete.await_count == 1
