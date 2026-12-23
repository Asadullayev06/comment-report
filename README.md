# Multi-Platform Negative Comment Monitoring & Reporting System

## Sharing the Telegram bot with Hermes

Set `TELEGRAM_SHARED_BOT=true`, use the same `TELEGRAM_BOT_TOKEN` as Hermes,
and set `ADMIN_TELEGRAM_IDS` to the Telegram users who should receive alerts.
Docker Compose defaults to shared mode. Hermes remains the only receiver of
incoming messages and callbacks; this service sends queued alerts and keeps
its HTTP bridge available without polling or changing the bot command menu.
Its standalone commands and alert action buttons are disabled in shared mode.
Set `TELEGRAM_SHARED_BOT=false` to run the standalone Aiogram controller instead.
Set `MONITOR_PUBLIC_URL` to this deployment's public HTTPS address (without a path).
After redeployment the bot sends each configured admin a **Manage monitoring**
button. Open it to add public profile/post links and click **Start monitoring**.
The controls also work at `/monitor` using `OPS_API_KEY` if a launch link expires.
Hermes receives no monitoring commands or callbacks: the button opens this
backend's authenticated browser controls.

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
still required where applicable. Failed source checks appear in the dashboard.
Each report includes platform, source, author handle/name and ID, comment text,
the existing AI evaluation and a direct link. The worker delivers up to 100
previously unreported comments per recipient per check; a backlog carries over.
The existing DeepSeek system prompt, thresholds and prefilter remain unchanged.

Coolify: route a public HTTPS domain to the `bot-controller` service's internal
port **18890**, and put that URL in `MONITOR_PUBLIC_URL`. `OPS_API_PORT` changes
only the published host port; it does not change the internal port.

A centralized monitoring and alerting system controlled via a Telegram Bot. The system tracks public comments across five social media platforms (**Telegram**, **Instagram**, **Facebook**, **X/Twitter**, and **YouTube**), filters them using DeepSeek AI to detect severe hostility and negativity against government policies/regulations, and immediately alerts administrators inside Telegram with rich metadata and deep links.

## System Highlights
- **Telegram MTProto Userbot**: Reads public and private groups/channel discussions without admin privileges.
- **DeepSeek V3 Integration**: 40-comment micro-batching + static prefix context caching.
- **On-Demand User Lookup**: Fast search across mutual groups for any Telegram user.
- **Coolify Deployment Ready**: Complete multi-container Docker Compose setup.
