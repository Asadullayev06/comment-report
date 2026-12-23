import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.api.telegram_relay import TelegramRelay, authorize
from src.bot.monitor_controls import MonitorControls, keyboard
from src.config import settings
from src.monitoring import ENABLED
from tests.test_monitoring import Redis


def message(update_id, text="Hello Hermes", user=123):
    return {"update_id": update_id, "message": {"message_id": update_id, "date": 1,
        "chat": {"id": user, "type": "private"}, "from": {"id": user}, "text": text}}


def callback(update_id, action, user=123):
    return {"update_id": update_id, "callback_query": {"id": str(update_id), "from": {"id": user},
        "data": "mon:" + action, "message": message(update_id, user=user)["message"]}}


class Store(Redis):
    async def delete(self, key):
        self.data.pop(key, None)


@pytest.fixture
def controls(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_TELEGRAM_IDS", [123])
    redis, call = Store(), AsyncMock(return_value={"ok": True, "result": {}})
    handler = MonitorControls(redis, call)
    handler.queue = AsyncMock()
    return handler, redis, call


async def test_monitoring_controls_are_local_and_conversation_is_passed(controls):
    handler, redis, call = controls
    ordinary = message(1)
    assert await handler.handle(ordinary) is True
    assert await handler.handle(message(2, "/monitor")) is True
    assert await handler.handle(callback(3, "start")) is True
    assert await redis.get(ENABLED) == "1"
    handler.queue.assert_awaited_once()
    assert await handler.handle(callback(4, "stop")) is True
    assert await redis.get(ENABLED) == "0"
    assert await handler.handle(callback(5, "hermes")) is True
    assert await handler.handle(message(6, "/commands")) is False
    assert await handler.handle(message(7, "Let's discuss another topic")) is False
    assert await handler.handle(message(8, "/monitor")) is True
    assert await handler.handle(message(9, "A message in monitoring mode")) is True
    assert await redis.get(ENABLED) == "0"


async def test_unauthorized_user_cannot_start_monitoring(controls):
    handler, redis, call = controls
    assert await handler.handle(callback(1, "start", user=999)) is True
    assert await redis.get(ENABLED) is None
    handler.queue.assert_not_awaited()
    await handler.handle(callback(2, "add"))
    assert await redis.get("monitor:input:123:123") == "add"
    await handler.handle(callback(3, "cancel"))
    assert await redis.get("monitor:input:123:123") is None


async def test_add_source_and_general_hermes_mode_are_independent(controls, monkeypatch):
    handler, redis, call = controls
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from sqlalchemy import select
    import src.bot.monitor_controls as module
    from src.db.base import Base
    from src.db.models import MonitoredTarget, Comment
    from src.db.repositories.comment_repo import CommentRepository
    from src.db.repositories.author_repo import AuthorRepository
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(module, "async_session_factory", factory)
    try:
        await handler.handle(callback(1, "add"))
        assert await handler.handle(message(2, "https://x.com/company")) is True
        assert await redis.get("monitor:input:123:123") is None
        async with factory() as session:
            source = (await session.execute(select(MonitoredTarget))).scalar_one()
            assert source.target_type == "account_feed"
            author = await AuthorRepository(session).upsert_author("x", "public-author", username="writer")
            comment = await CommentRepository(session).insert_single("x", "c1", "Company feedback", source.id, author.id)
            await session.commit()
            cid = comment.id
        await redis.set(ENABLED, "1")
        assert await handler.handle(callback(3, "hermes")) is True
        assert await handler.handle(message(4, "Summarize today")) is False
        assert await handler.handle(message(5, "Help me with something unrelated")) is False
        assert await redis.get(ENABLED) == "1"
        voice = message(6)
        del voice["message"]["text"]
        voice["message"]["voice"] = {"file_id": "attachment"}
        assert await handler.handle(voice) is False
        assert await handler.handle(message(7, "/monitor")) is True
        assert await redis.get(ENABLED) == "1"
        assert await handler.handle(voice) is True
        # Old report buttons cannot inject a comment-specific AI request anymore.
        assert await handler.handle(callback(8, f"author:{cid}")) is True
        assert await redis.get("monitor:mode:123:123") == "monitor"
    finally:
        await engine.dispose()


async def test_poll_filters_controls_without_skipping_unacknowledged_conversation():
    redis = Store()
    updates = [message(10, "/monitor"), message(11), callback(12, "stop"), message(13, "Summarize today")]
    upstream = AsyncMock(return_value={"ok": True, "result": updates})
    handler = SimpleNamespace(handle=AsyncMock(side_effect=[True, False, True, False]))
    relay = TelegramRelay(redis, upstream, handler)
    result = await relay.poll({"offset": 0, "allowed_updates": '["message"]'})
    assert [u["update_id"] for u in result["result"]] == [11, 13]
    assert await redis.get(relay.offset_key) == "11"  # never acknowledges ordinary update 11
    assert "callback_query" in upstream.call_args.args[1]["allowed_updates"]
    handler.handle.reset_mock(side_effect=True)
    handler.handle.side_effect = [False, False]
    upstream.return_value = {"ok": True, "result": updates[1:]}
    result = await relay.poll({"offset": 11})
    assert [u["update_id"] for u in result["result"]] == [11, 13]
    assert handler.handle.await_count == 2  # stop is not executed twice


async def test_all_control_updates_advance_offset_and_failure_is_retryable():
    redis = Store()
    upstream = AsyncMock(return_value={"ok": True, "result": [callback(1, "stop"), callback(2, "menu")]})
    handler = SimpleNamespace(handle=AsyncMock(side_effect=[True, RuntimeError("Redis temporarily unavailable")]))
    relay = TelegramRelay(redis, upstream, handler)
    assert (await relay.poll({}))["result"] == []
    assert await redis.get(relay.offset_key) == "2"
    upstream.return_value = {"ok": True, "result": [callback(2, "menu")]}
    handler.handle.side_effect = [True]
    await relay.poll({})
    assert upstream.call_args.args[1]["offset"] == 2
    assert await redis.get(relay.offset_key) == "3"


async def test_talk_button_only_opens_general_conversation(controls):
    handler, redis, call = controls
    original = callback(30, "hermes")
    upstream = AsyncMock(return_value={"ok": True, "result": [original]})
    relay = TelegramRelay(redis, upstream, handler)
    assert (await relay.poll({}))["result"] == []
    assert await redis.get(relay.offset_key) == "31"
    normal = message(31, "Can we discuss an unrelated topic?")
    upstream.return_value = {"ok": True, "result": [normal]}
    assert (await relay.poll({"offset": 31}))["result"] == [normal]
    await relay.poll({"offset": 31})
    assert upstream.call_args.args[1]["offset"] == 31


def test_relay_authentication_and_button_namespace(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_SHARED_BOT", True)
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "123:secret")
    authorize(SimpleNamespace(match_info={"token": "123:secret"}))
    with pytest.raises(web.HTTPNotFound):
        authorize(SimpleNamespace(match_info={"token": "wrong"}))
    assert all(b["callback_data"].startswith("mon:") for row in keyboard()["inline_keyboard"] for b in row)


async def test_http_relay_preserves_hermes_requests_and_file_downloads(monkeypatch):
    import src.api.telegram_relay as module
    monkeypatch.setattr(settings, "TELEGRAM_SHARED_BOT", True)
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "123:secret")
    monkeypatch.setattr(settings, "ADMIN_TELEGRAM_IDS", [123])
    redis = Store()
    await redis.set("monitor:mode:123:123", "hermes")
    monkeypatch.setattr(module.aioredis, "from_url", lambda *a, **k: redis)
    uploads = []
    async def upstream(request):
        if request.path.endswith("getUpdates"):
            return web.json_response({"ok": True, "result": [message(7)]})
        if "/file/" in request.path:
            return web.Response(body=b"fake voice attachment", content_type="audio/ogg")
        uploads.append(await request.read())
        return web.json_response({"ok": True, "result": {"message_id": 9}})
    upstream_app = web.Application()
    upstream_app.router.add_route("*", "/{path:.*}", upstream)
    async with TestServer(upstream_app) as upstream_server:
        monkeypatch.setattr(module, "UPSTREAM", str(upstream_server.make_url("")).rstrip("/"))
        app = web.Application()
        module.register(app)
        async with TestClient(TestServer(app)) as client:
            assert (await client.post("/telegram/botwrong/getUpdates", json={})).status == 404
            response = await client.post("/telegram/bot123:secret/getUpdates", json={"timeout": 0})
            assert (await response.json())["result"] == [message(7)]
            response = await client.post("/telegram/bot123:secret/sendMessage", data=b'{"text":"Hermes response"}', headers={"Content-Type": "application/json"})
            assert (await response.json())["ok"] is True
            assert uploads == [b'{"text":"Hermes response"}']
            response = await client.get("/telegram/file/bot123:secret/voice/file.ogg")
            assert await response.read() == b"fake voice attachment"
            assert response.content_type == "audio/ogg"
            assert (await client.post("/telegram/bot123:secret/setWebhook", json={"url": "https://example.com"})).status == 400
