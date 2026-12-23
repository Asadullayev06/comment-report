"""Browser controls with signed admin links; Telegram updates stay with Hermes."""

import hmac
from pathlib import Path
from datetime import datetime, timezone, timedelta

from aiohttp import web
import redis.asyncio as aioredis
from arq import create_pool
from arq.connections import RedisSettings

from src.config import settings
from src.db.base import async_session_factory
from src.db.repositories.target_repo import TargetRepository
from src.monitoring import ENABLED, STATUS, parse_source, valid_token


def authorize(request):
    token = request.headers.get("X-Monitor-Token", "")
    key = request.headers.get("X-API-Key", "")
    if not valid_token(token) and not (settings.OPS_API_KEY and hmac.compare_digest(key, settings.OPS_API_KEY)):
        raise web.HTTPUnauthorized(text="Open the private link from your bot, or enter OPS_API_KEY.")


async def panel(request):
    return web.Response(text=Path(__file__).with_name("monitor.html").read_text(encoding="utf-8"),
                        content_type="text/html", headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


async def controls(request):
    authorize(request)
    redis = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    try:
        async with async_session_factory() as session:
            repo = TargetRepository(session)
            if request.method == "POST":
                body = await request.json()
                action = body.get("action")
                if action in ("start", "stop", "check"):
                    if action != "check":
                        await redis.set(ENABLED, "1" if action == "start" else "0")
                    if action == "stop":
                        await redis.set(STATUS, "Stopped; any in-flight request will finish without further reports")
                    else:
                        if await redis.get(ENABLED) != "1":
                            raise web.HTTPBadRequest(text="Start monitoring first.")
                        pool = await create_pool(RedisSettings.from_dsn(settings.REDIS_URL))
                        try:
                            await pool.enqueue_job("monitoring_cycle")
                        finally:
                            await pool.aclose()
                elif action == "add":
                    try:
                        p, kind, external, url = parse_source(body.get("url", ""))
                    except ValueError as exc:
                        raise web.HTTPBadRequest(text=str(exc))
                    await repo.create_or_activate(p, kind, external, url=url,
                                                  title_or_name=body.get("name") or external,
                                                  poll_interval_seconds=900)
                    await session.commit()
                elif action == "toggle":
                    target = await repo.get_by_id(str(body.get("id", "")))
                    if not target:
                        raise web.HTTPNotFound()
                    await repo.set_active(target.id, not target.is_active)
                    await session.commit()
                else:
                    raise web.HTTPBadRequest(text="Unknown action")
                mtproto = request.app.get("mtproto")
                if mtproto and mtproto.client and mtproto.client.is_connected():
                    await mtproto.refresh_monitored_chats()
            sources = await repo.list_all(limit=500)
            enabled = await redis.get(ENABLED) == "1"
            now = datetime.now(timezone.utc)
            next_check = now.replace(minute=(now.minute // 15) * 15, second=0, microsecond=0) + timedelta(minutes=15)
            return web.json_response({"enabled": enabled, "status": await redis.get(STATUS) or "Not started",
                "last_check": await redis.get("monitor:last_check"),
                "next_check": next_check.isoformat() if enabled else None,
                "sources": [{"id": t.id, "name": t.title_or_name, "platform": t.platform, "url": t.url,
                             "active": t.is_active, "last_checked": t.last_scraped_at.isoformat() if t.last_scraped_at else None}
                            for t in sources if t.poll_interval_seconds != 0 or t.platform == "telegram"],
                "interval_minutes": 15})
    finally:
        await redis.aclose()


def register(app):
    app.router.add_get("/monitor", panel)
    app.router.add_get("/api/monitor", controls)
    app.router.add_post("/api/monitor", controls)
