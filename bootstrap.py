"""NOX V2 Bootstrap Generator

This script creates the NOX V2 foundation files in the repository working directory.
Run it once to set up the project structure, then delete or keep as needed.
"""

from pathlib import Path

ROOT = Path(".")


def _write(path: Path, content: str) -> None:
    """Write content to a file, creating parent directories as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _bootstrap() -> None:
    # ── requirements.txt ──────────────────────────────────────────────
    _write(
        ROOT / "requirements.txt",
        'discord.py>=2.4.0,>=2.4.0,\nasyncpg>=0.29.0\npython-dotenv>=1.0.0\naiohttp>=3.9.0\ngoogle-genai>=0.1.0',
    )

    # ── .gitignore ────────────────────────────────────────────────────
    _write(
        ROOT / ".gitignore",
        """venv/
__pycache__/
.env
*.pyc
.pytest_cache/
""",
    )

    # ── config.py ─────────────────────────────────────────────────────
    _write(
        ROOT / "config.py",
        '''"""Application configuration loaded from environment variables."""

import os

# ── Required ────────────────────────────────────────────────────────
DISCORD_TOKEN: str = os.environ["DISCORD_TOKEN"]
DATABASE_URL: str = os.environ["DATABASE_URL"]

# ── Optional ────────────────────────────────────────────────────────
GEMINI_API_KEY: str | None = os.environ.get("GEMINI_API_KEY")

# ── Defaults ────────────────────────────────────────────────────────
NOX_OWNER_ID: int = int(os.environ.get("NOX_OWNER_ID", "1330872292632432641"))
''',
    )

    # ── main.py ───────────────────────────────────────────────────────
    _write(
        ROOT / "main.py",
        '''"""Async Discord bot entry point for NOX V2."""

import asyncio

import discord
import asyncpg
from discord.app_commands import Command

import config


class Bot(discord.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        super().__init__(intents=intents)
        self._pool: asyncpg.Pool | None = None

    async def setup_hook(self) -> None:
        self._pool = await asyncpg.create_pool(
            dsn=config.DATABASE_URL,
            ssl="require",
        )
        self.tree.add_command(Command(
            name="test",
            description="Test slash command",
            callback=lambda interaction: interaction.response.send_message("OK"),
        ))

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
        await super().close()


def main() -> None:
    bot = Bot()
    try:
        bot.run(config.DISCORD_TOKEN)
    except KeyError as exc:
        print(f"Missing environment variable: {exc}")
        raise


if __name__ == "__main__":
    main()
''',
    )

    # ── database/schema.sql ───────────────────────────────────────────
    _write(
        ROOT / "database/schema.sql",
        '''-- Idempotent schema for NOX V2
-- No DROP / TRUNCATE statements.

CREATE TABLE IF NOT EXISTS guild_configs (
    guild_id      BIGINT       PRIMARY KEY,
    prefix        VARCHAR(10)  DEFAULT '!',
    enabled       BOOLEAN      DEFAULT TRUE,
    log_channel_id BIGINT
);

CREATE TABLE IF NOT EXISTS members (
    member_id   BIGINT       PRIMARY KEY,
    guild_id    BIGINT       NOT NULL,
    username    VARCHAR(100),
    xp          BIGINT       DEFAULT 0,
    level       INTEGER      DEFAULT 0,
    joined_at   TIMESTAMPTZ  DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS economy_ledger (
    id          BIGSERIAL    PRIMARY KEY,
    member_id   BIGINT       NOT NULL,
    amount      BIGINT       NOT NULL,
    category    VARCHAR(50),
    created_at  TIMESTAMPTZ  DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS inventory_items (
    id          BIGSERIAL    PRIMARY KEY,
    member_id   BIGINT       NOT NULL,
    item_name   VARCHAR(100) NOT NULL,
    quantity    INTEGER      DEFAULT 1,
    created_at  TIMESTAMPTZ  DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS achievements (
    id          BIGSERIAL    PRIMARY KEY,
    name        VARCHAR(100) NOT NULL UNIQUE,
    description TEXT
);

CREATE TABLE IF NOT EXISTS member_achievements (
    member_id   BIGINT       NOT NULL,
    achievement_id BIGINT    NOT NULL,
    unlocked_at TIMESTAMPTZ  DEFAULT NOW(),
    PRIMARY KEY (member_id, achievement_id)
);

CREATE TABLE IF NOT EXISTS fire_streaks (
    member_id   BIGINT       PRIMARY KEY,
    streak      INTEGER      DEFAULT 0,
    updated_at  TIMESTAMPTZ  DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id          BIGSERIAL    PRIMARY KEY,
    guild_id    BIGINT,
    user_id     BIGINT,
    action      VARCHAR(100),
    details     JSONB,
    created_at  TIMESTAMPTZ  DEFAULT NOW()
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_members_guild_id ON members(guild_id);
CREATE INDEX IF NOT EXISTS idx_economy_member_id ON economy_ledger(member_id);
CREATE INDEX IF NOT EXISTS idx_inventory_member_id ON inventory_items(member_id);
''',
    )

    # ── database/connection.py ────────────────────────────────────────
    _write(
        ROOT / "database/connection.py",
        '''"""Async pg pool helpers for NOX V2."""

import asyncpg


_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    """Return the singleton connection pool."""
    global _pool
    if _pool is None:
        raise RuntimeError("Pool not initialised. Call create_pool() first.")
    return _pool


async def create_pool(dsn: str, **kwargs) -> None:
    global _pool
    _pool = await asyncpg.create_pool(dsn=dsn, **kwargs)


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
''',
    )

    # ── database/init_db.py ───────────────────────────────────────────
    _write(
        ROOT / "database/init_db.py",
        '''"""Apply database/schema.sql only when run explicitly.

Usage:
    python -m database.init_db
"""

import asyncio
import pathlib

import asyncpg
import dotenv


async def _apply() -> None:
    dotenv.load_dotenv()
    dsn = dotenv.dotenv_values()["DATABASE_URL"]  # type: ignore[index]

    schema = (pathlib.Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")

    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(schema)
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(_apply())
''',
    )

    # ── database/__init__.py ──────────────────────────────────────────
    _write(ROOT / "database" / "__init__.py", '')

    # ── cogs/core.py ──────────────────────────────────────────────────
    _write(
        ROOT / "cogs" / "core.py",
        '''"""Core cog for NOX V2."""

import discord
from discord.app_commands import command


class Core(discord.Cog):
    def __init__(self, bot: discord.Bot) -> None:
        self.bot = bot

    @command(name="nox", description="Show NOX V2 status")
    async def nox_status(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message("NOX V2 is online.")


def setup(bot: discord.Bot) -> None:
    bot.add_cog(Core(bot))
''',
    )

    # ── cogs/__init__.py ──────────────────────────────────────────────
    _write(ROOT / "cogs" / "__init__.py", '')

    # ── utils/__init__.py ─────────────────────────────────────────────
    _write(ROOT / "utils" / "__init__.py", '')

    # ── utils/logger.py ───────────────────────────────────────────────
    _write(
        ROOT / "utils" / "logger.py",
        '''"""Logging utilities for NOX V2."""

import logging
import sys


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter(
            "[%(asctime)s] %(levelname)-8s %(name)s: %(message)s"
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger
''',
    )

    # ── utils/permissions.py ──────────────────────────────────────────
    _write(
        ROOT / "utils" / "permissions.py",
        '''"""Permission utilities for NOX V2."""

import config
import discord


def is_owner(user: discord.User) -> bool:
    return user.id == config.NOX_OWNER_ID


def is_admin(member: discord.Member) -> bool:
    return is_owner(member) or member.guild_permissions.administrator
''',
    )

    # ── utils/validators.py ───────────────────────────────────────────
    _write(
        ROOT / "utils" / "validators.py",
        '''"""Input-validation helpers for NOX V2."""


def non_negative_int(value: int) -> int:
    if value  0:
        raise ValueError("Value must be a positive integer.")
    return value


def valid_guild_id(value: int) -> int:
    if value  0 or value  999999999999999999:
        raise ValueError("Invalid guild ID.")
    return value
''',
    )

    # ── .devcontainer/devcontainer.json ───────────────────────────────
    _write(
        ROOT / ".devcontainer" / "devcontainer.json",
        '''{
    "name": "NOX V2",
    "image": "mcr.microsoft.com/devcontainers/python:3.12",
    "features": {
        "ghcr.io/devcontainers/features/github-cli:1": {}
    },
    "postCreateCommand": "pip install -r requirements.txt",
    "customizations": {
        "vscode": {
            "extensions": [
                "ms-python.python",
                "ms-python.vscode-pylance"
            ]
        }
    }
}
''',
    )

    # ── README.md ─────────────────────────────────────────────────────
    _write(
        ROOT / "README.md",
        '''# NOX V2

A Discord bot built with discord.py.

## Setup

1. **Clone the repository** and open it in a Codespace or local environment.
2. **Create a virtual environment** (recommended):

   ```bash
   python -m venv venv
   source venv/bin/activate  # Windows: venv\\Scripts\\activate
   pip install -r requirements.txt
   ```

3. **Set environment variables** (see `.env.example` for reference):

   | Variable          | Required | Description                     |
   |-------------------|----------|---------------------------------|
   | `DISCORD_TOKEN`   | Yes      | Bot token from Discord Portal   |
   | `DATABASE_URL`    | Yes      | PostgreSQL connection string    |
   | `GEMINI_API_KEY`  | No       | Google Gemini API key           |
   | `NOX_OWNER_ID`    | No       | Owner user ID (default 1330872292632432641) |

4. **Initialise the database**:

   ```bash
   python -m database.init_db
   ```

5. **Run the bot**:

   ```bash
   python main.py
   ```

## Directory Structure

```
.
├── cogs/          # Discord bot cogs
├── database/      # Schema, connection helpers, initialisation
├── utils/         # Logging, permissions, validators
├── config.py      # Environment-variable loader
├── main.py        # Bot entry point
├── requirements.txt
└── .gitignore
```
''',
    )

    # ── Summary ───────────────────────────────────────────────────────
    created = [
        "requirements.txt",
        ".gitignore",
        "config.py",
        "main.py",
        "database/schema.sql",
        "database/connection.py",
        "database/init_db.py",
        "database/__init__.py",
        "cogs/core.py",
        "cogs/__init__.py",
        "utils/__init__.py",
        "utils/logger.py",
        "utils/permissions.py",
        "utils/validators.py",
        ".devcontainer/devcontainer.json",
        "README.md",
    ]
    print(f"NOX V2 bootstrap complete — {len(created)} file(s) created:")
    for f in created:
        print(f"  ✓ {f}")


if __name__ == "__main__":
    _bootstrap()
