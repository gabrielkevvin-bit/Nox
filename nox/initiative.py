"""Opt-in, rate-limited DM initiative; disabled by default for every user."""
from __future__ import annotations
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
import discord
from .ai import AIError
from .util import load_tz, chunks

if TYPE_CHECKING:
    from .bot import NoxBot

log = logging.getLogger("nox.initiative")


class InitiativeService:
    def __init__(self, bot: "NoxBot"):
        self.bot = bot
        self.timezone = load_tz(bot.settings.timezone)

    async def tick(self) -> None:
        bot = self.bot
        if not bot.ai.enabled:
            return
        cfg = bot.settings
        hour = datetime.now(self.timezone).hour
        if not (cfg.initiative_start_hour <= hour < cfg.initiative_end_hour):
            return
        candidates = await bot.ai_store.initiative_candidates(
            timedelta(hours=cfg.initiative_min_idle_hours),
            timedelta(hours=cfg.initiative_min_gap_hours), 2,
        )
        for row in candidates:
            try:
                await self.reach_out(int(row["user_id"]))
            except Exception:
                log.exception("Contextual initiative failed for user %s", row["user_id"])

    async def reach_out(self, user_id: int) -> None:
        bot = self.bot
        try:
            user = bot.get_user(user_id) or await bot.fetch_user(user_id)
        except discord.NotFound:
            await bot.ai_store.set_flag(user_id, "initiative_enabled", False)
            return
        # Mark before the API call so failures cannot create a rapid retry loop.
        await bot.ai_store.mark_initiative(user_id)
        session = None
        try:
            opener = await bot.brain.open_conversation(user)
            dm = await user.create_dm()
            session = await bot.talk.start(user, dm.id, None, origin="initiative", opener=opener)
            if session is None:
                return
            parts = list(chunks(opener, 1700))
            parts[0] += "\n-# NOX menyapa karena kamu mengaktifkan /initiative. Balas untuk melanjutkan, atau `stop` untuk mematikan sapaan otomatis."
            for part in parts:
                await dm.send(part, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            if session:
                await bot.talk.end(user_id, session["id"])
            await bot.ai_store.set_flag(user_id, "initiative_enabled", False)
            await bot.db.pool.execute(
                "UPDATE ai_user_profiles SET initiative_enabled=FALSE WHERE user_id=$1", user_id,
            )
            log.info("Initiative disabled for user %s because their DMs are closed", user_id)
        except AIError:
            log.info("AI unavailable for initiative user %s", user_id)
        except Exception:
            if session:
                await bot.talk.end(user_id, session["id"])
            log.exception("Could not send initiative DM to user %s", user_id)

    async def stop(self, user) -> None:
        await self.bot.ai_store.ensure_profile(user.id, user.name)
        await self.bot.ai_store.set_flag(user.id, "initiative_enabled", False)
        session = self.bot.talk.active_for(user.id)
        if session and session.get("guild_id") is None and session.get("origin") == "initiative":
            await self.bot.talk.end(user.id, session["id"])
