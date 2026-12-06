"""discord.py application and lifecycle."""
import asyncio
import logging
import json
import re
from time import monotonic
from datetime import timedelta
from secrets import SystemRandom
import discord
from discord import app_commands
from discord.ext import commands, tasks
from .config import Settings
from .db import Database
from .ai import GeminiAssistant, AIError
from .ai_store import AIStore, profile_from_row
from .brain import Brain
from .talk import DeepTalk
from .initiative import InitiativeService
from . import adaptive, memory_logic
from .ui import ConfirmView
from .util import bar, chunks
from .wallet import WalletService
from .games import coinflip as play_coinflip, slots as play_slots, blackjack_result, hand_value, BLACKJACK_DECK
from .items import CATALOGUE, get_item
from .errors import UserError
from .levels import level_from_xp
from .achievements import level_achievements
from .rules import XP_MIN, XP_MAX, XP_COOLDOWN_SECONDS, level_up_reward, game_loss_limit
from .market import MarketService
from .trades import TradeService
from .streak_service import StreakService
from .quest_service import QuestService
from .season_service import SeasonService
from .modlib import RateWindow, ContentGuard
from .permissions import is_super_admin as check_super_admin, can_moderate

log = logging.getLogger("nox")

class NoxBot(commands.Bot):
    def __init__(self, settings: Settings):
        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = True
        intents.message_content = settings.enable_message_content
        super().__init__(command_prefix=commands.when_mentioned, intents=intents,
                         allowed_mentions=discord.AllowedMentions.none())
        self.settings = settings
        self.db = Database(settings.database_url, settings.timezone)
        self.ai = GeminiAssistant(settings.gemini_api_key, settings.gemini_model)
        self.ai_store = AIStore(self.db)
        self.brain = Brain(self)
        self.talk = DeepTalk(self)
        self.initiative = InitiativeService(self)
        self.wallet: WalletService | None = None
        self.market: MarketService | None = None
        self.trades: TradeService | None = None
        self.streaks: StreakService | None = None
        self.quests: QuestService | None = None
        self.seasons: SeasonService | None = None
        self.automod_guilds: set[int] = set()
        self.spam_window = RateWindow(5, 8)
        self.content_guard = ContentGuard()
        self.automod_last: dict[int, float] = {}

    async def setup_hook(self) -> None:
        for attempt in range(5):
            try:
                await self.db.connect()
                await self.db.apply_schema()
                break
            except Exception as exc:
                log.error("NOX database startup attempt %s/5 failed (%s)", attempt + 1, type(exc).__name__)
                await self.db.close()
                if attempt == 4:
                    raise
                await asyncio.sleep(min(2 ** attempt, 15))
        self.wallet = WalletService(self.db.pool, self.settings.owner_id)
        self.market = MarketService(self.db.pool, self.settings.owner_id)
        self.trades = TradeService(self.db.pool, self.settings.owner_id)
        self.streaks = StreakService(self.db.pool, self.settings.owner_id)
        self.quests = QuestService(self.db.pool, self.settings.owner_id)
        self.seasons = SeasonService(self.db.pool, self.settings.owner_id)
        await self.talk.load()
        enabled_rows = await self.db.pool.fetch("SELECT guild_id FROM guild_configs WHERE automod_enabled=TRUE AND enabled=TRUE")
        self.automod_guilds = {int(row["guild_id"]) for row in enabled_rows}
        self.add_view(VerifyView(self))
        if self.settings.sync_guild_id:
            guild = discord.Object(id=self.settings.sync_guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            log.info("Synced NOX commands to configured test guild")
        else:
            await self.tree.sync()
            log.info("Synced NOX global application commands")

    async def close(self) -> None:
        pending = []
        for loop in getattr(self, "_nox_background_tasks", ()):
            task = loop.get_task()
            if task is not None and not task.done():
                task.cancel()
                pending.append(task)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await self.ai.close()
        await self.db.close()
        await super().close()


class VerifyView(discord.ui.View):
    def __init__(self, bot: "NoxBot", guild_id: int | None = None):
        super().__init__(timeout=None)
        self.bot = bot
        self.guild_id = guild_id

    @discord.ui.button(label="Verify", style=discord.ButtonStyle.success, custom_id="nox:verify")
    async def verify(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild_id is None or interaction.guild is None or (self.guild_id is not None and interaction.guild_id != self.guild_id):
            await interaction.response.send_message("This verification button is not for this server.", ephemeral=True)
            return
        row = await self.bot.db.pool.fetchrow(
            "SELECT verified_role_id FROM guild_configs WHERE guild_id=$1 AND enabled=TRUE",
            interaction.guild_id)
        if row is None or row["verified_role_id"] is None:
            await interaction.response.send_message("Verification is not configured. Ask a server administrator.", ephemeral=True)
            return
        role = interaction.guild.get_role(int(row["verified_role_id"]))
        if role is None:
            await interaction.response.send_message("The configured verification role no longer exists.", ephemeral=True)
            return
        member = interaction.guild.get_member(interaction.user.id)
        if member is None:
            await interaction.response.send_message("Could not find your server member record. Try again.", ephemeral=True)
            return
        try:
            await member.add_roles(role, reason="NOX self-service verification")
        except discord.Forbidden:
            await interaction.response.send_message("NOX cannot assign the verification role. Check its role position and permissions.", ephemeral=True)
            return
        await interaction.response.send_message("Verification complete. Welcome in!", ephemeral=True)


class BlackjackView(discord.ui.View):
    """A private, player-owned Hit/Stand round with one atomic settlement."""

    def __init__(self, bot: NoxBot, guild_id: int, user_id: int, stake: int,
                 operation_key: str, player: list[tuple[str, str]],
                 dealer: list[tuple[str, str]], deck: list[tuple[str, str]]):
        super().__init__(timeout=90)
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.stake = stake
        self.operation_key = operation_key
        self.player = player
        self.dealer = dealer
        self.deck = deck
        self.finished = False
        self.lock = asyncio.Lock()
        self.message: discord.InteractionMessage | None = None

    def render(self, reveal_dealer: bool = False) -> str:
        player_cards = " ".join(f"{rank}{suit}" for rank, suit in self.player)
        if reveal_dealer:
            dealer_cards = " ".join(f"{rank}{suit}" for rank, suit in self.dealer)
            dealer_line = f"Dealer: {dealer_cards} ({hand_value(self.dealer)})"
        else:
            dealer_line = f"Dealer: {self.dealer[0][0]}{self.dealer[0][1]}  ·  🂠"
        return (f"🃏 **Blackjack · {self.stake:,} NC**\n"
                f"You: {player_cards} ({hand_value(self.player)})\n{dealer_line}")

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("This is not your blackjack round.", ephemeral=True)
            return False
        return True

    async def _finish(self, interaction: discord.Interaction, dealer_draw: bool) -> None:
        if self.finished:
            await interaction.response.send_message("This round has already finished.", ephemeral=True)
            return
        if dealer_draw:
            while hand_value(self.dealer) < 17 and self.deck:
                self.dealer.append(self.deck.pop())
        result = blackjack_result(tuple(self.player), tuple(self.dealer))
        delta = (self.stake if result == "player_win" else
                 self.stake * 3 // 2 if result == "blackjack" else
                 0 if result == "push" else -self.stake)
        try:
            balance = await self.bot.wallet.settle_game(
                self.guild_id, self.user_id, self.stake, delta,
                self.operation_key, "blackjack",
            )
        except UserError as exc:
            self.finished = True
            for child in self.children:
                child.disabled = True
            await interaction.response.edit_message(content=str(exc), view=self)
            return
        self.finished = True
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content=(self.render(reveal_dealer=True) +
                     f"\n**{result.replace('_', ' ').title()}** · {delta:+,} NC"
                     f"\nBalance: **{'∞' if self.bot.wallet.is_owner(self.user_id) else f'{balance:,}'} NC**"),
            view=self,
        )

    @discord.ui.button(label="Hit", style=discord.ButtonStyle.primary)
    async def hit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        async with self.lock:
            if self.finished:
                await interaction.response.send_message("This round has already finished.", ephemeral=True)
                return
            if not self.deck:
                await self._finish(interaction, dealer_draw=True)
                return
            self.player.append(self.deck.pop())
            value = hand_value(self.player)
            if value >= 21:
                await self._finish(interaction, dealer_draw=value == 21)
            else:
                await interaction.response.edit_message(content=self.render(), view=self)

    @discord.ui.button(label="Stand", style=discord.ButtonStyle.success)
    async def stand(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        async with self.lock:
            await self._finish(interaction, dealer_draw=True)

    async def on_timeout(self) -> None:
        if self.finished:
            return
        self.finished = True
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(content="Blackjack round expired. No NC were charged.", view=self)
            except discord.HTTPException:
                log.debug("Could not update expired blackjack message", exc_info=True)

bot_ref: NoxBot | None = None

def build_bot(settings: Settings) -> NoxBot:
    bot = NoxBot(settings)

    @tasks.loop(minutes=1)
    async def maintenance() -> None:
        bot.spam_window.cleanup()
        bot.content_guard.cleanup()
        now = monotonic()
        bot.automod_last = {key: stamp for key, stamp in bot.automod_last.items() if now - stamp < 3600}
        bot.brain.cleanup_cooldowns()
        for guild in list(bot.guilds):
            try:
                await bot.trades.expire_pending(guild.id)
                await bot.market.return_expired(guild.id)
                await bot.db.pool.execute(
                    "UPDATE moderation_requests SET status='expired',resolved_at=NOW() "
                    "WHERE guild_id=$1 AND status='pending' AND expires_at<=NOW()", guild.id)
                ended_season = await bot.seasons.end_active(guild.id, expired_only=True)
                if ended_season is not None:
                    await write_audit(guild.id, bot.settings.owner_id, "season.auto_ended", ended_season)
            except Exception:
                log.exception("NOX maintenance failed for guild %s", guild.id)

    @maintenance.before_loop
    async def before_maintenance() -> None:
        await bot.wait_until_ready()

    @tasks.loop(minutes=5)
    async def deeptalk_sweeper() -> None:
        try:
            idle = timedelta(minutes=bot.settings.deeptalk_idle_minutes)
            for row in await bot.ai_store.idle_sessions(idle, 5):
                user_id, session_id = int(row["user_id"]), int(row["id"])
                try:
                    summary, saved = await bot.talk.end(user_id, session_id, idle_only=idle)
                    if bot.talk.active_for(user_id) is not None:
                        continue  # the member spoke while the sweeper was waiting for their session lock
                    channel = bot.get_channel(int(row["channel_id"]))
                    if channel is None:
                        try:
                            channel = await bot.fetch_channel(int(row["channel_id"]))
                        except discord.HTTPException:
                            channel = None
                    if channel is not None:
                        note = f"<@{user_id}> sesi DeepTalk ditutup karena tidak aktif."
                        if summary:
                            note += f"\n**Ringkasan:** {summary[:700]}"
                        if saved:
                            note += f"\nNOX menyimpan {saved} memori baru sesuai pengaturanmu."
                        await channel.send(note, allowed_mentions=discord.AllowedMentions.none())
                except Exception:
                    log.exception("DeepTalk idle close failed for session %s", session_id)
        except Exception:
            log.exception("DeepTalk sweeper failed")

    @deeptalk_sweeper.before_loop
    async def before_deeptalk_sweeper() -> None:
        await bot.wait_until_ready()

    @tasks.loop(minutes=30)
    async def initiative_tick() -> None:
        try:
            await bot.initiative.tick()
        except Exception:
            log.exception("Contextual initiative tick failed")

    @initiative_tick.before_loop
    async def before_initiative_tick() -> None:
        await bot.wait_until_ready()

    @bot.listen("on_ready")
    async def start_maintenance() -> None:
        if not maintenance.is_running():
            maintenance.start()
        if not deeptalk_sweeper.is_running():
            deeptalk_sweeper.start()
        if not initiative_tick.is_running():
            initiative_tick.start()

    bot._nox_background_tasks = (maintenance, deeptalk_sweeper, initiative_tick)

    def format_balance(user_id: int, amount: int) -> str:
        return "∞" if bot.wallet is not None and bot.wallet.is_owner(user_id) else f"{amount:,}"

    def is_super_admin(user_id: int) -> bool:
        return check_super_admin(user_id, bot.settings.owner_id)

    async def is_nox_moderator(guild_id: int, user_id: int) -> bool:
        return bool(await bot.db.pool.fetchval(
            "SELECT EXISTS(SELECT 1 FROM nox_moderators WHERE guild_id=$1 AND user_id=$2)",
            guild_id, user_id,
        ))

    async def has_mod_access(interaction: discord.Interaction, discord_permission: str) -> bool:
        if interaction.guild_id is None:
            return is_super_admin(interaction.user.id)
        moderator = await is_nox_moderator(interaction.guild_id, interaction.user.id)
        discord_allowed = bool(getattr(interaction.user.guild_permissions, discord_permission, False))
        return can_moderate(interaction.user.id, bot.settings.owner_id, moderator, discord_allowed)

    async def write_audit(guild_id: int | None, actor_id: int | None,
                          event_type: str, payload: dict) -> None:
        """Persist a structured audit trail without storing secrets or message content."""
        try:
            await bot.db.pool.execute(
                "INSERT INTO audit_events(guild_id,actor_id,event_type,payload) VALUES($1,$2,$3,$4::jsonb)",
                guild_id, actor_id, event_type, json.dumps(payload, ensure_ascii=False, default=str),
            )
        except Exception:
            # Audit persistence must not turn an already-completed Discord action into a false failure.
            log.exception("Could not persist NOX audit event %s", event_type)

    async def write_mod_log(guild: discord.Guild, target_id: int, moderator_id: int,
                            action: str, reason: str, duration_minutes: int | None = None) -> None:
        if duration_minutes:
            await bot.db.pool.execute(
                "INSERT INTO moderation_cases(guild_id,target_id,moderator_id,action,reason,expires_at) "
                "VALUES($1,$2,$3,$4,$5,NOW()+($6::int * INTERVAL '1 minute'))",
                guild.id, target_id, moderator_id, action, reason[:1000], duration_minutes)
        else:
            await bot.db.pool.execute(
                "INSERT INTO moderation_cases(guild_id,target_id,moderator_id,action,reason) VALUES($1,$2,$3,$4,$5)",
                guild.id, target_id, moderator_id, action, reason[:1000])
        await write_audit(guild.id, moderator_id, f"moderation.{action}", {
            "target_id": target_id, "reason": reason[:500],
            "duration_minutes": duration_minutes,
        })
        cfg = await bot.db.pool.fetchrow("SELECT log_channel_id FROM guild_configs WHERE guild_id=$1", guild.id)
        if cfg and cfg["log_channel_id"]:
            channel = guild.get_channel(int(cfg["log_channel_id"]))
            if isinstance(channel, discord.TextChannel):
                embed = discord.Embed(title=f"NOX Moderation · {action.title()}", color=discord.Color.dark_grey())
                embed.add_field(name="Target", value=f"<@{target_id}> (`{target_id}`)", inline=False)
                embed.add_field(name="Moderator", value=f"<@{moderator_id}> (`{moderator_id}`)", inline=False)
                embed.add_field(name="Reason", value=reason[:1024], inline=False)
                if duration_minutes:
                    embed.add_field(name="Duration", value=f"{duration_minutes} minutes")
                try:
                    await channel.send(embed=embed)
                except discord.HTTPException:
                    log.exception("Could not send moderation log to channel %s", channel.id)

    async def create_moderation_request(guild: discord.Guild, target: discord.Member,
                                        requester: discord.Member, action: str, reason: str,
                                        request_channel: discord.abc.Messageable | None = None) -> int:
        row = await bot.db.pool.fetchrow(
            """INSERT INTO moderation_requests(guild_id,target_id,requested_by,action,reason)
               VALUES($1,$2,$3,$4,$5) RETURNING id,expires_at""",
            guild.id, target.id, requester.id, action, reason[:1000])
        request_id = int(row["id"])
        await write_audit(guild.id, requester.id, "moderation.requested", {
            "request_id": request_id, "target_id": target.id, "action": action,
            "reason": reason[:500],
        })
        cfg = await bot.db.pool.fetchrow("SELECT log_channel_id FROM guild_configs WHERE guild_id=$1", guild.id)
        channel = guild.get_channel(int(cfg["log_channel_id"])) if cfg and cfg["log_channel_id"] else None
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            channel = request_channel
        if channel is not None:
            embed = discord.Embed(title=f"NOX Approval Required · {action.title()}", color=discord.Color.orange())
            embed.add_field(name="Request", value=f"`#{request_id}`", inline=True)
            embed.add_field(name="Target", value=f"<@{target.id}> (`{target.id}`)", inline=True)
            embed.add_field(name="Requested by", value=requester.mention, inline=True)
            embed.add_field(name="Reason", value=reason[:1024], inline=False)
            embed.set_footer(text="Only the NOX Super Admin can approve or reject this request. Expires in 30 minutes.")
            try:
                await channel.send(embed=embed)
            except discord.HTTPException:
                log.exception("Could not publish moderation request %s", request_id)
        return request_id

    @bot.listen("on_message")
    async def award_message_xp(message: discord.Message) -> None:
        if message.guild is None or message.author.bot:
            return
        if message.guild.id in bot.automod_guilds and isinstance(message.author, discord.Member):
            key = (message.guild.id << 64) | message.author.id
            allowed = bot.spam_window.allow(key)
            violation = bot.content_guard.inspect(key, message.content, len(message.mentions) + len(message.role_mentions) + (5 if message.mention_everyone else 0))
            if not allowed and violation is None:
                violation = "message_rate"
            if violation is not None:
                last_punished = bot.automod_last.get(key, 0.0)
                if monotonic() - last_punished >= 60:
                    bot.automod_last[key] = monotonic()
                    bot_member = message.guild.me
                    if (bot_member is not None and message.author != message.guild.owner
                            and not is_super_admin(message.author.id)
                            and message.author.top_role < bot_member.top_role):
                        minutes = 5 if violation == "mention_flood" else 2 if violation == "repeated_message" else 1
                        reason = {
                            "mention_flood": "NOX anti-spam: mention flood",
                            "repeated_message": "NOX anti-spam: repeated messages",
                            "message_rate": "NOX anti-spam: 5 messages in 8 seconds",
                        }[violation]
                        try:
                            await message.delete()
                            await message.author.timeout(timedelta(minutes=minutes), reason=reason)
                            await write_mod_log(message.guild, message.author.id, bot.user.id,
                                                "automod_timeout", reason, minutes)
                        except discord.Forbidden:
                            log.warning("NOX lacks permission to enforce anti-spam in guild %s", message.guild.id)
                        except discord.HTTPException:
                            log.exception("Anti-spam enforcement failed")
                return
        rng = SystemRandom()
        gained = rng.randint(XP_MIN, XP_MAX)
        eligible = False
        level_up_notice: str | None = None
        async with bot.db.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO members (guild_id,user_id,username) VALUES ($1,$2,$3) "
                    "ON CONFLICT (guild_id,user_id) DO UPDATE SET username=EXCLUDED.username",
                    message.guild.id, message.author.id, message.author.display_name,
                )
                row = await conn.fetchrow(
                    "UPDATE members SET xp=xp+$3,last_xp_at=NOW() "
                    "WHERE guild_id=$1 AND user_id=$2 "
                    "AND (last_xp_at IS NULL OR last_xp_at <= "
                    "NOW() - ($4::double precision * INTERVAL '1 second')) "
                    "RETURNING xp,level,coins",
                    message.guild.id, message.author.id, gained, XP_COOLDOWN_SECONDS,
                )
                if row is not None:
                    eligible = True
                    new_level = level_from_xp(int(row["xp"]))
                    old_level = int(row["level"])
                    if new_level > old_level:
                        reward = level_up_reward(old_level, new_level)
                        credited = 0 if bot.wallet.is_owner(message.author.id) else reward
                        await conn.execute(
                            "UPDATE members SET level=$3,coins=coins+$4 "
                            "WHERE guild_id=$1 AND user_id=$2",
                            message.guild.id, message.author.id, new_level, credited,
                        )
                        reward_text = "∞" if bot.wallet.is_owner(message.author.id) else f"+{reward:,}"
                        level_up_notice = f"🎉 {message.author.display_name} reached NOX Level {new_level}! Reward: {reward_text} NC."
                        if credited:
                            await conn.execute(
                                "INSERT INTO coin_ledger "
                                "(guild_id,actor_id,subject_id,amount,entry_type,reference) "
                                "VALUES ($1,$2,NULL,$3,'level_reward',$4)",
                                message.guild.id, message.author.id, credited,
                                f"level:{new_level}:message:{message.id}",
                            )
                        for achievement_key in level_achievements(new_level):
                            await conn.execute(
                                "INSERT INTO member_achievements(guild_id,user_id,achievement_key) VALUES($1,$2,$3) ON CONFLICT DO NOTHING",
                                message.guild.id, message.author.id, achievement_key,
                            )
                    active_season = await conn.fetchrow(
                        "SELECT id FROM seasons WHERE guild_id=$1 AND status='active' AND starts_at<=NOW() AND ends_at>NOW()",
                        message.guild.id)
                    if active_season is not None:
                        await conn.execute(
                            "INSERT INTO season_xp(guild_id,season_id,user_id,xp) VALUES($1,$2,$3,$4) "
                            "ON CONFLICT(guild_id,season_id,user_id) DO UPDATE SET xp=season_xp.xp+EXCLUDED.xp",
                            message.guild.id, active_season["id"], message.author.id, gained)
        # Do not acquire a second pool connection while holding the XP transaction.
        if eligible:
            await bot.quests.record_message(message.guild.id, message.author.id)
        if level_up_notice is not None:
            try:
                await message.channel.send(level_up_notice, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.exception("Could not send level-up notice for user %s", message.author.id)

    @bot.listen("on_message")
    async def answer_direct_mention(message: discord.Message) -> None:
        """Handle active DeepTalk, explicit @NOX mentions and direct messages."""
        if message.author.bot or message.webhook_id is not None or bot.user is None or not message.content:
            return
        is_dm = message.guild is None
        prompt = message.content.strip()

        # A DM stop command always disables future proactive messages.
        if is_dm and prompt.lower() in {"stop", "berhenti", "stop dm"}:
            await bot.initiative.stop(message.author)
            await message.reply("Oke. NOX nggak akan nyapa duluan lagi.", mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
            return

        active = bot.talk.active_for(message.author.id)
        if active:
            if active["channel_id"] == message.channel.id:
                await bot.talk.handle_message(message, active)
            return

        if not is_dm and bot.user not in message.mentions:
            return
        prompt = re.sub(rf"<@!?{bot.user.id}>", "", prompt).strip()
        if not prompt:
            prompt = "Say hello briefly and ask what I need help with."
        if len(prompt) > bot.settings.ai_max_input_chars:
            await message.reply(f"Pesannya kepanjangan (maks {bot.settings.ai_max_input_chars} karakter).", mention_author=False)
            return
        if not bot.ai.enabled:
            if is_dm:
                await message.reply("NOX AI belum dikonfigurasi. Fitur komunitas di server tetap aktif.", mention_author=False)
            return
        cooldown = bot.brain.check_cooldown("chat", message.author.id, bot.settings.ai_cooldown_seconds)
        if cooldown:
            try:
                await message.add_reaction("⏳")
            except discord.HTTPException:
                pass
            return
        try:
            async with message.channel.typing():
                answer = await bot.brain.reply(message.author, prompt, include_private=is_dm)
        except AIError as exc:
            await message.reply(str(exc), mention_author=False)
            return
        for index, part in enumerate(chunks(answer)):
            if index == 0:
                await message.reply(part, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
            else:
                await message.channel.send(part, allowed_mentions=discord.AllowedMentions.none())

    @bot.listen("on_member_join")
    async def welcome_member(member: discord.Member) -> None:
        row = await bot.db.pool.fetchrow(
            "SELECT welcome_channel_id FROM guild_configs WHERE guild_id=$1 AND enabled=TRUE",
            member.guild.id)
        if row and row["welcome_channel_id"]:
            channel = member.guild.get_channel(int(row["welcome_channel_id"]))
            if isinstance(channel, discord.TextChannel):
                try:
                    await channel.send(f"Welcome {member.mention} to **{member.guild.name}**. Read the rules and make yourself at home.")
                except discord.HTTPException:
                    log.exception("Could not send welcome message in guild %s", member.guild.id)

    @bot.tree.command(name="nox", description="Show NOX system status")
    async def nox_status(interaction: discord.Interaction) -> None:
        try:
            await bot.db.pool.fetchval("SELECT 1")
            database_state = "connected"
        except Exception:
            log.exception("Database health check failed")
            database_state = "unavailable"
        await interaction.response.send_message(
            f"**NOX V2**\nDiscord: connected\nDatabase: {database_state}\n"
            f"AI: {'enabled' if bot.ai.enabled else 'disabled'}\n"
            f"Version: 2.0.0", ephemeral=True
        )

    @bot.tree.command(name="balance", description="Check your Noir Coins balance")
    async def balance(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        assert bot.wallet is not None
        wallet = await bot.wallet.balance(interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(
            f"**{interaction.user.display_name}** · {format_balance(interaction.user.id, wallet.coins)} NC", ephemeral=True
        )

    @bot.tree.command(name="daily", description="Claim your daily Noir Coins and build your Fire Streak")
    async def daily(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        assert bot.wallet is not None
        try:
            receipt = await bot.wallet.claim_daily(interaction.guild_id, interaction.user.id)
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        if receipt is None:
            recovered_quests = await bot.quests.record_daily_checkin(interaction.guild_id, interaction.user.id)
            recovery_line = f"\nRecovered quest reward: **{', '.join(recovered_quests)}**." if recovered_quests else ""
            await interaction.response.send_message(
                "You have already claimed today's reward. Come back tomorrow to keep your streak alive!" + recovery_line,
                ephemeral=True,
            )
            return
        quest_completed = await bot.quests.record_daily_checkin(interaction.guild_id, interaction.user.id)
        quest_line = f"\nQuest completed: **{', '.join(quest_completed)}**" if quest_completed else ""
        milestone_line = f"\nFire Streak milestone bonus: **+{receipt.milestone_reward:,} NC**" if receipt.milestone_reward else ""
        daily_line = "Super Admin wallet is unlimited" if bot.wallet.is_owner(interaction.user.id) else f"+{receipt.reward:,} NC"
        await interaction.response.send_message(
            f"🔥 Daily claimed: **{daily_line}**\n"
            f"Fire Streak: **{receipt.streak} day(s)**\n"
            f"Balance: **{'∞' if bot.wallet.is_owner(interaction.user.id) else f'{receipt.balance:,}'} NC**{milestone_line}{quest_line}",
            ephemeral=True,
        )

    @bot.tree.command(name="bank", description="View your Wallet and protected Bank savings")
    async def bank(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        receipt = await bot.wallet.bank_balance(interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(
            f"**NOX Bank**\nWallet: **{format_balance(interaction.user.id, receipt.wallet)} NC**\n"
            f"Protected savings: **{receipt.bank:,} NC**\nBank savings are separate from bets and cannot be stolen. No interest is applied.",
            ephemeral=True)

    @bot.tree.command(name="deposit", description="Move Noir Coins from Wallet into protected Bank savings")
    @app_commands.describe(amount="Amount to deposit (minimum 1 NC; Wallet balance applies)")
    async def deposit(interaction: discord.Interaction, amount: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            receipt = await bot.wallet.deposit(interaction.guild_id, interaction.user.id, amount, str(interaction.id))
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Deposited **{amount:,} NC**. Wallet: **{format_balance(interaction.user.id, receipt.wallet)}** · Bank: **{receipt.bank:,} NC**.", ephemeral=True)

    @bot.tree.command(name="withdraw", description="Move Noir Coins from Bank savings back to Wallet")
    @app_commands.describe(amount="Amount to withdraw (minimum 1 NC)")
    async def withdraw(interaction: discord.Interaction, amount: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            receipt = await bot.wallet.withdraw(interaction.guild_id, interaction.user.id, amount, str(interaction.id))
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Withdrew **{amount:,} NC**. Wallet: **{format_balance(interaction.user.id, receipt.wallet)}** · Bank: **{receipt.bank:,} NC**.", ephemeral=True)

    @bot.tree.command(name="work", description="Work for a random Noir Coins reward")
    async def work(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            receipt = await bot.wallet.work(interaction.guild_id, interaction.user.id, str(interaction.id))
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(
            f"🛠️ Work complete. You earned **+{receipt.delta:,} NC**. Wallet: **{format_balance(interaction.user.id, receipt.balance + (0 if bot.wallet.is_owner(interaction.user.id) else 0))} NC**.",
            ephemeral=True)

    @bot.tree.command(name="mine", description="Mine for a random mineral")
    async def mine(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            receipt = await bot.wallet.mine(interaction.guild_id, interaction.user.id, str(interaction.id))
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        mineral = get_item(receipt.item_key or "coal")
        await interaction.response.send_message(
            f"⛏️ You mined **{mineral.name}** ({mineral.rarity}). It was added to your inventory.", ephemeral=True)

    @bot.tree.command(name="rob", description="Attempt to rob another member's Wallet")
    async def rob(interaction: discord.Interaction, member: discord.Member) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if member.bot or member.id == interaction.user.id:
            await interaction.response.send_message("Choose another human member. Bots and yourself cannot be robbed.", ephemeral=True)
            return
        try:
            receipt = await bot.wallet.rob(interaction.guild_id, interaction.user.id, member.id, str(interaction.id))
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        if receipt.delta > 0:
            result = f"You stole **{receipt.delta:,} NC** from {member.mention}."
        elif receipt.delta < 0:
            result = f"You were caught and fined **{-receipt.delta:,} NC**."
        else:
            result = "Your attempt failed, but no fine could be collected from your Wallet."
        await interaction.response.send_message(result, ephemeral=True)

    @bot.tree.command(name="crime", description="Attempt a risky crime for a possible NC reward")
    async def crime(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            receipt = await bot.wallet.crime(interaction.guild_id, interaction.user.id, str(interaction.id))
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        if receipt.delta > 0:
            result = f"🚨 The crime succeeded. You earned **+{receipt.delta:,} NC**."
        elif receipt.delta < 0:
            result = f"🚔 You were caught. Fine: **{-receipt.delta:,} NC**."
        else:
            result = "You were caught, but no fine could be collected from your Wallet."
        await interaction.response.send_message(result, ephemeral=True)

    @bot.tree.command(name="transfer", description="Send Noir Coins to another member")
    @app_commands.describe(member="Member receiving the NC", amount="Amount of NC to send (minimum 1)")
    async def transfer(interaction: discord.Interaction, member: discord.Member, amount: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        assert bot.wallet is not None
        if member.bot:
            await interaction.response.send_message("You cannot transfer NC to a bot account.", ephemeral=True)
            return
        try:
            receipt = await bot.wallet.transfer(
                interaction.guild_id, interaction.user.id, member.id, amount,
                operation_key=str(interaction.id),
            )
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Transferred **{receipt.amount:,} NC** to {member.mention}. "
            f"Your balance: **{format_balance(interaction.user.id, receipt.sender_balance)} NC**. No transfer fee.",
            ephemeral=True,
        )

    @bot.tree.command(name="coinflip", description="Bet Noir Coins on heads or tails")
    @app_commands.describe(amount="Stake in NC", choice="heads or tails")
    @app_commands.choices(choice=[app_commands.Choice(name="Heads", value="heads"), app_commands.Choice(name="Tails", value="tails")])
    async def coinflip_command(interaction: discord.Interaction, amount: int, choice: app_commands.Choice[str]) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            won, delta = play_coinflip(amount, choice.value)
            balance = await bot.wallet.settle_game(interaction.guild_id, interaction.user.id, amount, delta, str(interaction.id), "coinflip")
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(f"🪙 **{'You won' if won else 'You lost'}** · {delta:+,} NC\nBalance: **{format_balance(interaction.user.id, balance)} NC**", ephemeral=True)

    @bot.tree.command(name="slots", description="Try the NOX slot machine")
    @app_commands.describe(amount="Stake in NC")
    async def slots_command(interaction: discord.Interaction, amount: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            reels, delta = play_slots(amount)
            balance = await bot.wallet.settle_game(interaction.guild_id, interaction.user.id, amount, delta, str(interaction.id), "slots")
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        outcome = "won" if delta > 0 else "push" if delta == 0 else "lost"
        await interaction.response.send_message(f"🎰 **{' | '.join(reels)}**\nYou {outcome}: **{delta:+,} NC**\nBalance: **{format_balance(interaction.user.id, balance)} NC**", ephemeral=True)

    @bot.tree.command(name="blackjack", description="Play blackjack with Hit and Stand")
    @app_commands.describe(amount="Stake in NC")
    async def blackjack_command(interaction: discord.Interaction, amount: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        from .games import validate_bet
        try:
            validate_bet(amount)
            rng = SystemRandom()
            deck = list(BLACKJACK_DECK)
            rng.shuffle(deck)
            player = [deck.pop(), deck.pop()]
            dealer = [deck.pop(), deck.pop()]
            if hand_value(player) == 21:
                result = blackjack_result(tuple(player), tuple(dealer))
                delta = amount * 3 // 2 if result == "blackjack" else 0
                balance = await bot.wallet.settle_game(
                    interaction.guild_id, interaction.user.id, amount, delta,
                    str(interaction.id), "blackjack",
                )
                show = lambda hand: " ".join(f"{rank}{suit}" for rank, suit in hand)
                await interaction.response.send_message(
                    f"🃏 **Blackjack**\nYou: {show(player)} (21)\n"
                    f"Dealer: {show(dealer)} ({hand_value(dealer)})\n"
                    f"**{result.replace('_', ' ').title()}** · {delta:+,} NC\n"
                    f"Balance: **{format_balance(interaction.user.id, balance)} NC**", ephemeral=True,
                )
                return
            view = BlackjackView(
                bot, interaction.guild_id, interaction.user.id, amount,
                str(interaction.id), player, dealer, deck,
            )
            await interaction.response.send_message(view.render(), view=view, ephemeral=True)
            view.message = await interaction.original_response()
        except UserError as exc:
            if interaction.response.is_done():
                await interaction.followup.send(str(exc), ephemeral=True)
            else:
                await interaction.response.send_message(str(exc), ephemeral=True)

    @bot.tree.command(name="shop", description="Browse the NOX item shop")
    async def shop(interaction: discord.Interaction) -> None:
        lines = [f"**{item.name}** · {item.rarity.title()} · {item.base_price:,} NC · `/{'buy'} {key}`" for key, item in CATALOGUE.items()]
        await interaction.response.send_message("🛍️ **NOX Shop**\n" + "\n".join(lines), ephemeral=True)

    @bot.tree.command(name="buy", description="Buy an item from the NOX shop")
    @app_commands.describe(item="Item key shown in /shop")
    async def buy(interaction: discord.Interaction, item: str) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            product = get_item(item)
            balance, quantity = await bot.wallet.buy_item(
                interaction.guild_id, interaction.user.id, product.key, product.base_price,
                product.stackable, str(interaction.id),
            )
        except (UserError, ValueError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(f"Purchased **{product.name}**. Owned: {quantity} · Balance: **{format_balance(interaction.user.id, balance)} NC**", ephemeral=True)

    @bot.tree.command(name="inventory", description="View your NOX inventory")
    async def inventory(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        rows = await bot.wallet.inventory(interaction.guild_id, interaction.user.id)
        if not rows:
            await interaction.response.send_message("Your inventory is empty. Browse `/shop`.", ephemeral=True)
            return
        lines = [f"• **{get_item(key).name}** × {qty}" for key, qty in rows]
        await interaction.response.send_message("🎒 **Your Inventory**\n" + "\n".join(lines), ephemeral=True)

    @bot.tree.command(name="market", description="Browse active NOX marketplace listings")
    async def market(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        rows = await bot.market.active_listings(interaction.guild_id, limit=10)
        if not rows:
            await interaction.response.send_message("The marketplace is empty right now.", ephemeral=True)
            return
        lines = [f"`#{r['id']}` · **{get_item(r['item_key']).name}** × {r['quantity']} · "
                 f"{int(r['unit_price']):,} NC each · seller <@{r['seller_id']}>" for r in rows]
        await interaction.response.send_message("🏪 **NOX Marketplace**\n" + "\n".join(lines), ephemeral=True)

    @bot.tree.command(name="market_list", description="List an item from your inventory for sale")
    @app_commands.describe(item="Item key", quantity="How many to list", price="Price per item in NC")
    async def market_list(interaction: discord.Interaction, item: str, quantity: int, price: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            listing = await bot.market.create_listing(interaction.guild_id, interaction.user.id,
                                                      item.lower(), quantity, price)
        except (UserError, ValueError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Listed **{get_item(listing.item_key).name}** × {listing.quantity} as `#{listing.listing_id}`. "
            f"Total asking price: **{listing.total_price:,} NC**. Items are held in marketplace escrow.", ephemeral=True)

    @bot.tree.command(name="market_buy", description="Buy an active marketplace listing")
    @app_commands.describe(listing_id="Listing number shown by /market")
    async def market_buy(interaction: discord.Interaction, listing_id: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            receipt = await bot.market.buy_listing(interaction.guild_id, interaction.user.id, listing_id)
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Purchased **{get_item(str(receipt['item_key'])).name}** × {receipt['quantity']}. "
            f"Paid {int(receipt['total']):,} NC (includes {int(receipt['fee']):,} NC marketplace fee). "
            f"Your balance: **{format_balance(interaction.user.id, int(receipt['buyer_balance']))} NC**.", ephemeral=True)

    @bot.tree.command(name="market_cancel", description="Cancel your active marketplace listing")
    @app_commands.describe(listing_id="Your listing number")
    async def market_cancel(interaction: discord.Interaction, listing_id: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        cancelled = await bot.market.cancel_listing(interaction.guild_id, interaction.user.id, listing_id)
        await interaction.response.send_message(
            "Listing cancelled and item returned to your inventory." if cancelled else
            "Listing not found or no longer active.", ephemeral=True)

    @bot.tree.command(name="pair_checkin", description="Build a two-person streak with another member")
    async def pair_checkin(interaction: discord.Interaction, member: discord.Member) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            result = await bot.streaks.pair_checkin(interaction.guild_id, interaction.user.id, member.id)
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        if result["both_checked_in"]:
            message = f"🔥 Pair streak with {member.mention}: **{result['current']} days** (best: {result['best']})." + (f"\nMilestone reward: **+{result['reward']:,} NC each**." if result["reward"] else "")
        else:
            message = f"Your check-in is saved. {member.mention} must also use `/pair_checkin` with you today to continue the pair streak. Current: {result['current']} days."
        await interaction.response.send_message(message, ephemeral=True)

    @bot.tree.command(name="community_checkin", description="Contribute to the server's daily community streak")
    async def community_checkin(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        result = await bot.streaks.community_checkin(interaction.guild_id, interaction.user.id)
        if result["completed_today"]:
            message = f"🌑 Community streak extended to **{result['current']} days**! {result['checkins']} members checked in today." + (f"\nMilestone reward: **+{result['reward']:,} NC** for today’s participants." if result["reward"] else "")
        elif result["checkins"] >= result["threshold"]:
            message = f"Today's community streak is already secured. Current: **{result['current']} days**."
        else:
            message = f"Check-in recorded: **{result['checkins']}/{result['threshold']}** members today. Community streak: {result['current']} days."
        await interaction.response.send_message(message, ephemeral=True)

    @bot.tree.command(name="quests", description="View your daily and weekly NOX quests")
    async def quests(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        rows = await bot.quests.overview(interaction.guild_id, interaction.user.id)
        progress = {(r["quest_key"], r["period_key"]): (int(r["progress"]), r["completed_at"] is not None) for r in rows}
        day = await bot.quests._period("daily")
        week = await bot.quests._period("weekly")
        from .quests import DAILY_QUESTS, WEEKLY_QUESTS
        lines = ["**Daily**"]
        for q in DAILY_QUESTS:
            amount, done = progress.get((q.key, day), (0, False))
            lines.append(f"• {q.description}: **{amount}/{q.target}** · {q.reward} NC {'✓' if done else ''}")
        lines.append("**Weekly**")
        for q in WEEKLY_QUESTS:
            amount, done = progress.get((q.key, week), (0, False))
            lines.append(f"• {q.description}: **{amount}/{q.target}** · {q.reward} NC {'✓' if done else ''}")
        await interaction.response.send_message("📜 **NOX Quests**\n" + "\n".join(lines), ephemeral=True)

    @bot.tree.command(name="trade_offer", description="Offer an escrow-protected item and/or NC trade")
    @app_commands.describe(member="Member to trade with", give_item="Item key you offer", give_quantity="Quantity offered",
                           give_coins="NC you offer", want_item="Item key you request", want_quantity="Quantity requested",
                           want_coins="NC you request")
    async def trade_offer(interaction: discord.Interaction, member: discord.Member,
                          give_item: str | None = None, give_quantity: int = 0, give_coins: int = 0,
                          want_item: str | None = None, want_quantity: int = 0, want_coins: int = 0) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            trade_id = await bot.trades.create(interaction.guild_id, interaction.user.id, member.id,
                give_item.lower() if give_item else None, give_quantity, give_coins,
                want_item.lower() if want_item else None, want_quantity, want_coins)
        except (UserError, ValueError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        if isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.channel.send(
                f"{member.mention}, you received NOX trade offer `#{trade_id}` from {interaction.user.mention}. "
                f"Review the offer with `/trade_accept` or `/trade_reject` within 10 minutes.")
        await interaction.response.send_message(
            f"Trade offer `#{trade_id}` sent to {member.mention}. Your offered assets are held safely in escrow for 10 minutes.", ephemeral=True)

    @bot.tree.command(name="trade_accept", description="Accept a trade offer sent to you")
    async def trade_accept(interaction: discord.Interaction, trade_id: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            status = await bot.trades.resolve(interaction.guild_id, trade_id, interaction.user.id, True)
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message("Trade completed." if status == "accepted" else "Trade expired; offered assets were returned.", ephemeral=True)

    @bot.tree.command(name="trade_reject", description="Reject a trade offer or cancel your own offer")
    async def trade_reject(interaction: discord.Interaction, trade_id: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        try:
            status = await bot.trades.resolve(interaction.guild_id, trade_id, interaction.user.id, False)
        except UserError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(f"Trade {status}; escrowed assets have been returned to the proposer.", ephemeral=True)

    @bot.tree.command(name="leaderboard", description="Show the top members by XP or Noir Coins")
    @app_commands.choices(category=[app_commands.Choice(name="XP", value="xp"),
                                    app_commands.Choice(name="Noir Coins", value="coins")])
    async def leaderboard(interaction: discord.Interaction, category: app_commands.Choice[str]) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if category.value == "xp":
            rows = await bot.db.pool.fetch(
                "SELECT user_id,username,xp AS score,level FROM members WHERE guild_id=$1 ORDER BY xp DESC LIMIT 10",
                interaction.guild_id)
        else:
            rows = await bot.db.pool.fetch(
                "SELECT user_id,username,coins AS score,level FROM members WHERE guild_id=$1 ORDER BY "
                "CASE WHEN user_id=$2 THEN 1 ELSE 0 END DESC,coins DESC LIMIT 10",
                interaction.guild_id, bot.settings.owner_id or 0)
        if not rows:
            await interaction.response.send_message("No leaderboard data yet.", ephemeral=True)
            return
        lines = [f"**{i}.** <@{r['user_id']}> · "
                 f"{'∞' if category.value == 'coins' and bot.wallet.is_owner(int(r['user_id'])) else f"{int(r['score']):,}"} {category.value.upper()}"
                 for i, r in enumerate(rows, 1)]
        await interaction.response.send_message("🏆 **NOX Leaderboard**\n" + "\n".join(lines))

    @bot.tree.command(name="nox_kick", description="Request a Super Admin-approved kick")
    async def nox_kick(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided") -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not await has_mod_access(interaction, "kick_members"):
            await interaction.response.send_message("You need Kick Members permission or NOX Super Admin access to request a kick.", ephemeral=True)
            return
        if member == interaction.user or member == interaction.guild.owner or is_super_admin(member.id):
            await interaction.response.send_message("That member cannot be kicked by this request.", ephemeral=True)
            return
        if (not is_super_admin(interaction.user.id) and member.top_role >= interaction.user.top_role
                and interaction.user != interaction.guild.owner):
            await interaction.response.send_message("Your role must be above the target member to request a kick.", ephemeral=True)
            return
        bot_member = interaction.guild.me
        if bot_member is None or member.top_role >= bot_member.top_role:
            await interaction.response.send_message("Move NOX's highest role above the target member.", ephemeral=True)
            return
        if is_super_admin(interaction.user.id):
            try:
                await member.kick(reason=f"NOX Super Admin: {reason[:400]}")
            except (discord.Forbidden, discord.HTTPException):
                log.exception("Super Admin kick failed for member %s", member.id)
                await interaction.response.send_message("Discord rejected the kick. Check NOX permissions and role position.", ephemeral=True)
                return
            await write_mod_log(interaction.guild, member.id, interaction.user.id, "kick", reason)
            await interaction.response.send_message(f"{member.mention} was kicked by NOX Super Admin.", ephemeral=True)
            return
        request_id = await create_moderation_request(interaction.guild, member, interaction.user, "kick", reason, interaction.channel)
        await interaction.response.send_message(
            f"Kick request `#{request_id}` created for {member.mention}. **Only the NOX Super Admin can approve it** before NOX takes action.",
            ephemeral=True)

    @bot.tree.command(name="nox_ban", description="Request a Super Admin-approved ban")
    async def nox_ban(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided") -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not await has_mod_access(interaction, "ban_members"):
            await interaction.response.send_message("You need Ban Members permission or NOX Super Admin access to request a ban.", ephemeral=True)
            return
        if member == interaction.user or member == interaction.guild.owner or is_super_admin(member.id):
            await interaction.response.send_message("That member cannot be banned by this request.", ephemeral=True)
            return
        if (not is_super_admin(interaction.user.id) and member.top_role >= interaction.user.top_role
                and interaction.user != interaction.guild.owner):
            await interaction.response.send_message("Your role must be above the target member to request a ban.", ephemeral=True)
            return
        bot_member = interaction.guild.me
        if bot_member is None or member.top_role >= bot_member.top_role:
            await interaction.response.send_message("Move NOX's highest role above the target member.", ephemeral=True)
            return
        if is_super_admin(interaction.user.id):
            try:
                await interaction.guild.ban(member, reason=f"NOX Super Admin: {reason[:400]}", delete_message_seconds=0)
            except (discord.Forbidden, discord.HTTPException):
                log.exception("Super Admin ban failed for member %s", member.id)
                await interaction.response.send_message("Discord rejected the ban. Check NOX permissions and role position.", ephemeral=True)
                return
            await write_mod_log(interaction.guild, member.id, interaction.user.id, "ban", reason)
            await interaction.response.send_message(f"{member.mention} was banned by NOX Super Admin.", ephemeral=True)
            return
        request_id = await create_moderation_request(interaction.guild, member, interaction.user, "ban", reason, interaction.channel)
        await interaction.response.send_message(
            f"Ban request `#{request_id}` created for {member.mention}. **Only the NOX Super Admin can approve it** before NOX takes action.",
            ephemeral=True)

    @bot.tree.command(name="nox_approve", description="Super Admin approval for a pending kick or ban request")
    async def nox_approve(interaction: discord.Interaction, request_id: int) -> None:
        if interaction.guild is None or interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if interaction.user.id != bot.settings.owner_id:
            await interaction.response.send_message("Only the NOX Super Admin can approve moderation actions.", ephemeral=True)
            return
        row = await bot.db.pool.fetchrow(
            "SELECT * FROM moderation_requests WHERE guild_id=$1 AND id=$2 AND status='pending' AND expires_at>NOW()",
            interaction.guild_id, request_id)
        if row is None:
            await interaction.response.send_message("Request not found, expired, or already resolved.", ephemeral=True)
            return
        action = str(row["action"])
        if int(row["target_id"]) == bot.settings.owner_id:
            await interaction.response.send_message("The NOX Super Admin is protected from NOX moderation actions.", ephemeral=True)
            return
        target = interaction.guild.get_member(int(row["target_id"]))
        if target is None:
            try:
                target = await interaction.guild.fetch_member(int(row["target_id"]))
            except discord.NotFound:
                target = None
        if target is not None:
            if target == interaction.guild.owner or is_super_admin(target.id):
                await interaction.response.send_message("The Discord server owner and NOX Super Admin cannot be moderated by NOX.", ephemeral=True)
                return
            bot_member = interaction.guild.me
            if bot_member is None or target.top_role >= bot_member.top_role:
                await interaction.response.send_message("NOX's highest role must be above the target member.", ephemeral=True)
                return
        elif action == "kick":
            await interaction.response.send_message("The member has already left; a kick cannot be applied.", ephemeral=True)
            return
        claimed = await bot.db.pool.fetchrow(
            """UPDATE moderation_requests SET status='processing',resolved_by=$3
               WHERE guild_id=$1 AND id=$2 AND status='pending' AND expires_at>NOW() RETURNING id""",
            interaction.guild_id, request_id, interaction.user.id)
        if claimed is None:
            await interaction.response.send_message("The request was already resolved or claimed by the Super Admin.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            reason = str(row["reason"] or "No reason provided")
            audit_reason = f"Approved by {interaction.user} ({interaction.user.id}); requested by {row['requested_by']}: {reason[:350]}"
            if action == "kick":
                await target.kick(reason=audit_reason)
            else:
                await interaction.guild.ban(target or discord.Object(id=int(row["target_id"])), reason=audit_reason, delete_message_seconds=0)
        except (discord.Forbidden, discord.HTTPException):
            log.exception("Approved moderation request %s failed during Discord action", request_id)
            await bot.db.pool.execute(
                "UPDATE moderation_requests SET status='failed',resolved_at=NOW() WHERE guild_id=$1 AND id=$2",
                interaction.guild_id, request_id)
            await interaction.followup.send("Discord rejected the action. Check NOX's permissions and role position; the request is marked failed.", ephemeral=True)
            return
        await bot.db.pool.execute(
            "UPDATE moderation_requests SET status='approved',resolved_at=NOW() WHERE guild_id=$1 AND id=$2",
            interaction.guild_id, request_id)
        await write_audit(interaction.guild_id, interaction.user.id, "moderation.approved", {
            "request_id": request_id, "target_id": int(row["target_id"]), "action": action,
            "requested_by": int(row["requested_by"]),
        })
        await write_mod_log(interaction.guild, int(row["target_id"]), interaction.user.id, action, reason)
        await interaction.followup.send(f"Request `#{request_id}` approved. The {action} has been executed and logged.", ephemeral=True)

    @bot.tree.command(name="nox_reject", description="Reject or cancel a pending kick or ban request")
    async def nox_reject(interaction: discord.Interaction, request_id: int) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        row = await bot.db.pool.fetchrow(
            "SELECT requested_by FROM moderation_requests WHERE guild_id=$1 AND id=$2 AND status='pending' AND expires_at>NOW()",
            interaction.guild_id, request_id)
        if row is None:
            await interaction.response.send_message("Request not found, expired, or already resolved.", ephemeral=True)
            return
        requester = int(row["requested_by"])
        is_requester = requester == interaction.user.id
        is_super_admin = interaction.user.id == bot.settings.owner_id
        if not is_requester and not is_super_admin:
            await interaction.response.send_message("Only the requester can cancel this request; only the NOX Super Admin can reject it.", ephemeral=True)
            return
        status = "cancelled" if is_requester and not is_super_admin else "rejected"
        updated = await bot.db.pool.fetchrow(
            "UPDATE moderation_requests SET status=$3,resolved_by=$4,resolved_at=NOW() WHERE guild_id=$1 AND id=$2 AND status='pending' RETURNING id",
            interaction.guild_id, request_id, status, interaction.user.id)
        if updated is None:
            await interaction.response.send_message("The request was already resolved or claimed by the Super Admin.", ephemeral=True)
            return
        await write_audit(interaction.guild_id, interaction.user.id, f"moderation.{status}", {
            "request_id": request_id, "requested_by": requester,
        })
        await interaction.response.send_message(f"Request `#{request_id}` {status}.", ephemeral=True)

    @bot.tree.command(name="nox_pending", description="List pending requests awaiting Super Admin approval")
    async def nox_pending(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if interaction.user.id != bot.settings.owner_id:
            await interaction.response.send_message("Only the NOX Super Admin can view the approval queue.", ephemeral=True)
            return
        rows = await bot.db.pool.fetch(
            "SELECT id,action,target_id,requested_by,reason,expires_at FROM moderation_requests "
            "WHERE guild_id=$1 AND status='pending' AND expires_at>NOW() ORDER BY created_at ASC LIMIT 8",
            interaction.guild_id)
        if not rows:
            await interaction.response.send_message("There are no pending moderation requests.", ephemeral=True)
            return
        lines = [f"• `#{r['id']}` **{r['action'].upper()}** <@{r['target_id']}> by <@{r['requested_by']}> — {r['reason'][:60]} · <t:{int(r['expires_at'].timestamp())}:R>" for r in rows]
        await interaction.response.send_message("**Pending NOX approvals (Super Admin only)**\n" + "\n".join(lines), ephemeral=True)

    @bot.tree.command(name="nox_mod_add", description="Super Admin: grant NOX moderator access")
    @app_commands.describe(member="Member to add as a NOX moderator")
    async def nox_mod_add(interaction: discord.Interaction, member: discord.Member) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not is_super_admin(interaction.user.id):
            await interaction.response.send_message("Only the NOX Super Admin can manage moderators.", ephemeral=True)
            return
        if member.bot or is_super_admin(member.id):
            await interaction.response.send_message("That account cannot be added as a moderator.", ephemeral=True)
            return
        row = await bot.db.pool.fetchrow(
            "INSERT INTO nox_moderators(guild_id,user_id,granted_by) VALUES($1,$2,$3) "
            "ON CONFLICT(guild_id,user_id) DO NOTHING RETURNING user_id",
            interaction.guild_id, member.id, interaction.user.id,
        )
        if row is None:
            await interaction.response.send_message(f"{member.mention} is already a NOX moderator.", ephemeral=True)
            return
        await write_audit(interaction.guild_id, interaction.user.id, "super_admin.moderator_added", {
            "moderator_id": member.id,
        })
        await interaction.response.send_message(f"{member.mention} is now a NOX moderator. Kick/ban requests still require your approval.", ephemeral=True)

    @bot.tree.command(name="nox_mod_remove", description="Super Admin: revoke NOX moderator access")
    @app_commands.describe(member="Member to remove from NOX moderators")
    async def nox_mod_remove(interaction: discord.Interaction, member: discord.Member) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not is_super_admin(interaction.user.id):
            await interaction.response.send_message("Only the NOX Super Admin can manage moderators.", ephemeral=True)
            return
        row = await bot.db.pool.fetchrow(
            "DELETE FROM nox_moderators WHERE guild_id=$1 AND user_id=$2 RETURNING user_id",
            interaction.guild_id, member.id,
        )
        if row is None:
            await interaction.response.send_message(f"{member.mention} is not a NOX moderator.", ephemeral=True)
            return
        await write_audit(interaction.guild_id, interaction.user.id, "super_admin.moderator_removed", {
            "moderator_id": member.id,
        })
        await interaction.response.send_message(f"NOX moderator access revoked for {member.mention}.", ephemeral=True)

    @bot.tree.command(name="nox_mod_list", description="Super Admin: list NOX moderators")
    async def nox_mod_list(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not is_super_admin(interaction.user.id):
            await interaction.response.send_message("Only the NOX Super Admin can view the moderator roster.", ephemeral=True)
            return
        rows = await bot.db.pool.fetch(
            "SELECT user_id,granted_by,created_at FROM nox_moderators WHERE guild_id=$1 ORDER BY created_at ASC LIMIT 20",
            interaction.guild_id,
        )
        if not rows:
            await interaction.response.send_message("There are no NOX moderators assigned in this server.", ephemeral=True)
            return
        lines = [f"• <@{int(row['user_id'])}> — added <t:{int(row['created_at'].timestamp())}:R>" for row in rows]
        await interaction.response.send_message("**NOX Moderator Roster** (Super Admin only)\n" + "\n".join(lines), ephemeral=True)

    @bot.tree.command(name="nox_warn", description="Issue a recorded warning to a member")
    async def nox_warn(interaction: discord.Interaction, member: discord.Member, reason: str) -> None:
        if interaction.guild is None or interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not await has_mod_access(interaction, "moderate_members"):
            await interaction.response.send_message("You need Moderate Members permission or NOX Super Admin access.", ephemeral=True)
            return
        if member == interaction.user or member == interaction.guild.owner or is_super_admin(member.id):
            await interaction.response.send_message("That member cannot be warned by this command.", ephemeral=True)
            return
        if (not is_super_admin(interaction.user.id) and member.top_role >= interaction.user.top_role
                and interaction.user != interaction.guild.owner):
            await interaction.response.send_message("Your role must be above the target member.", ephemeral=True)
            return
        try:
            await member.send(f"You received a warning in **{interaction.guild.name}**.\nReason: {reason[:1500]}")
        except discord.Forbidden:
            log.info("Could not DM warning to member %s in guild %s", member.id, interaction.guild.id)
        await write_mod_log(interaction.guild, member.id, interaction.user.id, "warn", reason)
        await interaction.response.send_message(f"Warning recorded for {member.mention}.")

    @bot.tree.command(name="nox_cases", description="View recent moderation cases for a member")
    async def nox_cases(interaction: discord.Interaction, member: discord.Member) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not await has_mod_access(interaction, "moderate_members"):
            await interaction.response.send_message("You need Moderate Members permission or NOX Super Admin access.", ephemeral=True)
            return
        rows = await bot.db.pool.fetch(
            "SELECT action,reason,moderator_id,created_at FROM moderation_cases WHERE guild_id=$1 AND target_id=$2 ORDER BY created_at DESC LIMIT 8",
            interaction.guild_id, member.id)
        if not rows:
            await interaction.response.send_message("No moderation cases found for this member.", ephemeral=True)
            return
        lines = [f"• **{r['action'].title()}** by <@{r['moderator_id']}> — {(r['reason'] or 'No reason')[:100]} · <t:{int(r['created_at'].timestamp())}:R>" for r in rows]
        await interaction.response.send_message(f"**Recent NOX cases for {member.mention}**\n" + "\n".join(lines), ephemeral=True)

    @bot.tree.command(name="nox_purge", description="Delete up to 100 recent messages in this channel")
    @app_commands.describe(amount="Number of recent messages to delete (1–100)")
    async def nox_purge(interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100]) -> None:
        if interaction.guild is None or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("Use this command in a text channel.", ephemeral=True)
            return
        if not await has_mod_access(interaction, "manage_messages"):
            await interaction.response.send_message("You need Manage Messages permission or NOX Super Admin access.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        deleted = await interaction.channel.purge(limit=amount, reason=f"Purged by {interaction.user} ({interaction.user.id})")
        await write_mod_log(interaction.guild, interaction.user.id, interaction.user.id, "purge", f"Deleted {len(deleted)} messages in #{interaction.channel.name}")
        await write_audit(interaction.guild.id, interaction.user.id, "moderation.purge_details", {
            "channel_id": interaction.channel.id, "deleted_count": len(deleted),
        })
        await interaction.followup.send(f"Deleted {len(deleted)} messages.", ephemeral=True)

    @bot.tree.command(name="nox_timeout", description="Timeout a member for up to 28 days")
    @app_commands.describe(minutes="Timeout duration in minutes (1–40320)")
    async def nox_timeout(interaction: discord.Interaction, member: discord.Member, minutes: app_commands.Range[int, 1, 40320], reason: str = "No reason provided") -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not await has_mod_access(interaction, "moderate_members"):
            await interaction.response.send_message("You need Moderate Members permission or NOX Super Admin access.", ephemeral=True)
            return
        if member == interaction.user or member == interaction.guild.owner or is_super_admin(member.id):
            await interaction.response.send_message("That member cannot be timed out by this command.", ephemeral=True)
            return
        if (not is_super_admin(interaction.user.id) and member.top_role >= interaction.user.top_role
                and interaction.user != interaction.guild.owner):
            await interaction.response.send_message("Your role must be above the target member.", ephemeral=True)
            return
        bot_member = interaction.guild.me
        if bot_member is None or member.top_role >= bot_member.top_role:
            await interaction.response.send_message("Move NOX's highest role above the target member.", ephemeral=True)
            return
        from datetime import timedelta
        await member.timeout(timedelta(minutes=minutes), reason=f"{interaction.user}: {reason[:400]}")
        await write_mod_log(interaction.guild, member.id, interaction.user.id, "timeout", reason, minutes)
        await interaction.response.send_message(f"Timed out {member.mention} for {minutes} minutes. Reason: {reason[:500]}")

    @bot.tree.command(name="ask", description="Tanya NOX AI")
    @app_commands.describe(prompt="Pertanyaan atau pesan kamu")
    async def ask(interaction: discord.Interaction, prompt: app_commands.Range[str, 1, 1500]) -> None:
        if not bot.ai.enabled:
            await interaction.response.send_message("NOX AI belum dikonfigurasi. Fitur komunitas tetap aktif.", ephemeral=True)
            return
        cooldown = bot.brain.check_cooldown("chat", interaction.user.id, bot.settings.ai_cooldown_seconds)
        if cooldown:
            await interaction.response.send_message(f"Sabar, coba lagi {cooldown} detik.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            answer = await bot.brain.reply(interaction.user, prompt)
        except AIError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        for part in chunks(answer):
            await interaction.followup.send(part, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @bot.tree.command(name="wake", description="Bangunkan NOX untuk membuka obrolan duluan")
    async def wake(interaction: discord.Interaction) -> None:
        if not bot.ai.enabled:
            await interaction.response.send_message("NOX AI belum dikonfigurasi.", ephemeral=True)
            return
        if interaction.guild_id and not bot.settings.enable_message_content:
            await interaction.response.send_message("Wake di server butuh Message Content Intent.", ephemeral=True)
            return
        active = bot.talk.active_for(interaction.user.id)
        if active:
            await interaction.response.send_message(
                f"Kamu masih punya sesi aktif di <#{active['channel_id']}>. Akhiri dengan `/deeptalk end`.", ephemeral=True)
            return
        cooldown = bot.brain.check_cooldown("wake", interaction.user.id, 60)
        if cooldown:
            await interaction.response.send_message(f"NOX baru bangun. Coba lagi {cooldown} detik.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        try:
            opener = await bot.brain.open_conversation(
                interaction.user, include_private=interaction.guild_id is None)
            session = await bot.talk.start(
                interaction.user, interaction.channel_id, interaction.guild_id,
                origin="wake", opener=opener,
            )
        except AIError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        if session is None:
            await interaction.followup.send("Sesi aktif kamu sudah ada.", ephemeral=True)
            return
        opener_parts = list(chunks(opener, 1700))
        opener_parts[0] += "\n-# Balas langsung di channel ini untuk melanjutkan DeepTalk. Akhiri dengan `/deeptalk end`."
        if interaction.guild_id:
            opener_parts[0] += " Channel ini dapat dibaca anggota lain; NOX tidak memakai memori pribadi di channel server. Gunakan DM untuk DeepTalk privat."
        for part in opener_parts:
            await interaction.followup.send(part, allowed_mentions=discord.AllowedMentions.none())

    @bot.tree.command(name="deep_talk", description="Kirim satu giliran ke sesi DeepTalk aktif")
    @app_commands.describe(topic="Pesan atau topik yang ingin kamu bahas")
    async def deep_talk(interaction: discord.Interaction, topic: app_commands.Range[str, 1, 1500]) -> None:
        if not bot.ai.enabled:
            await interaction.response.send_message("NOX AI belum dikonfigurasi.", ephemeral=True)
            return
        active = bot.talk.active_for(interaction.user.id)
        if active is None:
            await interaction.response.send_message("Mulai sesi dengan `/deeptalk start` atau `/wake` dulu.", ephemeral=True)
            return
        if active["channel_id"] != interaction.channel_id:
            await interaction.response.send_message(f"Lanjutkan sesi di <#{active['channel_id']}>.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            answer = await bot.talk.respond(interaction.user, active, topic)
        except AIError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        for part in chunks(answer):
            await interaction.followup.send(part, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @bot.tree.command(name="deep_talk_reset", description="Akhiri sesi DeepTalk aktifmu")
    async def deep_talk_reset(interaction: discord.Interaction) -> None:
        active = bot.talk.active_for(interaction.user.id)
        if active is None:
            await interaction.response.send_message("Tidak ada sesi DeepTalk aktif.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        summary, saved = await bot.talk.end(interaction.user.id, active["id"])
        message = "Sesi DeepTalk diakhiri dan transkripnya dihapus."
        if summary:
            message += f"\nRingkasan: {summary}"
        if saved:
            message += f"\nMemori baru: {saved}."
        await interaction.followup.send(message, ephemeral=True)

    @bot.tree.command(name="remember", description="Simpan satu memori pribadi untuk NOX")
    @app_commands.describe(key="Nama singkat memori", value="Fakta tentang dirimu")
    async def remember(interaction: discord.Interaction, key: app_commands.Range[str, 1, 50],
                       value: app_commands.Range[str, 1, 200]) -> None:
        content = memory_logic.clean_memory_text(f"{key}: {value}")
        if memory_logic.looks_sensitive(content):
            await interaction.response.send_message("NOX tidak menyimpan password, token, nomor identitas, data kesehatan, atau informasi sensitif.", ephemeral=True)
            return
        result = await bot.ai_store.add_memory(interaction.user.id, content, cap=bot.settings.max_memories)
        messages = {"ok": "Oke, NOX ingat.", "duplicate": "NOX sudah ingat itu.", "full": f"Memori penuh (maks {bot.settings.max_memories}). Hapus beberapa dulu."}
        await interaction.response.send_message(messages[result], ephemeral=True)

    @bot.tree.command(name="memories", description="Lihat memori pribadi yang NOX simpan")
    async def memories(interaction: discord.Interaction) -> None:
        rows = await bot.ai_store.list_memories(interaction.user.id, 100)
        if not rows:
            await interaction.response.send_message("NOX belum menyimpan memori tentangmu.", ephemeral=True)
            return
        lines = [f"`#{row['id']}` {'★' * int(row['importance'])} {row['content'][:130]}" for row in rows[:10]]
        await interaction.response.send_message("**Memori pribadimu**\n" + "\n".join(lines) + "\n-# Kelola lengkap lewat `/memory list`.", ephemeral=True)

    @bot.tree.command(name="forget", description="Hapus satu memori berdasarkan nama")
    @app_commands.describe(key="Nama singkat memori yang disimpan lewat /remember")
    async def forget(interaction: discord.Interaction, key: app_commands.Range[str, 1, 50]) -> None:
        removed = await bot.ai_store.delete_memory_by_prefix(interaction.user.id, key)
        await interaction.response.send_message("Sudah dilupakan." if removed else "Memori dengan nama itu tidak ditemukan.", ephemeral=True)

    # Group commands retained from the Phase 2 specification.
    memory_group = app_commands.Group(name="memory", description="Kelola memori pribadi NOX")

    @memory_group.command(name="add", description="Suruh NOX mengingat fakta tentang dirimu")
    @app_commands.describe(text="Contoh: Suka main Valorant", importance="Tingkat kepentingan 1-5")
    async def memory_add(interaction: discord.Interaction, text: app_commands.Range[str, 3, 200],
                         importance: app_commands.Range[int, 1, 5] = 3) -> None:
        content = memory_logic.clean_memory_text(text)
        if memory_logic.looks_sensitive(content):
            await interaction.response.send_message("Itu terlihat seperti data sensitif. NOX tidak menyimpannya.", ephemeral=True)
            return
        result = await bot.ai_store.add_memory(
            interaction.user.id, content, importance=importance, source="manual", cap=bot.settings.max_memories)
        messages = {"ok": "Oke, NOX ingat.", "duplicate": "NOX sudah ingat itu.",
                    "full": f"Memori penuh (maks {bot.settings.max_memories}). Hapus beberapa dulu dengan `/memory forget`."}
        await interaction.response.send_message(messages[result], ephemeral=True)

    @memory_group.command(name="list", description="Lihat semua memori yang NOX simpan")
    async def memory_list(interaction: discord.Interaction) -> None:
        rows = await bot.ai_store.list_memories(interaction.user.id, 100)
        if not rows:
            await interaction.response.send_message("NOX belum menyimpan memori tentangmu.", ephemeral=True)
            return
        lines, total = [], 0
        for row in rows:
            line = f"`#{row['id']}` {'★' * int(row['importance'])} {row['content']}"
            if total + len(line) > 1750:
                lines.append(f"…dan {len(rows) - len(lines)} memori lainnya.")
                break
            lines.append(line)
            total += len(line) + 1
        await interaction.response.send_message("**Memori NOX tentangmu**\n" + "\n".join(lines), ephemeral=True)

    @memory_group.command(name="forget", description="Hapus satu memori berdasarkan ID")
    @app_commands.describe(memory_id="Nomor memori dari /memory list")
    async def memory_forget(interaction: discord.Interaction, memory_id: app_commands.Range[int, 1, 2_000_000_000]) -> None:
        removed = await bot.ai_store.delete_memory(interaction.user.id, memory_id)
        await interaction.response.send_message("Sudah dilupakan." if removed else "Memori itu tidak ditemukan.", ephemeral=True)

    @memory_group.command(name="clear", description="Hapus semua memori dan ringkasan DeepTalk")
    async def memory_clear(interaction: discord.Interaction) -> None:
        view = ConfirmView(interaction.user.id, "Ya, hapus semua")
        await interaction.response.send_message(
            "Yakin hapus semua memori dan ringkasan DeepTalk? Transkrip aktif juga akan dihapus. Ini tidak bisa dibatalkan.",
            view=view, ephemeral=True,
        )
        await view.wait()
        if view.value:
            count = await bot.talk.clear_user(interaction.user.id)
            await interaction.edit_original_response(content=f"Selesai. {count} memori dihapus; ringkasan/transkrip dibersihkan dan sapaan proaktif dimatikan. Gaya adaptif bisa direset lewat `/persona reset`.", view=None)
        elif view.value is None:
            await interaction.edit_original_response(content="Waktu konfirmasi habis. Tidak ada yang dihapus.", view=None)

    @memory_group.command(name="auto", description="Aktifkan/nonaktifkan ekstraksi memori otomatis dari DeepTalk")
    @app_commands.describe(enabled="True = NOX boleh menyimpan fakta tahan lama dari sesi DeepTalk")
    async def memory_auto(interaction: discord.Interaction, enabled: bool) -> None:
        await bot.ai_store.ensure_profile(interaction.user.id, interaction.user.name)
        await bot.ai_store.set_flag(interaction.user.id, "auto_memory", enabled)
        await interaction.response.send_message("Memori otomatis: " + ("AKTIF" if enabled else "MATI"), ephemeral=True)

    persona_group = app_commands.Group(name="persona", description="Lihat atau reset gaya adaptif NOX")

    @persona_group.command(name="show", description="Lihat gaya yang NOX pelajari dari cara mengetikmu")
    async def persona_show(interaction: discord.Interaction) -> None:
        row = await bot.ai_store.ensure_profile(interaction.user.id, interaction.user.name)
        profile = profile_from_row(row)
        await interaction.response.send_message(
            f"**Gaya NOX ke kamu** (dari {profile.samples} pesan)\n"
            f"Formalitas: {bar(profile.formality)}\nDetail: {bar(profile.verbosity)}\n"
            f"Humor: {bar(profile.humor)}\nEmoji: {bar(profile.emoji)}\n\n"
            f"Instruksi gaya: {adaptive.describe(profile)}\n-# Yang disimpan hanya angka gaya, bukan isi pesan.", ephemeral=True)

    @persona_group.command(name="reset", description="Reset gaya adaptif NOX ke default")
    async def persona_reset(interaction: discord.Interaction) -> None:
        await bot.ai_store.ensure_profile(interaction.user.id, interaction.user.name)
        await bot.ai_store.reset_style(interaction.user.id)
        await interaction.response.send_message("Gaya adaptif direset. NOX belajar dari awal lagi.", ephemeral=True)

    deeptalk_group = app_commands.Group(name="deeptalk", description="Kelola sesi percakapan mendalam NOX")

    @deeptalk_group.command(name="start", description="Mulai sesi DeepTalk yang bisa berlanjut tanpa command")
    @app_commands.describe(topic="Topik awal (opsional)")
    async def deeptalk_start(interaction: discord.Interaction, topic: app_commands.Range[str, 1, 200] | None = None) -> None:
        if not bot.ai.enabled:
            await interaction.response.send_message("NOX AI belum dikonfigurasi.", ephemeral=True)
            return
        if interaction.guild_id and not bot.settings.enable_message_content:
            await interaction.response.send_message("DeepTalk di server butuh Message Content Intent.", ephemeral=True)
            return
        active = bot.talk.active_for(interaction.user.id)
        if active:
            await interaction.response.send_message(f"Kamu masih punya sesi aktif di <#{active['channel_id']}>.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        session = await bot.talk.start(interaction.user, interaction.channel_id, interaction.guild_id, topic=topic, origin="user")
        if session is None:
            await interaction.followup.send("Sesi aktif kamu sudah ada.", ephemeral=True)
            return
        if topic:
            try:
                answer = await bot.talk.respond(interaction.user, session, topic)
            except AIError as exc:
                await interaction.followup.send(str(exc), ephemeral=True)
                return
            answer_parts = list(chunks(answer, 1700))
            if interaction.guild_id:
                answer_parts[0] += "\n-# Pesan di channel ini terlihat anggota lain. Memori pribadi hanya digunakan dan diekstrak dalam sesi DM."
            for part in answer_parts:
                await interaction.followup.send(part, allowed_mentions=discord.AllowedMentions.none())
        else:
            await interaction.followup.send(
                "**DeepTalk dimulai.** Balas pesan biasa di channel ini, tidak perlu command. "
                f"Sesi otomatis ditutup setelah {bot.settings.deeptalk_idle_minutes} menit tanpa aktivitas. "
                "Akhiri kapan saja dengan `/deeptalk end`.\n-# Pesan di channel ini terlihat anggota lain. Memori pribadi hanya digunakan dan diekstrak dalam sesi DM.",
                allowed_mentions=discord.AllowedMentions.none())

    @deeptalk_group.command(name="end", description="Akhiri sesi dan hapus transkripnya")
    async def deeptalk_end(interaction: discord.Interaction) -> None:
        active = bot.talk.active_for(interaction.user.id)
        if not active:
            await interaction.response.send_message("Tidak ada sesi DeepTalk aktif.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        summary, saved = await bot.talk.end(interaction.user.id, active["id"])
        message = "Sesi selesai. Transkrip percakapan dihapus."
        if summary:
            message += f"\n**Ringkasan:** {summary}"
        if saved:
            message += f"\nNOX menyimpan {saved} memori baru sesuai pengaturanmu."
        await interaction.followup.send(message, ephemeral=True)

    @deeptalk_group.command(name="status", description="Lihat status sesi DeepTalk aktif")
    async def deeptalk_status(interaction: discord.Interaction) -> None:
        active = bot.talk.active_for(interaction.user.id)
        if not active:
            await interaction.response.send_message("Tidak ada sesi DeepTalk aktif.", ephemeral=True)
            return
        row = await bot.ai_store.get_session(active["id"])
        await interaction.response.send_message(
            f"Sesi aktif di <#{active['channel_id']}> · {int(row['turn_count'])} giliran · "
            f"dimulai <t:{int(row['started_at'].timestamp())}:R>.", ephemeral=True)

    @bot.tree.command(name="initiative", description="Izinkan NOX menyapa duluan lewat DM")
    @app_commands.describe(enabled="True = aktifkan DM proaktif; False = matikan")
    async def initiative(interaction: discord.Interaction, enabled: bool) -> None:
        if enabled and not bot.ai.enabled:
            await interaction.response.send_message("NOX AI belum dikonfigurasi.", ephemeral=True)
            return
        await bot.ai_store.ensure_profile(interaction.user.id, interaction.user.name)
        await bot.ai_store.set_flag(interaction.user.id, "initiative_enabled", enabled)
        if enabled:
            await bot.ai_store.touch_interaction(interaction.user.id)
            cfg = bot.settings
            message = (
                "Oke, NOX boleh menyapa lewat DM. Batasnya: setelah kamu tidak berinteraksi dengan NOX selama "
                f"{cfg.initiative_min_idle_hours} jam; maksimal sekali setiap {cfg.initiative_min_gap_hours} jam; "
                f"hanya pukul {cfg.initiative_start_hour:02d}:00–{cfg.initiative_end_hour:02d}:00 ({cfg.timezone}); "
                "dan hanya jika ada memori/ringkasan yang relevan. Balas `stop` di DM kapan saja untuk mematikan."
            )
        else:
            message = "Oke, NOX tidak akan menyapa duluan lagi."
        await interaction.response.send_message(message, ephemeral=True)

    @bot.tree.command(name="verify_panel", description="Post a self-service member verification panel")
    async def verify_panel(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not is_super_admin(interaction.user.id):
            await interaction.response.send_message("Only the NOX Super Admin can change NOX configuration and season controls.", ephemeral=True)
            return
        row = await bot.db.pool.fetchrow(
            "SELECT verified_role_id FROM guild_configs WHERE guild_id=$1", interaction.guild_id)
        if row is None or row["verified_role_id"] is None:
            await interaction.response.send_message("Configure a verified role first with `/nox_config`.", ephemeral=True)
            return
        if not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("Run this command in a text channel.", ephemeral=True)
            return
        await interaction.channel.send(
            "Press **Verify** to receive the member role and unlock the community.",
            view=VerifyView(bot, interaction.guild_id))
        await interaction.response.send_message("Verification panel posted.", ephemeral=True)

    @bot.tree.command(name="nox_config", description="Configure NOX welcome and moderation log channels")
    @app_commands.describe(log_channel="Channel for moderation logs", welcome_channel="Channel for welcome messages",
                           verified_role="Role assigned by the verify button", automod_enabled="Enable anti-spam, repeated-message, and mention-flood protection")
    async def nox_config(interaction: discord.Interaction, log_channel: discord.TextChannel | None = None,
                         welcome_channel: discord.TextChannel | None = None,
                         verified_role: discord.Role | None = None,
                         automod_enabled: bool | None = None) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not is_super_admin(interaction.user.id):
            await interaction.response.send_message("Only the NOX Super Admin can change NOX configuration and season controls.", ephemeral=True)
            return
        if verified_role is not None:
            bot_member = interaction.guild.get_member(bot.user.id) if interaction.guild and bot.user else None
            if (bot_member is None or verified_role.is_default() or verified_role.managed
                    or not verified_role.is_assignable() or verified_role >= bot_member.top_role):
                await interaction.response.send_message("Choose a normal, assignable role below NOX's highest role.", ephemeral=True)
                return
        await bot.db.pool.execute(
            """INSERT INTO guild_configs(guild_id,log_channel_id,welcome_channel_id,verified_role_id,automod_enabled)
               VALUES($1,$2,$3,$4,COALESCE($5,FALSE)) ON CONFLICT(guild_id) DO UPDATE SET
               log_channel_id=COALESCE(EXCLUDED.log_channel_id,guild_configs.log_channel_id),
               welcome_channel_id=COALESCE(EXCLUDED.welcome_channel_id,guild_configs.welcome_channel_id),
               verified_role_id=COALESCE(EXCLUDED.verified_role_id,guild_configs.verified_role_id),
               automod_enabled=COALESCE($5,guild_configs.automod_enabled)""",
            interaction.guild_id, log_channel.id if log_channel else None,
            welcome_channel.id if welcome_channel else None, verified_role.id if verified_role else None,
            automod_enabled)
        if automod_enabled is True:
            bot.automod_guilds.add(interaction.guild_id)
        elif automod_enabled is False:
            bot.automod_guilds.discard(interaction.guild_id)
        await write_audit(interaction.guild_id, interaction.user.id, "config.updated", {
            "log_channel_id": log_channel.id if log_channel else None,
            "welcome_channel_id": welcome_channel.id if welcome_channel else None,
            "verified_role_id": verified_role.id if verified_role else None,
            "automod_enabled": automod_enabled,
        })
        await interaction.response.send_message("NOX server settings saved.", ephemeral=True)

    @bot.tree.command(name="season", description="View the current or most recently ended NOX season")
    async def season(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        row = await bot.db.pool.fetchrow(
            "SELECT id,name,starts_at,ends_at,status,(status='active' AND ends_at>NOW()) AS is_active "
            "FROM seasons WHERE guild_id=$1 "
            "ORDER BY CASE WHEN status='active' AND ends_at>NOW() THEN 0 ELSE 1 END, id DESC LIMIT 1",
            interaction.guild_id)
        if row is None:
            await interaction.response.send_message("No season has been created yet. A server administrator can start one with `/season_start`.", ephemeral=True)
            return
        rows = await bot.db.pool.fetch(
            "SELECT user_id,xp FROM season_xp WHERE guild_id=$1 AND season_id=$2 AND user_id<>$3 "
            "ORDER BY xp DESC,user_id ASC LIMIT 10",
            interaction.guild_id, row["id"], bot.settings.owner_id)
        lines = [f"**{i}.** <@{r['user_id']}> · {int(r['xp']):,} XP" for i, r in enumerate(rows, 1)] or ["No seasonal XP recorded yet."]
        status = "Active" if row["is_active"] else "Ended"
        await interaction.response.send_message(
            f"🏁 **{row['name']}** · {status}\nEnds: <t:{int(row['ends_at'].timestamp())}:R>\n"
            + "\n".join(lines), ephemeral=True)

    @bot.tree.command(name="season_start", description="Start a new server season with a chosen duration")
    @app_commands.describe(name="Season name", duration_days="Duration in days (1–365)")
    async def season_start(interaction: discord.Interaction, name: app_commands.Range[str, 1, 40],
                           duration_days: app_commands.Range[int, 1, 365]) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not is_super_admin(interaction.user.id):
            await interaction.response.send_message("Only the NOX Super Admin can change NOX configuration and season controls.", ephemeral=True)
            return
        expired_season = await bot.seasons.end_active(interaction.guild_id, expired_only=True)
        if expired_season is not None:
            await write_audit(interaction.guild_id, interaction.user.id, "season.auto_ended", expired_season)
        try:
            row = await bot.db.pool.fetchrow(
                "INSERT INTO seasons(guild_id,name,starts_at,ends_at,created_by) "
                "VALUES($1,$2,NOW(),NOW()+($3::int * INTERVAL '1 day'),$4) RETURNING id,ends_at",
                interaction.guild_id, name.strip(), duration_days, interaction.user.id)
        except Exception as exc:
            if "idx_one_active_season_per_guild" in str(exc) or "unique" in str(exc).lower():
                await interaction.response.send_message("A season is already active. End it with `/season_end` first.", ephemeral=True)
                return
            raise
        await write_audit(interaction.guild_id, interaction.user.id, "season.started", {
            "season_id": int(row["id"]), "name": name.strip(), "duration_days": int(duration_days),
        })
        await interaction.response.send_message(
            f"Season **{name.strip()}** started for {duration_days} days. It ends <t:{int(row['ends_at'].timestamp())}:R>.", ephemeral=True)

    @bot.tree.command(name="season_end", description="End the active server season")
    async def season_end(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        if not is_super_admin(interaction.user.id):
            await interaction.response.send_message("Only the NOX Super Admin can change NOX configuration and season controls.", ephemeral=True)
            return
        ended = await bot.seasons.end_active(interaction.guild_id)
        if ended is None:
            await interaction.response.send_message("There is no active season to end.", ephemeral=True)
            return
        await write_audit(interaction.guild_id, interaction.user.id, "season.ended", ended)
        payout_text = "\n".join(
            f"#{p['rank']} <@{p['user_id']}>: **+{p['reward']:,} NC**"
            for p in ended["payouts"]
        )
        await interaction.response.send_message(
            f"Season **{ended['name']}** ended. Leaderboard rewards were distributed."
            + (f"\n{payout_text}" if payout_text else "\nNo eligible leaderboard entries."),
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @bot.tree.command(name="title_create", description="Super Admin: create a custom personal title")
    @app_commands.describe(title="The title to create (up to 24 characters)")
    async def title_create(interaction: discord.Interaction, title: app_commands.Range[str, 1, 24]) -> None:
        if bot.settings.owner_id is None or interaction.user.id != bot.settings.owner_id:
            await interaction.response.send_message("This command is reserved for NOX Super Admin.", ephemeral=True)
            return
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        key = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:32]
        if not key:
            await interaction.response.send_message("Choose a title containing letters or numbers.", ephemeral=True)
            return
        await bot.db.pool.execute(
            """INSERT INTO member_titles(guild_id,user_id,title_key,title_name,equipped)
               VALUES($1,$2,$3,$4,FALSE) ON CONFLICT(guild_id,user_id,title_key)
               DO UPDATE SET title_name=EXCLUDED.title_name""",
            interaction.guild_id, interaction.user.id, key, title.strip())
        await write_audit(interaction.guild_id, interaction.user.id, "super_admin.title_created", {
            "title_key": key, "title_name": title.strip(),
        })
        await interaction.response.send_message(f"Created your custom title **{title.strip()}**. Equip it with `/title_equip`.", ephemeral=True)

    @bot.tree.command(name="title_equip", description="Super Admin: equip one of your custom titles")
    @app_commands.describe(title="Exact title name to equip")
    async def title_equip(interaction: discord.Interaction, title: app_commands.Range[str, 1, 24]) -> None:
        if bot.settings.owner_id is None or interaction.user.id != bot.settings.owner_id:
            await interaction.response.send_message("This command is reserved for NOX Super Admin.", ephemeral=True)
            return
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        async with bot.db.pool.acquire() as conn:
            async with conn.transaction():
                target = await conn.fetchrow(
                    "SELECT title_key,title_name FROM member_titles WHERE guild_id=$1 AND user_id=$2 AND LOWER(title_name)=LOWER($3)",
                    interaction.guild_id, interaction.user.id, title.strip())
                if target is None:
                    await interaction.response.send_message("You have not created that title yet.", ephemeral=True)
                    return
                await conn.execute("UPDATE member_titles SET equipped=FALSE WHERE guild_id=$1 AND user_id=$2",
                                   interaction.guild_id, interaction.user.id)
                await conn.execute(
                    "UPDATE member_titles SET equipped=TRUE WHERE guild_id=$1 AND user_id=$2 AND title_key=$3",
                    interaction.guild_id, interaction.user.id, target["title_key"])
        await write_audit(interaction.guild_id, interaction.user.id, "super_admin.title_equipped", {
            "title_key": str(target["title_key"]), "title_name": str(target["title_name"]),
        })
        await interaction.response.send_message(f"Equipped **{target['title_name']}**.", ephemeral=True)

    @bot.tree.command(name="profile", description="Show your NOX community profile")
    async def profile(interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        row = await bot.db.pool.fetchrow(
            """SELECT m.xp,m.level,m.coins,s.current_days,s.best_days,t.title_name
               FROM members m LEFT JOIN streaks s ON s.guild_id=m.guild_id AND s.user_id=m.user_id
               LEFT JOIN member_titles t ON t.guild_id=m.guild_id AND t.user_id=m.user_id AND t.equipped=TRUE
               WHERE m.guild_id=$1 AND m.user_id=$2""",
            interaction.guild_id, interaction.user.id,
        )
        if row is None:
            await interaction.response.send_message("Your profile is ready; earn XP to begin.", ephemeral=True)
            return
        balance = int(row["coins"])
        title_line = f"\nTitle: **{row['title_name']}**" if row["title_name"] else ""
        streak = int(row["current_days"] or 0)
        best = int(row["best_days"] or 0)
        achievements = await bot.db.pool.fetchval(
            "SELECT COUNT(*) FROM member_achievements WHERE guild_id=$1 AND user_id=$2",
            interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(
            f"**{interaction.user.display_name}**{title_line}\n"
            f"Level: **{row['level']}** · XP: **{row['xp']:,}**\n"
            f"Noir Coins: **{'∞' if bot.wallet.is_owner(interaction.user.id) else f'{balance:,}'}**\n"
            f"Fire Streak: **{streak} days** (best: {best})\n"
            f"Daily game-loss limit: **{'Unlimited' if bot.wallet.is_owner(interaction.user.id) else f'{game_loss_limit(int(row['level'])):,} NC'}**\n"
            f"Achievements: **{int(achievements or 0)}**"
        )

    bot.tree.add_command(memory_group)
    bot.tree.add_command(persona_group)
    bot.tree.add_command(deeptalk_group)

    @bot.tree.error
    async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, app_commands.MissingPermissions):
            message = "You do not have permission to use this command."
        elif isinstance(error, app_commands.CommandOnCooldown):
            message = f"Please wait {error.retry_after:.1f}s before trying again."
        else:
            log.exception("Application command failed", exc_info=error)
            message = "NOX hit an unexpected error. The incident has been logged."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    return bot
