"""Container health probe: verifies PostgreSQL connectivity without logging secrets."""
from __future__ import annotations
import asyncio
import os
import sys
import asyncpg


async def check() -> bool:
    dsn = os.getenv("DATABASE_URL", "").strip()
    if not dsn:
        return False
    conn = None
    try:
        conn = await asyncpg.connect(dsn, timeout=5, ssl="require", statement_cache_size=0)
        return await conn.fetchval("SELECT 1") == 1
    except Exception:
        return False
    finally:
        if conn is not None:
            await conn.close()


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(check()) else 1)
