"""Persistent DeepTalk sessions with restart recovery and transcript deletion on close."""
from __future__ import annotations
import asyncio
import logging
import weakref
from typing import TYPE_CHECKING
import discord
from .ai import AIError
from .util import chunks
from . import memory_logic

if TYPE_CHECKING:
    from .bot import NoxBot

log = logging.getLogger("nox.talk")


class DeepTalk:
    def __init__(self, bot: "NoxBot"):
        self.bot = bot
        self._active: dict[int, dict] = {}
        self._locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()

    def _lock(self, user_id: int) -> asyncio.Lock:
        lock = self._locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[user_id] = lock
        return lock

    async def load(self) -> None:
        rows = await self.bot.ai_store.active_sessions()
        self._active = {int(row["user_id"]): {
            "id": int(row["id"]), "channel_id": int(row["channel_id"]),
            "guild_id": int(row["guild_id"]) if row["guild_id"] is not None else None,
            "origin": str(row["origin"]),
        } for row in rows}
        log.info("Restored %s active DeepTalk sessions", len(self._active))

    def active_count(self) -> int:
        return len(self._active)

    def active_for(self, user_id: int) -> dict | None:
        return self._active.get(user_id)

    def active_in(self, user_id: int, channel_id: int) -> dict | None:
        session = self._active.get(user_id)
        return session if session and session["channel_id"] == channel_id else None

    async def start(self, user, channel_id: int, guild_id: int | None, *,
                    topic: str | None = None, origin: str = "user", opener: str | None = None) -> dict | None:
        await self.bot.ai_store.ensure_profile(user.id, user.name)
        if origin != "initiative":
            await self.bot.ai_store.touch_interaction(user.id)
        session_id = await self.bot.ai_store.create_session(user.id, channel_id, guild_id, topic, origin)
        if session_id is None:
            return None
        if opener:
            try:
                await self.bot.ai_store.add_dt_message(session_id, "model", opener, is_user=False)
            except Exception:
                await self.bot.ai_store.end_session(session_id, None)
                raise
        session = {"id": session_id, "channel_id": channel_id, "guild_id": guild_id, "origin": origin}
        self._active[user.id] = session
        return session

    async def respond(self, user, session: dict, text: str) -> str:
        async with self._lock(user.id):
            current = self._active.get(user.id)
            if current is None or current["id"] != session["id"]:
                raise AIError("Sesi DeepTalk ini sudah berakhir. Mulai sesi baru dengan /deeptalk start.")
            cooldown = self.bot.brain.check_cooldown("deeptalk", user.id, 5)
            if cooldown:
                raise AIError(f"Tunggu {cooldown} detik sebelum mengirim pesan DeepTalk berikutnya.")
            history = await self.bot.ai_store.dt_history(session["id"], 20)
            answer = await self.bot.brain.reply(
                user, text, mode="deeptalk", history=history,
                include_private=session.get("guild_id") is None,
            )
            await self.bot.ai_store.add_dt_message(session["id"], "user", text, is_user=True)
            await self.bot.ai_store.add_dt_message(session["id"], "model", answer, is_user=False)
            return answer

    async def handle_message(self, message: discord.Message, session: dict) -> None:
        text = message.content.strip()
        if not text:
            return
        if len(text) > self.bot.settings.ai_max_input_chars:
            await message.reply(f"Pesannya kepanjangan (maks {self.bot.settings.ai_max_input_chars} karakter).", mention_author=False)
            return
        try:
            async with message.channel.typing():
                answer = await self.respond(message.author, session, text)
        except AIError as exc:
            await message.reply(str(exc), mention_author=False)
            return
        for index, part in enumerate(chunks(answer)):
            if index == 0:
                await message.reply(part, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
            else:
                await message.channel.send(part, allowed_mentions=discord.AllowedMentions.none())

    async def end(self, user_id: int, session_id: int, *, idle_only=None) -> tuple[str | None, int]:
        async with self._lock(user_id):
            if idle_only is not None and not await self.bot.ai_store.is_session_idle(session_id, idle_only):
                return None, 0
            session = self._active.get(user_id)
            session_row = await self.bot.ai_store.get_session(session_id)
            history = await self.bot.ai_store.dt_history(session_id, 40)
            summary, saved = None, 0
            private_session = session_row is not None and session_row["guild_id"] is None
            if private_session and sum(role == "user" for role, _ in history) >= 2 and self.bot.ai.enabled:
                try:
                    summary, memories = await self.bot.brain.summarize(user_id, history)
                    profile = await self.bot.ai_store.get_profile(user_id)
                    if profile and profile["auto_memory"]:
                        for item in memories:
                            if memory_logic.looks_sensitive(item["content"]):
                                continue
                            result = await self.bot.ai_store.add_memory(
                                user_id, item["content"], category=item["category"],
                                importance=item["importance"], source="auto",
                                cap=self.bot.settings.max_memories,
                            )
                            saved += result == "ok"
                except Exception:
                    log.exception("DeepTalk summary/extraction failed for session %s", session_id)
            ended = await self.bot.ai_store.end_session(session_id, summary)
            if ended and session and session["id"] == session_id:
                self._active.pop(user_id, None)
            return (summary, saved) if ended else (None, 0)

    async def clear_user(self, user_id: int) -> int:
        async with self._lock(user_id):
            count = await self.bot.ai_store.clear_private_data(user_id)
            self._active.pop(user_id, None)
            return count
