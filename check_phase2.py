"""Credentialed Phase 2 integration smoke test. Uses a synthetic user and cleans it up.
Run after setting DATABASE_URL; GEMINI_API_KEY is optional.
"""
from __future__ import annotations
import asyncio
import os
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
from nox.ai import AIError, GeminiAssistant
from nox.ai_store import AIStore
from nox.db import Database
from nox.memory_logic import parse_extraction

TEST_USER = 900000000000000001
results: list[bool] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    results.append(bool(condition))
    print(("PASS" if condition else "FAIL"), name, detail)


async def cleanup(store: AIStore, db: Database) -> None:
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM personal_memories WHERE user_id=$1", TEST_USER)
            await conn.execute("DELETE FROM deeptalk_sessions WHERE user_id=$1", TEST_USER)
            await conn.execute("DELETE FROM ai_user_profiles WHERE user_id=$1", TEST_USER)
            await conn.execute("DELETE FROM ai_usage WHERE user_id=$1", TEST_USER)


async def main() -> int:
    load_dotenv()
    dsn = os.getenv("DATABASE_URL", "").strip()
    if not dsn:
        print("FAIL DATABASE_URL is required in .env")
        return 1
    db = Database(dsn)
    try:
        await db.connect()
        await db.apply_schema()
        store = AIStore(db)
        await cleanup(store, db)

        app_tables = [
            "achievements", "ai_conversations", "ai_memories", "ai_usage", "ai_user_profiles",
            "audit_events", "coin_ledger", "community_streak_checkins", "community_streaks",
            "deeptalk_messages", "deeptalk_sessions", "economy_cooldowns", "guild_configs",
            "inventory", "market_listings", "member_achievements", "member_titles", "members",
            "moderation_cases", "moderation_requests", "nox_moderators", "pair_streak_checkins",
            "pair_streaks", "personal_memories", "quest_progress", "season_xp", "seasons",
            "streaks", "trade_offers", "verification_sessions", "wallet_operations",
        ]
        rls = await db.pool.fetchval(
            "SELECT COUNT(*)=$1 AND bool_and(rowsecurity) FROM pg_tables "
            "WHERE schemaname='public' AND tablename=ANY($2::text[])",
            len(app_tables), app_tables,
        )
        check("RLS enabled on critical tables", bool(rls))

        profile = await store.ensure_profile(TEST_USER, "NOX integration test")
        check("Profile creation", profile is not None and int(profile["samples"]) == 0)
        await store.set_flag(TEST_USER, "initiative_enabled", False)
        await store.set_flag(TEST_USER, "auto_memory", True)

        first = await store.add_memory(TEST_USER, "Suka main Valorant", cap=1)
        duplicate = await store.add_memory(TEST_USER, "suka MAIN valorant", cap=1)
        full = await store.add_memory(TEST_USER, "Punya kucing bernama Miko", cap=1)
        check("Memory insert and case-insensitive duplicate", (first, duplicate) == ("ok", "duplicate"))
        check("Memory cap", full == "full")
        rows = await store.list_memories(TEST_USER)
        check("Memory read", len(rows) == 1 and rows[0]["content"] == "Suka main Valorant")
        check("Cannot delete another user's memory", not await store.delete_memory(TEST_USER + 1, int(rows[0]["id"])))
        check("Memory delete ownership", await store.delete_memory(TEST_USER, int(rows[0]["id"])))

        session_id = await store.create_session(TEST_USER, 111, None, "integration", "user")
        duplicate_session = await store.create_session(TEST_USER, 222, None, None, "user")
        check("One active DeepTalk session per user", session_id is not None and duplicate_session is None)
        await store.add_dt_message(session_id, "user", "Halo NOX", is_user=True)
        await store.add_dt_message(session_id, "model", "Halo, ada yang ingin dibahas?", is_user=False)
        history = await store.dt_history(session_id, 20)
        check("DeepTalk transcript persistence", history == [
            ("user", "Halo NOX"), ("model", "Halo, ada yang ingin dibahas?")])
        check("Active session recoverable", TEST_USER in {int(row["user_id"]) for row in await store.active_sessions()})
        idle = await store.idle_sessions(timedelta(seconds=0), 50)
        check("Idle session detection", any(int(row["id"]) == session_id for row in idle))
        await store.end_session(session_id, "Tes ringkasan")
        check("Transcript deleted on session end", await store.dt_history(session_id) == [])
        check("Summary retained", await store.recent_summaries(TEST_USER, 1) == ["Tes ringkasan"])
        second_session = await store.create_session(TEST_USER, 111, None, None, "user")
        check("Can start a new session after ending the previous one", second_session is not None)
        await store.end_session(second_session, None)
        await store.add_memory(TEST_USER, "Fakta sementara", cap=100)
        cleared = await store.clear_private_data(TEST_USER)
        check("Clear removes memories and summaries", cleared == 1 and await store.recent_summaries(TEST_USER) == [])

        await db.pool.execute("UPDATE ai_user_profiles SET last_interaction_at=NOW() WHERE user_id=$1", TEST_USER)
        candidates = await store.initiative_candidates(timedelta(0), timedelta(0), 50)
        check("Initiative opt-in default off", TEST_USER not in {int(row["user_id"]) for row in candidates})

        key = os.getenv("GEMINI_API_KEY", "").strip()
        if key:
            try:
                ai = GeminiAssistant(key, os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
                raw = await ai.ask('Return only this JSON object: {"summary":"ok","memories":[]}',
                                   system="Output valid JSON only.", json_mode=True, temperature=0.2)
                summary, memories = parse_extraction(raw)
                check("Gemini JSON mode", summary == "ok" and memories == [])
            except AIError as exc:
                check("Gemini API request", False, str(exc))
        else:
            check("Gemini API request", True, "SKIPPED — GEMINI_API_KEY is optional")

        await cleanup(store, db)
    except Exception as exc:
        check("Database integration", False, type(exc).__name__)
    finally:
        if db.pool is not None:
            try:
                await cleanup(AIStore(db), db)
            except Exception:
                print("WARN: integration-test cleanup could not complete")
        await db.close()

    print(f"\nRESULT: {'PASS' if all(results) else 'FAIL'} ({sum(results)}/{len(results)})")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
