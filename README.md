# NOX V2

NOX V2 is a multi-server Discord community bot built with Python 3.11+, `discord.py`, and PostgreSQL (Supabase-compatible). Gemini is optional: the core community, economy, games, and moderation commands do not need an AI key.

## Included features

### Community and progression
- Per-server member profiles, XP, level calculation, message XP cooldown, and level-up NC rewards.
- `/profile` shows level, XP, NC, equipped title, Fire Streak, and achievement count.
- `/leaderboard` for XP or NC.
- Daily check-in and consecutive Fire Streak with capped daily bonus; level-based daily claim and level-up NC rewards.
- Fire Streak milestone achievements and NC rewards at 3, 7, 14, 30, 60, 100 days and every 100 days after 100. Badge achievements are automatic.
- Pair streak: both members must check in with each other on the same day; milestone rewards are paid to both participants.
- Community streak: at least five distinct members must check in on the same day; milestone rewards are paid to that day’s participants.
- Daily and weekly quests: eligible chat activity and daily check-ins, with one-time NC rewards.

### Noir Coins economy
- Per-server Noir Coins wallets and append-only transaction ledger.
- `/balance`, `/daily`, and `/transfer`. Member-to-member transfers have no fee; minimum 1 NC.
- Super Admin owner wallet is virtual/unlimited and owner shop access bypasses item prices and non-stackable purchase restrictions.
- Transactional Coinflip, Slots, and interactive Hit/Stand Blackjack.
- Game bet range, per-user cooldown, game-specific payout validation, and a daily net-loss ceiling that scales with NOX level (250 NC + 75 NC per level).

### Items, marketplace, and trades
- `/shop`, `/buy`, `/inventory`.
- Escrow-backed `/market_list`, `/market`, `/market_buy`, `/market_cancel`; active listings expire after seven days and escrowed items are returned.
- Marketplace fee is 5% of sale total, rounded down.
- Escrow-backed `/trade_offer`, `/trade_accept`, `/trade_reject`; offered items and NC are reserved until acceptance, rejection, cancellation, or expiry. Offers expire after ten minutes.

### Guardian and server setup
- `/nox_config` sets moderation log channel, welcome channel, and verified role; only the NOX Super Admin can change NOX configuration, verification panels, or season controls.
- `/verify_panel` posts a persistent self-service verification button.
- Welcome message on member join when configured.
- `/nox_mod_add`, `/nox_mod_remove`, and `/nox_mod_list` let only the Super Admin manage the per-server NOX moderator roster. NOX moderators can use Guardian tools and submit kick/ban requests, but only the configured Super Admin can approve/reject them. `/nox_warn`, `/nox_kick`, `/nox_ban`, `/nox_timeout`, `/nox_purge`, and `/nox_cases` are recorded and sent to the configured log channel. The Super Admin can also execute NOX moderation commands without needing Discord moderator roles; NOX's own bot permissions and role hierarchy still apply.
- Optional anti-abuse protection can be enabled with `/nox_config`: message-rate limiting, repeated-message detection, and mention-flood detection. Timeouts are short, logged, and respect the bot role hierarchy.
- Role hierarchy checks are applied to kick, ban, and timeout commands.

### NOX AI — Phase 2
- Optional Gemini integration with `/ask`, direct `@NOX` mentions, and direct messages. Ordinary channel chat is not sent to Gemini unless a member explicitly mentions NOX or is in an active DeepTalk session.
- Adaptive Personality: learns formality, verbosity, humor, and emoji preferences from AI interactions. Only numeric style signals are stored, never raw messages; `/persona show` and `/persona reset` are available.
- Personal Memory: `/memory add`, `/memory list`, `/memory forget`, `/memory clear`, and `/memory auto`. Sensitive data (credentials, identity/contact details, health, religion, political views, and details about other people) is filtered. Personal memories are only added to AI context in DMs and ephemeral `/ask` replies; public server-channel replies never receive private memories. Automatic extraction happens only when a private DM DeepTalk session ends and the user has not disabled it.
- Persistent `/deeptalk start`, `/deeptalk status`, and `/deeptalk end`: normal messages continue the conversation, active sessions recover after a bot restart, idle sessions close automatically, and the transcript is deleted when a session ends. Private summaries and memory candidates are retained only for DM sessions; server-channel sessions are treated as public and their transcript is deleted without private memory extraction.
- `/wake` lets NOX open a conversation and continue it as a DeepTalk session.
- Contextual Initiative is opt-in via `/initiative enabled:True`. NOX may DM only after the configured idle period, within configured local hours, no more often than the configured gap, and only when it has relevant memory/summary context. Reply `stop` to disable it.
- AI calls are rate-limited, concurrency-limited, timeout-protected, and usage metrics store character counts/latency only—not prompts or replies.

### Super Admin
- `NOX_OWNER_ID` in the host environment is mandatory and identifies the one Super Admin account. NOX refuses to start if it is missing or invalid. It is not hardcoded into source code. Only this account can approve/reject kick and ban requests, view the pending approval queue, manage NOX moderators, configure NOX, publish verification panels, and start/end seasons. It can use NOX moderation commands without Discord moderator role permissions, subject to NOX's bot permissions and role hierarchy.
- `/title_create` and `/title_equip` allow the Super Admin to create and equip personal custom titles.
- Owner-only wallet and item privileges are enforced in wallet/market/trade services.

## Slash commands

`/nox`, `/nox_config`, `/verify_panel`, `/profile`, `/leaderboard`, `/balance`, `/bank`, `/deposit`, `/withdraw`, `/daily`, `/work`, `/mine`, `/rob`, `/crime`, `/transfer`, `/coinflip`, `/slots`, `/blackjack`, `/shop`, `/buy`, `/inventory`, `/market`, `/market_list`, `/market_buy`, `/market_cancel`, `/trade_offer`, `/trade_accept`, `/trade_reject`, `/pair_checkin`, `/community_checkin`, `/quests`, `/season`, `/season_start`, `/season_end`, `/ask`, `/wake`, `/deep_talk`, `/deep_talk_reset`, `/memory add`, `/memory list`, `/memory forget`, `/memory clear`, `/memory auto`, `/persona show`, `/persona reset`, `/deeptalk start`, `/deeptalk status`, `/deeptalk end`, `/initiative`, `/remember`, `/memories`, `/forget`, `/nox_warn`, `/nox_kick`, `/nox_ban`, `/nox_approve`, `/nox_reject`, `/nox_pending`, `/nox_timeout`, `/nox_purge`, `/nox_cases`, `/nox_mod_add`, `/nox_mod_remove`, `/nox_mod_list`, `/title_create`, `/title_equip`.

## Setup

1. Use Python 3.11+ and PostgreSQL 14+. Supabase PostgreSQL is supported; use the **Session pooler** connection string (port 5432) and the database owner role (`postgres`); ensure the URL has `sslmode=require`. The bot uses TLS and disables prepared-statement caching for pooler compatibility.
2. Copy `.env.example` to `.env` and set `DISCORD_TOKEN`, `DATABASE_URL`, and `NOX_OWNER_ID` (your Discord user ID). `NOX_OWNER_ID` is mandatory. `GEMINI_API_KEY` is optional; the default model is `gemini-3.5-flash-lite` and can be changed with `GEMINI_MODEL`. Set `NOX_OWNER_ID` only in the hosting secret manager for production. Optionally set `NOX_TEST_GUILD_ID` to sync slash commands immediately to the test server; leave it blank for global command sync. Phase 2 behavior is tuned by the optional values in `.env.example`.
3. Install: `pip install -r requirements.txt` (or `pip install -e '.[dev]'` for tests).
4. In Discord Developer Portal, enable **Server Members Intent** and **Message Content Intent**. Set `ENABLE_MESSAGE_CONTENT=false` only if you intentionally disable server `@NOX` replies and DeepTalk message continuation; XP and rate monitoring still work from message events.
5. Invite the bot with `bot` and `applications.commands` scopes. Grant at least **View Channels**, **Send Messages**, **Read Message History**, **Manage Roles** (verification), **Moderate Members** (timeout), **Kick Members**, **Ban Members**, and **Manage Messages** (purge). Keep NOX's highest role above the roles it must moderate and the verified role it must assign.
6. Start: `python main.py`, or build/run the included Dockerfile.
7. Test local domain logic: `pytest -q`. After entering real credentials, run the Phase 2 database smoke test: `python scripts/check_phase2.py` (it uses a synthetic user ID and cleans up its test rows).
8. For Docker Compose, use the included `compose.yaml`: `docker compose up -d --build` starts NOX and a separate scheduled backup worker. The worker writes to the named persistent `nox_backups` volume every 24 hours and retains seven days by default. Configure `BACKUP_INTERVAL_SECONDS` and `RETENTION_DAYS` in `.env` if needed.

The bot applies `database/schema.sql` on startup. The schema uses additive/idempotent statements and does not drop tables or rows. Row Level Security is enabled on all bot tables with no public API policies; the bot must connect using the database owner/session-pooler role. NOX V2 is intended as a fresh start; do not point it at a legacy database without reviewing the schema and taking a backup.

## Known limitations before a public launch

- The code has unit-level coverage, but live Discord gateway, slash-command registration, PostgreSQL transaction behavior, Supabase connection pooling, and all UI interactions still need an end-to-end run with real credentials.
- Scheduled database backups are supported as a separate worker process and require a persistent volume; the free hosting provider must support persistent storage or an external backup destination.
- Voice-minute quests are intentionally excluded from the initial release because they require persistent voice-session tracking and additional privacy/retention controls.
- Auto-moderation currently covers rate spam, repeated messages, and mention floods. It does not scan links, attachments, or message meaning; keyword filters are not included to avoid false positives without a server-specific policy.
- NC rewards and limits are set centrally in `nox/rules.py`; season rewards are distributed to the top 10 when a season is manually or automatically ended. Badge artwork and large-server load/concurrency testing remain post-integration work.
- This working environment does not have `discord.py` or `asyncpg` installed and cannot reach the package index, so bot startup and live integration have not been verified here. Passing `compileall` and unit tests is not proof that Discord/database connectivity works.

## Security

Never commit `.env`, Discord tokens, database URLs, or API keys. Store secrets only in the host's secret manager. Never paste tokens into chat. Use a dedicated database role with only the permissions NOX needs. Back up the database before production deployment.


## Progression and reward tuning

All NC rewards are configured centrally in `nox/rules.py`:

- Daily claim: 100 NC base + 5 NC per level + 10 NC per consecutive streak day after day one (streak bonus capped at 7 days).
- Level-up: 50 NC + 10 NC for each newly reached level; multiple levels in one XP event are paid cumulatively.
- Daily game-loss ceiling: 250 NC + 75 NC per level. A rejected bet does not debit the wallet.
- Fire Streak: 3 days 50 NC; 7 days 100 NC; 14 days 200 NC; 30 days 500 NC; 60 days 1,000 NC; 100 days 2,000 NC; every further 100-day milestone adds another 1,000 NC.
- Season leaderboard: 1st 3,000 NC; 2nd 2,000 NC; 3rd 1,000 NC; ranks 4–10 250 NC each.
- Daily/weekly quest rewards are configured centrally in `nox/rules.py` and referenced by `nox/quests.py`.

- Pair streak: 7 days 100 NC per member, 30 days 500 NC per member, 100 days 1,500 NC per member, then +500 NC for every additional 100 days. Community streak: 7 days 75 NC per participant, 30 days 300 NC, 100 days 1,000 NC, then +500 NC every additional 100 days. These are paid once per achieved streak milestone.
- Daily quest: 40 NC for 20 eligible messages and 30 NC for daily check-in. Weekly quest: 250 NC for 150 eligible messages and 200 NC for five daily check-ins.
- The Super Admin receives virtual/unlimited NC and does not receive economy reward credits.
