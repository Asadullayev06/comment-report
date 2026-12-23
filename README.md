# Multi-Platform Negative Comment Monitoring & Reporting System

## Sharing the Telegram bot with Hermes

Set `TELEGRAM_SHARED_BOT=true`, use the same `TELEGRAM_BOT_TOKEN` as Hermes,
and set `ADMIN_TELEGRAM_IDS` to the Telegram users who should receive alerts.
Docker Compose defaults to shared mode. Hermes remains the only Telegram poller,
but polls **through comment-report's Bot API relay**. The relay consumes monitoring
commands, button clicks and source-entry replies before Hermes sees them.
After pressing **Talk to Hermes**, conversation updates pass through unchanged,
without competing `getUpdates` loops.
Set `TELEGRAM_SHARED_BOT=false` to run the standalone Aiogram controller instead.

After redeployment admins receive inline **Start**, **Stop**, **Add source**,
**Sources**, **Check now**, and **Status** buttons inside the existing Telegram
chat. `/monitor` or `/start` opens them again. Add source asks for the next message's
profile/post link; **Cancel input** cancels source entry.
Controls require an explicit `ADMIN_TELEGRAM_IDS` allowlist and private chat.
Press **Talk to Hermes** (or `/hermes`) to open conversation mode for any topic,
including summaries, questions, voice messages and attachments. Clicking this
button does not itself call an AI model. Your subsequent messages go to Hermes
until you press **Monitoring controls** or send `/monitor`. Conversation mode is
saved per admin/chat in Redis. The default is monitoring mode; normal messages
there show the controls without calling Hermes. Monitoring reports continue in
both modes. Automatic checks, source management and reporting never call Hermes.
Report buttons open the same general conversation mode; they do not generate
comment-specific questions or automatically analyze an author.
No monitoring webpage or `MONITOR_PUBLIC_URL` is required.

### One-time Hermes connection

Configure the Hermes gateway's **existing** `~/.hermes/config.yaml` by merging:

```yaml
platforms:
  telegram:
    extra:
      base_url: "http://COMMENT_REPORT_HOST:18891/telegram/bot"
      base_file_url: "http://COMMENT_REPORT_HOST:18891/telegram/file/bot"
      local_mode: false
```

Use a URL reachable **from the Hermes container**. For services on a shared Docker
network use the unique comment-report service hostname and internal port 18890;
when using the host's published port, use that host address and your configured
`OPS_API_PORT` (for example 18891). An existing HTTPS deployment address also works
as a backend URL; users never open a browser. Do not point it to operatives's port.
Hermes must use polling mode (no `TELEGRAM_WEBHOOK_URL`); webhooks to Hermes would
bypass the routing. Do not run a second Telegram poller or call Telegram `logOut`.

Alternatively run this repository's `scripts/connect_hermes_telegram.py` **inside
the Hermes container** with `--base-url http://COMMENT_REPORT_HOST:18891`.
It backs up the existing YAML, preserves bot/model/other settings, and sets only
these Telegram transport settings. Restart the Hermes gateway/container afterward.
This step requires access to the Hermes deployment; pushing this repository alone
does not change the live Hermes gateway. If Hermes still polls Telegram directly,
monitoring buttons will not work. No files in the operatives project are involved.

The relay supports a single Hermes poller and one bot-controller replica, with
durable Redis offsets and handled-update markers. It authenticates every request
against the configured bot token. Keep relay URLs containing that token out of
reverse-proxy access logs. File downloads and other Bot API requests are passed
through to Telegram; the public Telegram file-size limits still apply.

Monitoring starts stopped. Start saves the setting in Redis and queues an
immediate check, followed by checks at :00, :15, :30 and :45 UTC. Stop prevents
further collection and reporting after an in-flight request completes. Source
Pause/Resume is independent of the global switch. PostgreSQL stores each
recipient's successful deliveries so restarts and rescans do not normally resend
comments. A process crash between Telegram accepting a message and the delivery
acknowledgement being saved can still cause a retry.

Instagram, YouTube and X profile sources discover their latest three posts on
each check, up to 200 comments per post. Facebook currently supports direct post
links, not profile discovery. Telegram sources use the passive listener, with
reports delivered by the scheduled worker. Social platform sessions/access are
still required where applicable. Failed source checks appear under **Status**.
Each report includes platform, source, author handle/name and ID, comment text,
the existing AI evaluation and a direct link. The worker delivers up to 100
previously unreported comments per recipient per check; a backlog carries over.
The existing DeepSeek system prompt, thresholds and prefilter remain unchanged.

`OPS_API_PORT` changes only the published host port; the internal port is 18890.

A centralized monitoring and alerting system controlled via a Telegram Bot. The system tracks public comments across five social media platforms (**Telegram**, **Instagram**, **Facebook**, **X/Twitter**, and **YouTube**), filters them using DeepSeek AI to detect severe hostility and negativity against government policies/regulations, and immediately alerts administrators inside Telegram with rich metadata and deep links.

## System Highlights
- **Telegram MTProto Userbot**: Reads public and private groups/channel discussions without admin privileges.
- **DeepSeek V3 Integration**: 40-comment micro-batching + static prefix context caching.
- **On-Demand User Lookup**: Fast search across mutual groups for any Telegram user.
- **Coolify Deployment Ready**: Complete multi-container Docker Compose setup.
