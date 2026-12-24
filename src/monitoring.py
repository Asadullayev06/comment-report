"""Automatic source monitoring and delivery, independent of Hermes."""

import asyncio
import hashlib
import hmac
import html
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import redis.asyncio as aioredis
import structlog
from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select, or_

from src.config import settings
from src.db.base import async_session_factory
from src.db.models import Comment, MonitoredTarget, PlatformAuthor, ReportDelivery, MonitorSourcePost
from src.db.repositories.target_repo import TargetRepository
from src.db.repositories.author_repo import AuthorRepository
from src.db.repositories.comment_repo import CommentRepository
from src.collectors.pool_manager import SessionPoolManager
from src.collectors.instagram import InstagramCollector
from src.collectors.youtube import YouTubeCollector
from src.collectors.twitter_x import TwitterXCollector
from src.collectors.facebook import FacebookCollector
from src.llm.processor import MicroBatchProcessor

logger = structlog.get_logger(__name__)
ENABLED = "monitor:enabled"
STATUS = "monitor:status"


def launch_token(admin_id, expires=None):
    expires = expires or int(time.time()) + 7 * 86400
    payload = f"{admin_id}:{expires}"
    signature = hmac.new(settings.SESSION_ENCRYPTION_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}:{signature}"


def valid_token(token):
    try:
        admin, expires, signature = token.split(":")
        return (int(admin) in settings.ADMIN_TELEGRAM_IDS and int(expires) > time.time()
                and hmac.compare_digest(launch_token(admin, int(expires)), token))
    except (ValueError, TypeError):
        return False


async def send_control_links(bot):
    from src.bot.monitor_controls import keyboard
    for admin in settings.ADMIN_TELEGRAM_IDS:
        try:
            await bot.send_message(admin, "Izohlar monitoringi · tekshiruv har 15 daqiqada.\n"
                                   "Manbalarni quyidagi tugmalar orqali boshqaring. Suhbatlashish uchun «Hermes bilan suhbat» tugmasini bosing.",
                                   reply_markup=InlineKeyboardMarkup.model_validate(keyboard()))
        except Exception:
            logger.warning("Could not send Telegram monitoring controls", admin=admin)


def parse_source(raw):
    """Only known platform URLs; bare @handles explicitly mean Telegram."""
    raw = raw.strip()
    if raw.startswith("@"):
        raw = "https://t.me/" + raw[1:]
    u = urlsplit(raw if "://" in raw else "https://" + raw)
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if u.scheme != "https" or u.username or u.password:
        raise ValueError("Ijtimoiy tarmoq profili yoki postining HTTPS havolasini yuboring.")
    parts = [p for p in u.path.split("/") if p]
    platform = {"instagram.com": "instagram", "youtube.com": "youtube", "youtu.be": "youtube",
                "x.com": "x", "twitter.com": "x", "facebook.com": "facebook", "t.me": "telegram"}.get(host)
    if not platform or not parts:
        raise ValueError("Telegram, Instagram, YouTube, X yoki Facebook havolasini yuboring.")
    if platform == "telegram":
        return platform, "telegram_chat", parts[0], raw
    from src.bot.handlers.targets import detect_platform_and_id
    profile = ((platform == "instagram" and parts[0] not in ("p", "reel", "reels"))
               or (platform == "x" and "status" not in parts)
               or (platform == "youtube" and host != "youtu.be" and parts[0] not in ("watch", "shorts", "live", "embed")))
    if platform == "facebook" and not ("posts" in parts or "videos" in parts or u.query or parts[0].isdigit()):
        raise ValueError("Facebook profillarini avtomatik tekshirish hali qo‘llab-quvvatlanmaydi. Postning bevosita havolasini yuboring.")
    if profile:
        external = ("/".join(parts[:2]) if platform == "youtube" and parts[0] in ("channel", "c", "user") else parts[0])
        return platform, "account_feed", external, raw
    p, kind, external, _ = detect_platform_and_id(raw)
    if platform == "facebook":
        from urllib.parse import parse_qs
        external = (parse_qs(u.query).get("story_fbid") or [parts[-1]])[0]
    return p, kind, external, raw


def collector_for(platform, pool):
    return {"instagram": lambda: InstagramCollector(pool), "youtube": YouTubeCollector,
            "x": lambda: TwitterXCollector(pool), "facebook": lambda: FacebookCollector(pool)}[platform]()


async def ingest_post(session, collector, target, redis):
    authors, comments = AuthorRepository(session), CommentRepository(session)
    count = 0
    async for c in collector.fetch_comments(target, cursor=None, limit=200):
        if await redis.get(ENABLED) != "1":
            break
        author = await authors.upsert_author(platform=c.platform, external_user_id=c.author_external_id,
                                             username=c.author_username, display_name=c.author_display_name,
                                             profile_url=c.author_profile_url)
        inserted = await comments.insert_single(
            platform=c.platform, external_comment_id=c.external_comment_id, content_text=c.content_text,
            target_id=target.id, author_id=author.id, parent_external_id=c.parent_external_id,
            source_name=c.source_name, post_url=c.post_url, comment_url=c.comment_url,
            published_at=c.published_at, child_comment_count=c.child_comment_count)
        count += bool(inserted)
    await TargetRepository(session).update_cursor(target.id, increment_comments=count)
    await session.commit()
    # Existing micro-batch implementation; no change to its prompt or rubric.
    await MicroBatchProcessor().process_all_pending(session=session, target_id=target.id,
                                                    redis_client=None, max_batches=100)
    return count


def comment_report(comment, author):
    esc = lambda value: html.escape(str(value or "Noma’lum"), quote=True)
    identity = "@" + author.username if author and author.username else (author.display_name if author else "Noma’lum")
    uid = author.external_user_id if author else "Noma’lum"
    state = {"pending": "kutilmoqda", "processing": "tahlil qilinmoqda", "failed": "tahlilda xatolik",
             "skipped_prefilter": "qisqa yoki sodda izoh — tahlil o‘tkazilmadi", "evaluated": "tahlil qilindi"}.get(comment.llm_status, comment.llm_status)
    text = (f"💬 <b>Yangi izoh · {esc(comment.platform)}</b>\n"
            f"Manba: {esc(comment.source_name)}\nMuallif: {esc(identity)} · ID: <code>{esc(uid)}</code>\n\n"
            f"<blockquote>{esc(comment.content_text[:1600])}</blockquote>\n"
            f"Tahlil: {esc((comment.llm_reason or state)[:650])}\n"
            f"Baho: {comment.severity_score if comment.severity_score is not None else 'kutilmoqda'}/10")
    link = comment.comment_url or comment.post_url
    if link and urlsplit(link).scheme in ("https", "http"):
        text += f'\n<a href="{esc(link)}">Izoh yoki postni ochish</a>'
    return text


async def deliver_reports(redis):
    """Persist per-admin delivery acknowledgements; failed sends remain retryable."""
    if not settings.TELEGRAM_BOT_TOKEN:
        return
    bot = Bot(settings.TELEGRAM_BOT_TOKEN)
    try:
        for admin in settings.ADMIN_TELEGRAM_IDS:
            async with async_session_factory() as session:
                delivered = select(ReportDelivery.comment_id).where(ReportDelivery.chat_id == str(admin))
                active = select(MonitoredTarget.id).where(MonitoredTarget.is_active.is_(True))
                discovered = select(MonitorSourcePost.post_id).where(MonitorSourcePost.source_id.in_(active))
                rows = (await session.execute(select(Comment, PlatformAuthor).outerjoin(
                    PlatformAuthor, Comment.author_id == PlatformAuthor.id).where(
                    Comment.id.not_in(delivered),
                    or_(Comment.target_id.in_(active), Comment.target_id.in_(discovered)),
                    Comment.llm_status.in_(["evaluated", "skipped_prefilter", "failed"])
                    ).order_by(Comment.ingested_at).limit(100))).all()
                for comment, author in rows:
                    if await redis.get(ENABLED) != "1":
                        return
                    await bot.send_message(admin, comment_report(comment, author), parse_mode=ParseMode.HTML,
                                           disable_web_page_preview=True,
                                           reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                                               InlineKeyboardButton(text="💬 Hermes bilan suhbat", callback_data="mon:hermes")],
                                               [InlineKeyboardButton(text="⚙ Monitoringni boshqarish", callback_data="mon:menu")]]))
                    session.add(ReportDelivery(comment_id=comment.id, chat_id=str(admin)))
                    await session.commit()
                    await asyncio.sleep(1.2)
    finally:
        await bot.session.close()


async def monitoring_cycle(ctx):
    redis = ctx["redis"]
    if await redis.get(ENABLED) != "1":
        return
    lock = str(time.time_ns())
    if not await redis.set("monitor:lock", lock, nx=True, ex=3600):
        return
    errors = []
    try:
        await redis.set(STATUS, "Manbalar tekshirilmoqda…")
        async with async_session_factory() as session:
            sources = await TargetRepository(session).get_active_targets()
        for source in sources:
            # Generated post targets have is_active=False; only configured sources run here.
            if await redis.get(ENABLED) != "1":
                break
            if source.platform == "telegram":
                continue  # Passive listener already ingests these continuously.
            collector = None
            try:
                async with async_session_factory() as session:
                    collector = collector_for(source.platform, SessionPoolManager(session))
                    target = await TargetRepository(session).get_by_id(source.id)
                    if not target or not target.is_active:
                        continue
                    if target.target_type == "account_feed":
                        posts = await collector.fetch_profile_recent_posts(target.external_id if target.platform == "youtube" else target.external_id.lstrip("@"), count=3)
                        if not posts:
                            raise RuntimeError("No recent posts returned; check platform session/access")
                        for post in posts:
                            if await redis.get(ENABLED) != "1":
                                break
                            external = str(post.get("video_id") or post.get("shortcode") or post.get("id") or "")
                            if not external:
                                continue
                            child = await TargetRepository(session).create_or_activate(
                                target.platform, "post_url", external, url=post.get("url"),
                                title_or_name=target.title_or_name, is_active=False)
                            if not child.is_active:
                                child.poll_interval_seconds = 0  # Discovered post, not a configured source.
                            if not await session.get(MonitorSourcePost, (target.id, child.id)):
                                session.add(MonitorSourcePost(source_id=target.id, post_id=child.id))
                            await session.commit()
                            await ingest_post(session, collector, child, redis)
                        await TargetRepository(session).update_cursor(target.id)
                        await session.commit()
                    else:
                        await ingest_post(session, collector, target, redis)
            except Exception as exc:
                logger.exception("Monitoring source failed", source_id=source.id)
                errors.append(f"{source.platform}: {type(exc).__name__}")
            finally:
                if collector:
                    await collector.stop()
        await deliver_reports(redis)
        await redis.set("monitor:last_check", datetime.now(timezone.utc).isoformat())
        await redis.set(STATUS, "Tekshiruv yakunlandi" + ("; xatoliklar: " + ", ".join(errors) if errors else ""))
    except Exception as exc:
        await redis.set(STATUS, f"Tekshiruvda xatolik: {type(exc).__name__}; yuborilmagan hisobotlar qayta yuborishga uriniladi")
        raise
    finally:
        # Delete only this worker's lease.
        await redis.eval("if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0",
                         1, "monitor:lock", lock)
