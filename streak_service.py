"""Database orchestration for pair and community streaks."""
from __future__ import annotations
from datetime import timedelta
from typing import Any
from .errors import RuleViolation
from .rules import COMMUNITY_MIN_MEMBERS, pair_streak_reward, community_streak_reward


class StreakService:
    def __init__(self, pool: Any, owner_id: int | None = None):
        self.pool = pool
        self.owner_id = owner_id

    def is_owner(self, user_id: int) -> bool:
        return self.owner_id is not None and user_id == self.owner_id

    async def _credit(self, conn: Any, guild_id: int, user_id: int, amount: int, operation_key: str, entry_type: str) -> bool:
        inserted = await conn.fetchrow(
            "INSERT INTO wallet_operations(guild_id,operation_key,operation_type,actor_id,subject_id,amount) "
            "VALUES($1,$2,$3,$4,NULL,$5) ON CONFLICT DO NOTHING RETURNING operation_key",
            guild_id, operation_key, entry_type, user_id, amount,
        )
        if inserted is None:
            return False
        await conn.execute(
            "INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, user_id)
        if not self.is_owner(user_id):
            await conn.execute("UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2", guild_id, user_id, amount)
            await conn.execute(
                "INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) "
                "VALUES($1,$2,NULL,$3,$4,$5)", guild_id, user_id, amount, entry_type, operation_key)
        return True

    async def pair_checkin(self, guild_id: int, user_id: int, partner_id: int) -> dict[str, int | bool]:
        if user_id == partner_id:
            raise RuleViolation("Choose another member for a pair streak.")
        low, high = sorted((user_id, partner_id))
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO pair_streaks(guild_id,user_low_id,user_high_id) VALUES($1,$2,$3) ON CONFLICT DO NOTHING",
                    guild_id, low, high)
                await conn.execute(
                    "INSERT INTO pair_streak_checkins(guild_id,user_low_id,user_high_id,user_id,checkin_date) "
                    "VALUES($1,$2,$3,$4,CURRENT_DATE) ON CONFLICT DO NOTHING",
                    guild_id, low, high, user_id)
                count = int(await conn.fetchval(
                    "SELECT COUNT(*) FROM pair_streak_checkins WHERE guild_id=$1 AND user_low_id=$2 AND user_high_id=$3 AND checkin_date=CURRENT_DATE",
                    guild_id, low, high))
                row = await conn.fetchrow(
                    "SELECT current_days,best_days,last_checkin FROM pair_streaks WHERE guild_id=$1 AND user_low_id=$2 AND user_high_id=$3 FOR UPDATE",
                    guild_id, low, high)
                current, best = int(row["current_days"]), int(row["best_days"])
                reward = 0
                if count >= 2 and row["last_checkin"] != await conn.fetchval("SELECT CURRENT_DATE"):
                    today = await conn.fetchval("SELECT CURRENT_DATE")
                    yesterday = today - timedelta(days=1)
                    current = current + 1 if row["last_checkin"] == yesterday else 1
                    best = max(best, current)
                    await conn.execute(
                        "UPDATE pair_streaks SET current_days=$4,best_days=$5,last_checkin=$6 WHERE guild_id=$1 AND user_low_id=$2 AND user_high_id=$3",
                        guild_id, low, high, current, best, today)
                    reward = pair_streak_reward(current)
                    if reward:
                        for member_id in (low, high):
                            await self._credit(conn, guild_id, member_id, reward,
                                               f"pair-streak:{low}:{high}:{today.isoformat()}:{current}:{member_id}",
                                               "pair_streak_reward")
                return {"current": current, "best": best, "both_checked_in": count >= 2, "reward": reward}

    async def community_checkin(self, guild_id: int, user_id: int) -> dict[str, int | bool]:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO community_streak_checkins(guild_id,user_id,checkin_date) VALUES($1,$2,CURRENT_DATE) ON CONFLICT DO NOTHING",
                    guild_id, user_id)
                count = int(await conn.fetchval(
                    "SELECT COUNT(*) FROM community_streak_checkins WHERE guild_id=$1 AND checkin_date=CURRENT_DATE",
                    guild_id))
                await conn.execute("INSERT INTO community_streaks(guild_id) VALUES($1) ON CONFLICT DO NOTHING", guild_id)
                row = await conn.fetchrow("SELECT current_days,best_days,last_checkin FROM community_streaks WHERE guild_id=$1 FOR UPDATE", guild_id)
                current, best = int(row["current_days"]), int(row["best_days"])
                today = await conn.fetchval("SELECT CURRENT_DATE")
                reward = 0
                completed_today = count >= COMMUNITY_MIN_MEMBERS and row["last_checkin"] != today
                if completed_today:
                    current = current + 1 if row["last_checkin"] == today - timedelta(days=1) else 1
                    best = max(best, current)
                    await conn.execute("UPDATE community_streaks SET current_days=$2,best_days=$3,last_checkin=$4 WHERE guild_id=$1", guild_id, current, best, today)
                    reward = community_streak_reward(current)
                    if reward:
                        participants = await conn.fetch(
                            "SELECT user_id FROM community_streak_checkins WHERE guild_id=$1 AND checkin_date=$2",
                            guild_id, today)
                        for participant in participants:
                            member_id = int(participant["user_id"])
                            await self._credit(conn, guild_id, member_id, reward,
                                               f"community-streak:{today.isoformat()}:{current}:{member_id}",
                                               "community_streak_reward")
                return {"current": current, "best": best, "checkins": count,
                        "threshold": COMMUNITY_MIN_MEMBERS, "completed_today": completed_today,
                        "reward": reward}
