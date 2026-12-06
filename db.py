"""PostgreSQL pool lifecycle and safe schema application."""
from pathlib import Path
import asyncpg

class Database:
    def __init__(self, dsn: str, timezone: str = "Asia/Jakarta"):
        self.dsn = dsn
        self.timezone = timezone
        self.pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        if self.pool is None:
            self.pool = await asyncpg.create_pool(
                self.dsn, min_size=1, max_size=5, command_timeout=30,
                ssl="require", statement_cache_size=0,
                server_settings={"timezone": self.timezone},
            )

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    async def apply_schema(self) -> None:
        if self.pool is None:
            raise RuntimeError("database is not connected")
        sql = (Path(__file__).resolve().parent.parent / "database" / "schema.sql").read_text()
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(sql)
