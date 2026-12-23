import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

import src.monitoring as monitor
import src.api.monitor as api
from src.config import settings
from src.db.base import Base
from src.db.models import Comment, ReportDelivery, MonitorSourcePost
from src.db.repositories.target_repo import TargetRepository
from src.db.repositories.comment_repo import CommentRepository
from src.db.repositories.author_repo import AuthorRepository
from src.schemas.comment import NormalizedComment


class Redis:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, nx=False, **kwargs):
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True

    async def eval(self, script, count, key, value):
        if self.data.get(key) == value:
            del self.data[key]

    async def aclose(self):
        pass


@pytest.fixture
async def db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(monitor, "async_session_factory", factory)
    monkeypatch.setattr(api, "async_session_factory", factory)
    yield factory
    await engine.dispose()


def test_signed_links_expire_and_cannot_be_forged(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_TELEGRAM_IDS", [123])
    token = monitor.launch_token(123)
    assert monitor.valid_token(token)
    assert not monitor.valid_token(token.replace("123:", "456:"))
    assert not monitor.valid_token(monitor.launch_token(123, int(time.time()) - 1))
    assert not monitor.valid_token(monitor.launch_token(456))


@pytest.mark.parametrize("url,platform,kind,external", [
    ("https://instagram.com/company", "instagram", "account_feed", "company"),
    ("https://youtube.com/@company/videos", "youtube", "account_feed", "@company"),
    ("https://x.com/company", "x", "account_feed", "company"),
    ("https://x.com/company/status/123", "x", "post_url", "123"),
    ("https://facebook.com/company/posts/123", "facebook", "post_url", "123"),
    ("@company", "telegram", "telegram_chat", "company"),
])
def test_sources(url, platform, kind, external):
    assert monitor.parse_source(url)[:3] == (platform, kind, external)


def test_untrusted_hosts_and_unsupported_facebook_profile():
    for url in ("https://instagram.com.evil.test/company", "http://localhost/test", "https://facebook.com/company"):
        with pytest.raises(ValueError):
            monitor.parse_source(url)


async def test_controls_auth_add_pause_and_stop(db, monkeypatch):
    redis = Redis()
    monkeypatch.setattr(api.aioredis, "from_url", lambda *a, **kw: redis)
    monkeypatch.setattr(settings, "ADMIN_TELEGRAM_IDS", [123])
    app = web.Application()
    api.register(app)
    async with TestClient(TestServer(app)) as client:
        assert (await client.get("/api/monitor")).status == 401
        headers = {"X-Monitor-Token": monitor.launch_token(123)}
        response = await client.post("/api/monitor", headers=headers, json={"action": "add", "url": "https://x.com/company/status/123"})
        data = await response.json()
        assert response.status == 200
        assert not data["enabled"]
        source = data["sources"][0]
        response = await client.post("/api/monitor", headers=headers, json={"action": "toggle", "id": source["id"]})
        assert (await response.json())["sources"][0]["active"] is False
        response = await client.post("/api/monitor", headers=headers, json={"action": "stop"})
        assert (await response.json())["next_check"] is None


async def test_delivery_acknowledgements_retry_and_paused_sources(db, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_TELEGRAM_IDS", [123, 456])
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "test")
    sent = AsyncMock()
    bot = SimpleNamespace(send_message=sent, session=SimpleNamespace(close=AsyncMock()))
    monkeypatch.setattr(monitor, "Bot", lambda *a: bot)
    monkeypatch.setattr(monitor.asyncio, "sleep", AsyncMock())
    redis = Redis()
    await redis.set(monitor.ENABLED, "1")
    async with db() as s:
        source = await TargetRepository(s).create_or_activate("x", "post_url", "123")
        author = await AuthorRepository(s).upsert_author("x", "author-id", username="author<script>")
        c = await CommentRepository(s).insert_single("x", "c1", "Company <test> & feedback", target_id=source.id, author_id=author.id)
        c.llm_status = "evaluated"
        c.llm_reason = "Useful & detailed"
        await s.commit()
        source_id = source.id
    await monitor.deliver_reports(redis)
    assert sent.await_count == 2
    assert "author&lt;script&gt;" in sent.call_args.args[1]
    assert "author-id" in sent.call_args.args[1]
    await monitor.deliver_reports(redis)
    assert sent.await_count == 2
    async with db() as s:
        assert len((await s.execute(select(ReportDelivery))).scalars().all()) == 2
        c = await CommentRepository(s).insert_single("x", "c2", "More feedback", target_id=source_id)
        c.llm_status = "failed"
        await TargetRepository(s).set_active(source_id, False)
        await s.commit()
    await monitor.deliver_reports(redis)
    assert sent.await_count == 2
    async with db() as s:
        await TargetRepository(s).set_active(source_id, True)
        await s.commit()
    sent.side_effect = RuntimeError("Temporary delivery failure")
    with pytest.raises(RuntimeError):
        await monitor.deliver_reports(redis)
    sent.side_effect = None
    await monitor.deliver_reports(redis)
    assert sent.await_count == 5  # failed send plus two successful recipient retries


async def test_cycle_discovers_posts_deduplicates_and_honors_stop(db, monkeypatch):
    redis = Redis()
    collector = SimpleNamespace(stop=AsyncMock(), fetch_profile_recent_posts=AsyncMock(return_value=[{"shortcode": "123", "url": "https://x.com/company/status/123"}]))
    async def comments(*a, **kw):
        yield NormalizedComment(platform="x", external_comment_id="c1", target_external_id="123", author_external_id="author", content_text="Detailed company feedback for this test", source_name="Company")
    collector.fetch_comments = comments
    monkeypatch.setattr(monitor, "collector_for", lambda *a: collector)
    monkeypatch.setattr(monitor, "MicroBatchProcessor", lambda: SimpleNamespace(process_all_pending=AsyncMock()))
    monkeypatch.setattr(monitor, "deliver_reports", AsyncMock())
    async with db() as s:
        await TargetRepository(s).create_or_activate("x", "account_feed", "company")
        await s.commit()
    await monitor.monitoring_cycle({"redis": redis})
    collector.fetch_profile_recent_posts.assert_not_awaited()
    await redis.set(monitor.ENABLED, "1")
    await monitor.monitoring_cycle({"redis": redis})
    await monitor.monitoring_cycle({"redis": redis})
    async with db() as s:
        assert len((await s.execute(select(Comment))).scalars().all()) == 1
        assert len((await s.execute(select(MonitorSourcePost))).scalars().all()) == 1
    assert await redis.get("monitor:lock") is None
    await redis.set(monitor.ENABLED, "0")
    await monitor.monitoring_cycle({"redis": redis})
    assert collector.fetch_profile_recent_posts.await_count == 2
