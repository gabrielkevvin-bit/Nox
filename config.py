"""Validated environment configuration; secrets are excluded from repr/logging."""
from dataclasses import dataclass, field
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True, slots=True)
class Settings:
    discord_token: str = field(repr=False)
    database_url: str = field(repr=False)
    gemini_api_key: str | None = field(repr=False)
    gemini_model: str
    owner_id: int
    sync_guild_id: int | None
    log_level: str = "INFO"
    enable_message_content: bool = True
    timezone: str = "Asia/Jakarta"
    ai_cooldown_seconds: int = 15
    ai_max_input_chars: int = 1500
    deeptalk_idle_minutes: int = 30
    max_memories: int = 100
    initiative_min_idle_hours: int = 48
    initiative_min_gap_hours: int = 72
    initiative_start_hour: int = 9
    initiative_end_hour: int = 21

    @classmethod
    def from_env(cls) -> "Settings":
        def integer(name: str, default: int, minimum: int = 1) -> int:
            raw = os.getenv(name, "").strip()
            try:
                value = int(raw) if raw else default
            except ValueError as exc:
                raise RuntimeError(f"{name} must be an integer") from exc
            if value < minimum:
                raise RuntimeError(f"{name} must be at least {minimum}")
            return value

        token = os.getenv("DISCORD_TOKEN", "").strip()
        dsn = os.getenv("DATABASE_URL", "").strip()
        if not token:
            raise RuntimeError("DISCORD_TOKEN is required")
        if not dsn:
            raise RuntimeError("DATABASE_URL is required")
        raw_owner = os.getenv("NOX_OWNER_ID", "").strip()
        if not raw_owner:
            raise RuntimeError("NOX_OWNER_ID is required; NOX must never start without a configured Super Admin")
        try:
            owner = int(raw_owner)
            if owner <= 0:
                raise ValueError
        except ValueError as exc:
            raise RuntimeError("NOX_OWNER_ID must be a positive Discord user ID") from exc

        raw_sync_guild = os.getenv("NOX_TEST_GUILD_ID", "").strip()
        try:
            sync_guild = int(raw_sync_guild) if raw_sync_guild else None
            if sync_guild is not None and sync_guild <= 0:
                raise ValueError
        except ValueError as exc:
            raise RuntimeError("NOX_TEST_GUILD_ID must be a positive Discord server ID") from exc

        timezone_name = os.getenv("TIMEZONE", "Asia/Jakarta").strip() or "Asia/Jakarta"
        try:
            ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise RuntimeError("TIMEZONE must be a valid IANA timezone") from exc

        start_hour = integer("INITIATIVE_START_HOUR", 9, 0)
        end_hour = integer("INITIATIVE_END_HOUR", 21, 1)
        if start_hour > 23 or end_hour > 24 or start_hour >= end_hour:
            raise RuntimeError("Initiative hours must satisfy 0 <= START < END <= 24")

        content_intent = os.getenv("ENABLE_MESSAGE_CONTENT", "true").strip().lower()
        return cls(
            discord_token=token,
            database_url=dsn,
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip() or None,
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite",
            owner_id=owner,
            sync_guild_id=sync_guild,
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            enable_message_content=content_intent in {"1", "true", "yes", "y", "on"},
            timezone=timezone_name,
            ai_cooldown_seconds=integer("AI_COOLDOWN_SECONDS", 15),
            ai_max_input_chars=integer("AI_MAX_INPUT_CHARS", 1500),
            deeptalk_idle_minutes=integer("DEEPTALK_IDLE_MINUTES", 30),
            max_memories=integer("MAX_MEMORIES", 100),
            initiative_min_idle_hours=integer("INITIATIVE_MIN_IDLE_HOURS", 48, 0),
            initiative_min_gap_hours=integer("INITIATIVE_MIN_GAP_HOURS", 72, 0),
            initiative_start_hour=start_hour,
            initiative_end_hour=end_hour,
        )
