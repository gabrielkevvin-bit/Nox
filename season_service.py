"""Season lifecycle and idempotent leaderboard payouts."""
from __future__ import annotations
from typing import Any

from .rules import season_rank_reward


class SeasonService:
    def __init__(self, pool: Any, owner_id: int | None = None):
        self.pool = pool
        self.owner_id = owner_id

    def is_owner(self, user_id: int) -> bool:
        return self.owner_id is not None and user_id == self.owner_id

    async def end_active(self, guild_id: int, *, expired_only: bool = False) -> dict[str, Any] | None:
        """Close one active season and pay its top ten in the same transaction."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                where = "guild_id=$1 AND status='active'"
                if expired_only:
                    where += " AND ends_at<=NOW()"
                row = await conn.fetchrow(
                    f"UPDATE seasons SET status='ended',ended_at=NOW() WHERE {where} "
                    "RETURNING id,name",
                    guild_id,
                )
                if row is None:
                    return None

                if self.owner_id is None:
                    leaderboard = await conn.fetch(
                        "SELECT user_id,xp FROM season_xp WHERE guild_id=$1 AND season_id=$2 AND xp>0 "
                        "ORDER BY xp DESC,user_id ASC LIMIT 10",
                        guild_id, row["id"],
                    )
                else:
                    leaderboard = await conn.fetch(
                        "SELECT user_id,xp FROM season_xp WHERE guild_id=$1 AND season_id=$2 AND xp>0 AND user_id<>$3 "
                        "ORDER BY xp DESC,user_id ASC LIMIT 10",
                        guild_id, row["id"], self.owner_id,
                    )
                payouts: list[dict[str, int]] = []
                for rank, result in enumerate(leaderboard, 1):
                    user_id = int(result["user_id"])
                    reward = season_rank_reward(rank)
                    if reward <= 0:
                        continue
                    operation_key = f"season:{int(row['id'])}:rank:{user_id}"
                    inserted = await conn.fetchrow(
                        "INSERT INTO wallet_operations(guild_id,operation_key,operation_type,actor_id,subject_id,amount) "
                        "VALUES($1,$2,'season_reward',$3,NULL,$4) ON CONFLICT DO NOTHING RETURNING operation_key",
                        guild_id, operation_key, user_id, reward,
                    )
                    if inserted is None:
                        continue
                    await conn.execute(
                        "INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING",
                        guild_id, user_id,
                    )
                    if not self.is_owner(user_id):
                        await conn.execute(
                            "UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2",
                            guild_id, user_id, reward,
                        )
                        await conn.execute(
                            "INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) "
                            "VALUES($1,$2,NULL,$3,'season_reward',$4)",
                            guild_id, user_id, reward, operation_key,
                        )
                    payouts.append({"rank": rank, "user_id": user_id, "reward": reward})

                return {"id": int(row["id"]), "name": str(row["name"]), "payouts": payouts}
