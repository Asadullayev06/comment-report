# Multi-Platform Negative Comment Monitoring & Reporting System

## Sharing the Telegram bot with Hermes

Set `TELEGRAM_SHARED_BOT=true`, use the same `TELEGRAM_BOT_TOKEN` as Hermes,
and set `ADMIN_TELEGRAM_IDS` to the Telegram users who should receive alerts.
Docker Compose defaults to shared mode. Hermes remains the only receiver of
incoming messages and callbacks; this service sends queued alerts and keeps
its HTTP bridge available without polling or changing the bot command menu.
Its standalone commands and alert action buttons are disabled in shared mode.
Set `TELEGRAM_SHARED_BOT=false` to run the standalone Aiogram controller instead.
Shared mode does not itself add scheduled digests or forward button callbacks
from Hermes; those require separate implementation.

A centralized monitoring and alerting system controlled via a Telegram Bot. The system tracks public comments across five social media platforms (**Telegram**, **Instagram**, **Facebook**, **X/Twitter**, and **YouTube**), filters them using DeepSeek AI to detect severe hostility and negativity against government policies/regulations, and immediately alerts administrators inside Telegram with rich metadata and deep links.

## System Highlights
- **Telegram MTProto Userbot**: Reads public and private groups/channel discussions without admin privileges.
- **DeepSeek V3 Integration**: 40-comment micro-batching + static prefix context caching.
- **On-Demand User Lookup**: Fast search across mutual groups for any Telegram user.
- **Coolify Deployment Ready**: Complete multi-container Docker Compose setup.
