"""Telegram Bot API relay: Hermes polls once; monitoring updates stay local."""

import asyncio
import hmac
import json

from aiohttp import ClientSession, ClientTimeout, web
import redis.asyncio as aioredis
import structlog

from src.config import settings
from src.bot.monitor_controls import MonitorControls

UPSTREAM = "https://api.telegram.org"
logger = structlog.get_logger(__name__)


class TelegramRelay:
    def __init__(self, redis, call, controls):
        self.redis, self.call, self.controls = redis, call, controls
        self.poll_lock = asyncio.Lock()
        self.namespace = "telegram:monitor:" + settings.TELEGRAM_BOT_TOKEN.partition(":")[0]
        self.offset_key = self.namespace + ":offset"

    async def poll(self, params):
        async with self.poll_lock:
            offset = max(int(params.get("offset") or 0), int(await self.redis.get(self.offset_key) or 0))
            params = dict(params, offset=offset)
            allowed = params.get("allowed_updates")
            if isinstance(allowed, str):
                allowed = json.loads(allowed)
            if allowed:
                params["allowed_updates"] = list(dict.fromkeys(allowed + ["message", "callback_query"]))
            else:
                params["allowed_updates"] = []
            result = await self.call("getUpdates", params)
            if not result.get("ok"):
                return result
            passed = []
            prefix_offset = offset
            for update in result.get("result", []):
                update_id = int(update["update_id"])
                marker = f"{self.namespace}:handled:{update_id}"
                recorded = await self.redis.get(marker)
                consumed = recorded == "1"
                forwarded = json.loads(recorded) if recorded and recorded != "1" else None
                if forwarded:
                    passed.append(forwarded)
                    continue
                if not consumed:
                    try:
                        consumed = await self.controls.handle(update)
                    except Exception as exc:
                        # Leave this and later updates unacknowledged for retry. Never leak a
                        # failed monitoring command into an AI conversation or skip past it.
                        logger.warning("Monitoring control will retry", update_id=update_id, error_type=type(exc).__name__)
                        await asyncio.sleep(1)
                        break
                    if isinstance(consumed, dict):
                        await self.redis.set(marker, json.dumps(consumed), ex=7 * 86400)
                        passed.append(consumed)
                        continue
                    if consumed:
                        await self.redis.set(marker, "1", ex=7 * 86400)
                if consumed:
                    if not passed:
                        prefix_offset = update_id + 1
                else:
                    passed.append(update)
            if prefix_offset > offset:
                await self.redis.set(self.offset_key, str(prefix_offset))
            # Any ordinary update remains unacknowledged until Hermes supplies its offset.
            return dict(result, result=passed)


def register(app):
    async def lifetime(app):
        redis = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        session = ClientSession(timeout=ClientTimeout(total=90))

        async def call(method, params):
            async with session.post(f"{UPSTREAM}/bot{settings.TELEGRAM_BOT_TOKEN}/{method}", json=params) as response:
                result = await response.json()
                if method != "getUpdates" and not result.get("ok"):
                    raise RuntimeError(f"Telegram {method} failed ({result.get('error_code', response.status)})")
                return result

        controls = MonitorControls(redis, call, app.get("mtproto"))
        app["telegram_relay"] = TelegramRelay(redis, call, controls)
        app["telegram_session"] = session
        try:
            yield
        finally:
            await session.close()
            await redis.aclose()

    app.cleanup_ctx.append(lifetime)
    app.router.add_route("*", "/telegram/bot{token}/{method}", relay_request)
    app.router.add_get("/telegram/file/bot{token}/{path:.+}", relay_file)


def authorize(request):
    if (not settings.TELEGRAM_SHARED_BOT or not settings.TELEGRAM_BOT_TOKEN
            or not hmac.compare_digest(request.match_info["token"], settings.TELEGRAM_BOT_TOKEN)):
        raise web.HTTPNotFound()


async def relay_request(request):
    authorize(request)
    method = request.match_info["method"]
    if not method.isalnum():
        raise web.HTTPNotFound()
    # This relay supports Hermes's long-polling transport only. A Telegram
    # webhook aimed directly at Hermes would bypass deterministic routing.
    if method.lower() == "setwebhook":
        return web.json_response({"ok": False, "error_code": 400,
                                 "description": "Use polling mode for the shared monitoring relay."}, status=400)
    if method.lower() == "getupdates":
        if request.method == "GET":
            params = dict(request.query)
        elif request.content_type == "application/json":
            params = await request.json()
        else:
            params = dict(await request.post())
        params["timeout"] = min(max(int(params.get("timeout") or 0), 0), 50)
        result = await request.app["telegram_relay"].poll(params)
        return web.json_response(result)
    # Relay uploads, replies and other methods without interpreting their payload.
    upstream = f"{UPSTREAM}/bot{settings.TELEGRAM_BOT_TOKEN}/{method}"
    async with request.app["telegram_session"].request(request.method, upstream,
            params=request.query, data=request.content if request.can_read_body else None,
            headers={"Content-Type": request.headers.get("Content-Type", "application/json")}) as response:
        return web.Response(body=await response.read(), status=response.status,
                            headers={"Content-Type": response.headers.get("Content-Type", "application/json")})


async def relay_file(request):
    authorize(request)
    path = request.match_info["path"]
    if any(part in (".", "..") for part in path.split("/")):
        raise web.HTTPNotFound()
    upstream = f"{UPSTREAM}/file/bot{settings.TELEGRAM_BOT_TOKEN}/{path}"
    async with request.app["telegram_session"].get(upstream) as response:
        downstream = web.StreamResponse(status=response.status, headers={
            "Content-Type": response.headers.get("Content-Type", "application/octet-stream")})
        await downstream.prepare(request)
        async for chunk in response.content.iter_chunked(65536):
            await downstream.write(chunk)
        await downstream.write_eof()
        return downstream
