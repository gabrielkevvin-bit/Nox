"""Quest definitions and deterministic season helpers."""
from dataclasses import dataclass
from datetime import date
import hashlib
from .rules import DAILY_CHAT_QUEST_REWARD, DAILY_CHECKIN_QUEST_REWARD, WEEKLY_CHAT_QUEST_REWARD, WEEKLY_CHECKIN_QUEST_REWARD

@dataclass(frozen=True, slots=True)
class Quest:
    key: str
    description: str
    target: int
    reward: int
    period: str

DAILY_QUESTS = (
    Quest("chat_20", "Send 20 eligible messages", 20, DAILY_CHAT_QUEST_REWARD, "daily"),
    Quest("checkin", "Complete a daily check-in", 1, DAILY_CHECKIN_QUEST_REWARD, "daily"),
)
WEEKLY_QUESTS = (
    Quest("chat_150", "Send 150 eligible messages", 150, WEEKLY_CHAT_QUEST_REWARD, "weekly"),
    Quest("checkin_5", "Check in on 5 different days", 5, WEEKLY_CHECKIN_QUEST_REWARD, "weekly"),
)

def season_key(day: date) -> str:
    iso = day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"

def deterministic_pick(pool: tuple[Quest, ...], user_id: int, period_key: str, count: int) -> tuple[Quest, ...]:
    if count < 0 or count > len(pool):
        raise ValueError("invalid quest count")
    seed = f"{user_id}:{period_key}".encode()
    return tuple(sorted(pool, key=lambda q: hashlib.sha256(seed + q.key.encode()).digest())[:count])
