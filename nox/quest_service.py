"""Quest progression and rewards, updated atomically with wallet ledger."""
from __future__ import annotations
from typing import Any
from .errors import RuleViolation
from .quests import DAILY_QUESTS, WEEKLY_QUESTS
from .rules import DAILY_CHECKIN_QUEST_REWARD, WEEKLY_CHECKIN_QUEST_REWARD


class QuestService:
    def __init__(self, pool: Any, owner_id: int | None = None):
        self.pool, self.owner_id = pool, owner_id

    def is_owner(self, user_id: int) -> bool:
        return self.owner_id is not None and user_id == self.owner_id

    async def _advance_conn(self, conn: Any, guild_id: int, user_id: int, key: str, period: str,
                           increment: int, target: int, reward: int) -> bool:
        if increment <= 0:
            return False
        await conn.execute(
            "INSERT INTO quest_progress(guild_id,user_id,quest_key,period_key) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING",
            guild_id, user_id, key, period)
        row = await conn.fetchrow(
            "SELECT progress,completed_at FROM quest_progress WHERE guild_id=$1 AND user_id=$2 AND quest_key=$3 AND period_key=$4 FOR UPDATE",
            guild_id, user_id, key, period)
        if row["completed_at"] is not None:
            return False
        progress = min(target, int(row["progress"]) + increment)
        completed = progress >= target
        await conn.execute(
            "UPDATE quest_progress SET progress=$5,completed_at=CASE WHEN $6 THEN NOW() ELSE NULL END WHERE guild_id=$1 AND user_id=$2 AND quest_key=$3 AND period_key=$4",
            guild_id, user_id, key, period, progress, completed)
        if completed:
            await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, user_id)
            await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2 FOR UPDATE", guild_id, user_id)
            # Owner rewards are virtual. Do not create a fake wallet operation or ledger entry.
            if not self.is_owner(user_id):
                operation_key = f"quest:{key}:{period}:{user_id}"
                inserted = await conn.fetchrow(
                    "INSERT INTO wallet_operations(guild_id,operation_key,operation_type,actor_id,subject_id,amount) "
                    "VALUES($1,$2,'quest',$3,NULL,$4) ON CONFLICT DO NOTHING RETURNING operation_key",
                    guild_id, operation_key, user_id, reward)
                if inserted is not None:
                    await conn.execute(
                        "UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2",
                        guild_id, user_id, reward)
                    await conn.execute(
                        "INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) VALUES($1,$2,NULL,$3,'quest_reward',$4)",
                        guild_id, user_id, reward, operation_key)
        return completed

    async def _advance(self, guild_id: int, user_id: int, key: str, period: str,
                       increment: int, target: int, reward: int) -> bool:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                return await self._advance_conn(conn, guild_id, user_id, key, period,
                                                increment, target, reward)

    async def record_message(self, guild_id: int, user_id: int) -> list[str]:
        day = await self._period("daily")
        week = await self._period("weekly")
        completed = []
        for quest in DAILY_QUESTS:
            if quest.key == "chat_20" and await self._advance(guild_id, user_id, quest.key, day, 1, quest.target, quest.reward):
                completed.append(quest.key)
        for quest in WEEKLY_QUESTS:
            if quest.key == "chat_150" and await self._advance(guild_id, user_id, quest.key, week, 1, quest.target, quest.reward):
                completed.append(quest.key)
        return completed

    async def record_daily_checkin(self, guild_id: int, user_id: int) -> list[str]:
        """Advance check-in quests once per database calendar date, atomically.

        The unique event row and both quest increments commit together. A retry
        after a successful daily wallet claim can recover a crash that happened
        before this method ran; subsequent retries cannot increment progress.
        """
        completed: list[str] = []
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchrow(
                    "INSERT INTO daily_checkin_events(guild_id,user_id,checkin_date) "
                    "VALUES($1,$2,CURRENT_DATE) ON CONFLICT DO NOTHING "
                    "RETURNING checkin_date",
                    guild_id, user_id)
                if inserted is None:
                    return completed
                day = str(inserted["checkin_date"])
                week = str(await conn.fetchval(
                    "SELECT to_char($1::date, 'IYYY-\"W\"IW')", inserted["checkin_date"]))
                if await self._advance_conn(conn, guild_id, user_id, "checkin", day, 1, 1,
                                             DAILY_CHECKIN_QUEST_REWARD):
                    completed.append("checkin")
                if await self._advance_conn(conn, guild_id, user_id, "checkin_5", week, 1, 5,
                                             WEEKLY_CHECKIN_QUEST_REWARD):
                    completed.append("checkin_5")
        return completed

    async def _period(self, kind: str) -> str:
        async with self.pool.acquire() as conn:
            if kind == "daily":
                return str(await conn.fetchval("SELECT CURRENT_DATE"))
            return str(await conn.fetchval("SELECT to_char(CURRENT_DATE, 'IYYY-\"W\"IW')"))

    async def overview(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT quest_key,period_key,progress,completed_at FROM quest_progress WHERE guild_id=$1 AND user_id=$2 ORDER BY period_key DESC LIMIT 20",
                guild_id, user_id)
        return [dict(r) for r in rows]
