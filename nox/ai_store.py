"""Persistent adaptive profile, private memory, DeepTalk sessions and initiative state."""
from __future__ import annotations
from datetime import timedelta
from typing import Any

from .adaptive import Profile


class AIStore:
    def __init__(self, database: Any):
        self.database = database

    @property
    def pool(self):
        if self.database.pool is None:
            raise RuntimeError("Database is not connected")
        return self.database.pool

    async def ensure_profile(self, user_id: int, username: str):
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO ai_user_profiles(user_id,username) VALUES($1,$2) "
                    "ON CONFLICT(user_id) DO UPDATE SET username=EXCLUDED.username,updated_at=NOW()",
                    user_id, username[:100],
                )
                return await conn.fetchrow("SELECT * FROM ai_user_profiles WHERE user_id=$1", user_id)

    async def get_profile(self, user_id: int):
        return await self.pool.fetchrow("SELECT * FROM ai_user_profiles WHERE user_id=$1", user_id)

    async def save_style(self, user_id: int, profile: Profile) -> None:
        await self.pool.execute(
            "UPDATE ai_user_profiles SET formality=$2,verbosity=$3,humor=$4,emoji=$5,samples=$6,updated_at=NOW() WHERE user_id=$1",
            user_id, profile.formality, profile.verbosity, profile.humor, profile.emoji, profile.samples,
        )

    async def reset_style(self, user_id: int) -> None:
        await self.save_style(user_id, Profile())

    async def touch_interaction(self, user_id: int) -> None:
        await self.pool.execute("UPDATE ai_user_profiles SET last_interaction_at=NOW() WHERE user_id=$1", user_id)

    async def set_flag(self, user_id: int, flag: str, value: bool) -> None:
        if flag not in {"auto_memory", "initiative_enabled"}:
            raise ValueError("Unsupported AI profile flag")
        await self.pool.execute(f"UPDATE ai_user_profiles SET {flag}=$2,updated_at=NOW() WHERE user_id=$1", user_id, value)

    async def list_memories(self, user_id: int, limit: int = 100) -> list[dict]:
        rows = await self.pool.fetch(
            "SELECT id,content,category,importance,created_at,last_used_at FROM personal_memories "
            "WHERE user_id=$1 ORDER BY importance DESC,created_at DESC LIMIT $2", user_id, limit,
        )
        return [dict(row) for row in rows]

    async def add_memory(self, user_id: int, content: str, *, category: str = "fact",
                         importance: int = 3, source: str = "manual", cap: int = 100) -> str:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", user_id)
                count = int(await conn.fetchval("SELECT COUNT(*) FROM personal_memories WHERE user_id=$1", user_id))
                if count >= cap:
                    duplicate = await conn.fetchval(
                        "SELECT EXISTS(SELECT 1 FROM personal_memories WHERE user_id=$1 AND LOWER(content)=LOWER($2))",
                        user_id, content,
                    )
                    if not duplicate:
                        return "full"
                row = await conn.fetchrow(
                    "INSERT INTO personal_memories(user_id,content,category,importance,source) "
                    "VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING RETURNING id",
                    user_id, content[:300], category, max(1, min(5, int(importance))), source,
                )
                return "ok" if row else "duplicate"

    async def delete_memory(self, user_id: int, memory_id: int) -> bool:
        status = await self.pool.execute(
            "DELETE FROM personal_memories WHERE user_id=$1 AND id=$2", user_id, memory_id,
        )
        return status.endswith("1")

    async def delete_memory_by_prefix(self, user_id: int, prefix: str) -> bool:
        status = await self.pool.execute(
            "DELETE FROM personal_memories WHERE user_id=$1 AND LEFT(LOWER(content),LENGTH($2))=LOWER($2)",
            user_id, prefix.strip()[:100] + ":",
        )
        return status.endswith("1")

    async def mark_used(self, ids: list[int]) -> None:
        if ids:
            await self.pool.execute("UPDATE personal_memories SET last_used_at=NOW() WHERE id=ANY($1::bigint[])", ids)

    async def recent_summaries(self, user_id: int, limit: int = 2) -> list[str]:
        rows = await self.pool.fetch(
            "SELECT summary FROM deeptalk_sessions WHERE user_id=$1 AND ended_at IS NOT NULL "
            "AND summary IS NOT NULL ORDER BY ended_at DESC LIMIT $2", user_id, limit,
        )
        return [str(row["summary"]) for row in rows]

    async def clear_private_data(self, user_id: int) -> int:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                result = await conn.execute("DELETE FROM personal_memories WHERE user_id=$1", user_id)
                await conn.execute("DELETE FROM deeptalk_sessions WHERE user_id=$1", user_id)
                await conn.execute("DELETE FROM ai_conversations WHERE user_id=$1", user_id)
                await conn.execute("DELETE FROM ai_memories WHERE user_id=$1", user_id)
                await conn.execute("DELETE FROM ai_usage WHERE user_id=$1", user_id)
                await conn.execute(
                    "UPDATE ai_user_profiles SET initiative_enabled=FALSE,last_interaction_at=NULL,"
                    "last_initiative_at=NULL,updated_at=NOW() WHERE user_id=$1", user_id,
                )
        return int(result.split()[-1])

    async def active_sessions(self):
        return await self.pool.fetch(
            "SELECT id,user_id,channel_id,guild_id,origin FROM deeptalk_sessions WHERE ended_at IS NULL"
        )

    async def create_session(self, user_id: int, channel_id: int, guild_id: int | None,
                             topic: str | None, origin: str) -> int | None:
        return await self.pool.fetchval(
            "INSERT INTO deeptalk_sessions(user_id,channel_id,guild_id,topic,origin) "
            "VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING RETURNING id",
            user_id, channel_id, guild_id, (topic or "")[:200] or None, origin,
        )

    async def get_session(self, session_id: int):
        return await self.pool.fetchrow("SELECT * FROM deeptalk_sessions WHERE id=$1", session_id)

    async def add_dt_message(self, session_id: int, role: str, content: str, *, is_user: bool) -> None:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO deeptalk_messages(session_id,role,content) VALUES($1,$2,$3)",
                    session_id, role, content[:6000],
                )
                await conn.execute(
                    "UPDATE deeptalk_sessions SET last_active_at=NOW(),turn_count=turn_count+$2 WHERE id=$1 AND ended_at IS NULL",
                    session_id, 1 if is_user else 0,
                )

    async def dt_history(self, session_id: int, limit: int = 20) -> list[tuple[str, str]]:
        rows = await self.pool.fetch(
            "SELECT role,content FROM (SELECT id,role,content FROM deeptalk_messages "
            "WHERE session_id=$1 ORDER BY id DESC LIMIT $2) recent ORDER BY id",
            session_id, limit,
        )
        return [(str(row["role"]), str(row["content"])) for row in rows]

    async def end_session(self, session_id: int, summary: str | None) -> bool:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                result = await conn.execute(
                    "UPDATE deeptalk_sessions SET ended_at=NOW(),summary=$2 WHERE id=$1 AND ended_at IS NULL",
                    session_id, summary[:600] if summary else None,
                )
                if result.endswith("1"):
                    await conn.execute("DELETE FROM deeptalk_messages WHERE session_id=$1", session_id)
        return result.endswith("1")

    async def is_session_idle(self, session_id: int, idle: timedelta) -> bool:
        return bool(await self.pool.fetchval(
            "SELECT EXISTS(SELECT 1 FROM deeptalk_sessions WHERE id=$1 AND ended_at IS NULL "
            "AND last_active_at<NOW()-$2::interval)", session_id, idle,
        ))

    async def idle_sessions(self, idle: timedelta, limit: int = 5):
        return await self.pool.fetch(
            "SELECT id,user_id,channel_id FROM deeptalk_sessions WHERE ended_at IS NULL "
            "AND last_active_at<NOW()-$1::interval ORDER BY last_active_at LIMIT $2", idle, limit,
        )

    async def initiative_candidates(self, idle: timedelta, gap: timedelta, limit: int = 2):
        return await self.pool.fetch(
            "SELECT p.user_id FROM ai_user_profiles p WHERE p.initiative_enabled "
            "AND p.last_interaction_at IS NOT NULL AND p.last_interaction_at<NOW()-$1::interval "
            "AND (p.last_initiative_at IS NULL OR (p.last_initiative_at<NOW()-$2::interval "
            "AND p.last_initiative_at<p.last_interaction_at)) "
            "AND NOT EXISTS(SELECT 1 FROM deeptalk_sessions s WHERE s.user_id=p.user_id AND s.ended_at IS NULL) "
            "AND (EXISTS(SELECT 1 FROM personal_memories m WHERE m.user_id=p.user_id) "
            "OR EXISTS(SELECT 1 FROM deeptalk_sessions s2 WHERE s2.user_id=p.user_id AND s2.summary IS NOT NULL)) "
            "ORDER BY p.last_interaction_at ASC LIMIT $3", idle, gap, limit,
        )

    async def mark_initiative(self, user_id: int) -> None:
        await self.pool.execute("UPDATE ai_user_profiles SET last_initiative_at=NOW() WHERE user_id=$1", user_id)

    async def log_ai(self, user_id: int, model: str, prompt_chars: int, response_chars: int,
                     ok: bool, latency_ms: int) -> None:
        try:
            await self.pool.execute(
                "INSERT INTO ai_usage(user_id,model,prompt_chars,response_chars,ok,latency_ms) "
                "VALUES($1,$2,$3,$4,$5,$6)", user_id, model, prompt_chars, response_chars, ok, latency_ms,
            )
        except Exception:
            import logging
            logging.getLogger("nox.ai").exception("Could not persist AI usage metric")


def profile_from_row(row: Any) -> Profile:
    return Profile(float(row["formality"]), float(row["verbosity"]), float(row["humor"]),
                   float(row["emoji"]), int(row["samples"]))
