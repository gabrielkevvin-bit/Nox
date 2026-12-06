"""NOX V2 entry point."""
import asyncio
import logging
from dotenv import load_dotenv
from nox.config import Settings
from nox.bot import build_bot

async def run() -> None:
    load_dotenv()
    settings = Settings.from_env()
    logging.basicConfig(level=getattr(logging, settings.log_level, logging.INFO))
    bot = build_bot(settings)
    async with bot:
        await bot.start(settings.discord_token)

if __name__ == "__main__":
    asyncio.run(run())
