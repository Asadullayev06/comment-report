"""Deterministic Telegram controls; no Hermes/LLM calls."""

import html

from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import select

from src.config import settings
from src.db.base import async_session_factory
from src.db.repositories.target_repo import TargetRepository
from src.monitoring import ENABLED, STATUS, parse_source


def keyboard():
    return {"inline_keyboard": [
        [{"text": "▶ Boshlash", "callback_data": "mon:start"}, {"text": "⏹ To‘xtatish", "callback_data": "mon:stop"}],
        [{"text": "➕ Manba qo‘shish", "callback_data": "mon:add"}, {"text": "📋 Manbalar", "callback_data": "mon:sources:0"}],
        [{"text": "🔄 Hozir tekshirish", "callback_data": "mon:check"}, {"text": "📊 Holat", "callback_data": "mon:menu"}],
        [{"text": "💬 Hermes bilan suhbat", "callback_data": "mon:hermes"}],
        [{"text": "✖ Bekor qilish", "callback_data": "mon:cancel"}],
    ]}


class MonitorControls:
    def __init__(self, redis, call, mtproto=None):
        self.redis, self.call, self.mtproto = redis, call, mtproto

    async def message(self, chat, text, reply_markup=None):
        return await self.call("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML",
                                              "reply_markup": reply_markup or keyboard(), "disable_web_page_preview": True})

    async def menu(self, chat):
        enabled = await self.redis.get(ENABLED) == "1"
        raw_status = await self.redis.get(STATUS) or "Hali boshlanmagan"
        status = html.escape({"Not started": "Hali boshlanmagan", "Check queued": "Tekshiruv navbatga qo‘yildi",
                              "Finished": "Tekshiruv yakunlandi", "Checking sources…": "Manbalar tekshirilmoqda…",
                              "Stopped; in-flight requests may finish, but further reports are paused": "Monitoring to‘xtatildi"}.get(raw_status, raw_status))
        last = html.escape(await self.redis.get("monitor:last_check") or "Hali tekshirilmagan")
        await self.message(chat, f"<b>Izohlar monitoringi</b>\n{'🟢 Ishlamoqda' if enabled else '⏸ To‘xtatilgan'} · har 15 daqiqada\n"
                                f"Holat: {status}\nOxirgi yakunlangan tekshiruv: {last}\n\n"
                                "Quyidagi tugmalardan foydalaning. Istalgan mavzuda suhbatlashish uchun «Hermes bilan suhbat» tugmasini bosing.")

    async def queue(self):
        pool = await create_pool(RedisSettings.from_dsn(settings.REDIS_URL))
        try:
            await pool.enqueue_job("monitoring_cycle")
        finally:
            await pool.aclose()

    async def refresh_telegram(self):
        if self.mtproto and self.mtproto.client and self.mtproto.client.is_connected():
            await self.mtproto.refresh_monitored_chats()

    async def handle(self, update):
        """True means consumed locally; False passes the original update to Hermes."""
        callback = update.get("callback_query")
        msg = (callback or {}).get("message") or update.get("message") or {}
        user = (callback or {}).get("from") or msg.get("from") or {}
        chat = msg.get("chat") or {}
        text = msg.get("text") or ""
        command = text.split(maxsplit=1)[0].split("@")[0] if text else ""
        data = (callback or {}).get("data") or ""
        state_key = f"monitor:input:{chat.get('id')}:{user.get('id')}"
        mode_key = f"monitor:mode:{chat.get('id')}:{user.get('id')}"
        admin_chat = (user.get("id") in settings.ADMIN_TELEGRAM_IDS and chat.get("type") == "private"
                      and chat.get("id") == user.get("id"))
        pending = await self.redis.get(state_key) if user.get("id") in settings.ADMIN_TELEGRAM_IDS else None
        control = data.startswith("mon:") if callback else command in ("/start", "/monitor", "/hermes", "/monitor_start", "/monitor_stop", "/add_source", "/cancel")
        if not control and not (pending and text and not text.startswith("/")):
            if admin_chat and not callback and update.get("message"):
                if await self.redis.get(mode_key) != "hermes":
                    await self.message(chat["id"], "Istalgan mavzuda suhbatlashish uchun «💬 Hermes bilan suhbat» tugmasini bosing yoki quyidagi tugmalar orqali monitoringni boshqaring.")
                    return True
            return False
        if user.get("id") not in settings.ADMIN_TELEGRAM_IDS or chat.get("type") != "private" or chat.get("id") != user.get("id"):
            if callback:
                await self.call("answerCallbackQuery", {"callback_query_id": callback["id"], "text": "Monitoring faqat ruxsat berilgan administratorning shaxsiy chatida mavjud."})
            return True
        if callback:
            try:
                await self.call("answerCallbackQuery", {"callback_query_id": callback["id"]})
            except RuntimeError:
                pass  # A retried/old callback may already have been acknowledged.
            action = data.removeprefix("mon:")
        else:
            action = {"/hermes": "hermes", "/monitor_start": "start", "/monitor_stop": "stop", "/add_source": "add", "/cancel": "cancel"}.get(command, "menu")
            if pending and not control:
                action = pending
        if action != "hermes":
            await self.redis.set(mode_key, "monitor")
        if action == "hermes":
            await self.redis.delete(state_key)
            await self.redis.set(mode_key, "hermes")
            await self.message(chat["id"], "💬 Hermes bilan suhbat rejimi yoqildi. Istalgan savol, xabar yoki fayl yuboring.\n"
                               "Izohlar bo‘yicha avtomatik hisobotlar davom etadi.\n"
                               "Suhbat rejimidan chiqish uchun «Monitoringni boshqarish» tugmasini bosing.",
                               {"inline_keyboard": [[{"text": "⚙ Monitoringni boshqarish", "callback_data": "mon:menu"}]]})
        elif action == "cancel":
            await self.redis.delete(state_key)
            await self.menu(chat["id"])
        elif action == "add":
            if pending and not control:
                try:
                    p, kind, external, url = parse_source(text)
                except ValueError as exc:
                    await self.message(chat["id"], html.escape(str(exc)) + "\nTo‘g‘ri manba havolasini yuboring yoki «Bekor qilish» tugmasini bosing.")
                    return True
                async with async_session_factory() as session:
                    target = await TargetRepository(session).create_or_activate(p, kind, external, url=url,
                        title_or_name=external, poll_interval_seconds=900)
                    target.poll_interval_seconds = 900
                    target.target_type = kind
                    await session.commit()
                await self.redis.delete(state_key)
                await self.refresh_telegram()
                await self.message(chat["id"], f"✅ Manba qo‘shildi: {html.escape(external)} ({p}).\nMonitoring yoqilgan bo‘lsa, keyingi tekshiruvda ushbu manba ham tekshiriladi.")
            else:
                await self.redis.set(state_key, "add", ex=600)
                await self.message(chat["id"], "Keyingi xabarda profil yoki post havolasini yuboring.\nInstagram, YouTube va X: profil yoki post. Facebook: post havolasi. Telegram: @kanal yoki t.me havolasi.\nYangi postlar ham avtomatik tekshirilishi uchun profil havolasini yuboring.\nBekor qilish uchun «Bekor qilish», suhbatlashish uchun «Hermes bilan suhbat» tugmasini bosing.")
        elif action in ("start", "stop", "check"):
            if action == "stop":
                await self.redis.set(ENABLED, "0")
                await self.redis.set(STATUS, "Monitoring to‘xtatildi. Joriy so‘rov tugashi mumkin, ammo yangi hisobotlar yuborilmaydi.")
            else:
                if action == "start":
                    await self.redis.set(ENABLED, "1")
                if await self.redis.get(ENABLED) == "1":
                    await self.queue()
                    await self.redis.set(STATUS, "Tekshiruv navbatga qo‘yildi")
                else:
                    await self.message(chat["id"], "Manbalarni tekshirish uchun avval «Boshlash» tugmasini bosing.")
                    return True
            await self.menu(chat["id"])
        elif action.startswith("sources:") or action.startswith("toggle:"):
            async with async_session_factory() as session:
                repo = TargetRepository(session)
                if action.startswith("toggle:"):
                    target = await repo.get_by_id(action.split(":", 1)[1])
                    if target:
                        await repo.set_active(target.id, not target.is_active)
                        await session.commit()
                    page = 0
                else:
                    page = max(0, int(action.split(":", 1)[1]))
                from src.db.models import MonitoredTarget
                targets = (await session.execute(select(MonitoredTarget).where(
                    (MonitoredTarget.poll_interval_seconds != 0) | (MonitoredTarget.platform == "telegram")
                ).order_by(MonitoredTarget.created_at.desc()).offset(page * 8).limit(9))).scalars().all()
                for target in targets[:8]:
                    markup = {"inline_keyboard": [[{"text": "Manbani to‘xtatish" if target.is_active else "Manbani davom ettirish",
                        "callback_data": f"mon:toggle:{target.id}"}]]}
                    await self.message(chat["id"], f"<b>{html.escape(target.title_or_name or target.external_id)}</b>\n"
                        f"{html.escape(target.platform)} · {'faol' if target.is_active else 'to‘xtatilgan'}\n{html.escape(target.url or '')}", markup)
                if len(targets) > 8:
                    await self.message(chat["id"], "Boshqa manbalar:", {"inline_keyboard": [[{
                        "text": "Keyingi sahifa", "callback_data": f"mon:sources:{page + 1}"}]]})
                if not targets:
                    await self.message(chat["id"], "Bu sahifada manbalar yo‘q. Yangi manba kiritish uchun «Manba qo‘shish» tugmasini bosing.")
            await self.refresh_telegram()
        else:
            await self.redis.set(mode_key, "monitor")
            await self.redis.delete(state_key)
            await self.menu(chat["id"])
        return True
