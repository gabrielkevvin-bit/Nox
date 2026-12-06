"""Small shared helpers for chat and time formatting."""
from __future__ import annotations
from datetime import timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo


def chunks(text: str, size: int = 1900):
    text = text.strip() or "…"
    for index in range(0, len(text), size):
        yield text[index:index + size]


def load_tz(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except Exception:
        return timezone(timedelta(hours=7))


def part_of_day(hour: int) -> str:
    if 4 <= hour < 11: return "pagi"
    if 11 <= hour < 15: return "siang"
    if 15 <= hour < 18: return "sore"
    return "malam"


def bar(value: float, width: int = 5) -> str:
    filled = round(max(0.0, min(1.0, value)) * width)
    return "▰" * filled + "▱" * (width - filled)
