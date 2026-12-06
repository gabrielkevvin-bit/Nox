"""Daily and community streak rules."""
from dataclasses import dataclass
from datetime import date, timedelta
from .rules import (DAILY_BASE_REWARD, DAILY_PER_LEVEL_REWARD, DAILY_STREAK_BONUS_PER_DAY, DAILY_STREAK_BONUS_CAP_DAYS)

MILESTONES = (3, 7, 14, 30, 60, 100)

@dataclass(frozen=True, slots=True)
class StreakUpdate:
    current: int
    best: int
    checked_in_today: bool
    reward_eligible: bool

def checkin(last_checkin: date | None, current: int, best: int, today: date) -> StreakUpdate:
    if last_checkin == today:
        return StreakUpdate(current, best, True, False)
    next_streak = current + 1 if last_checkin == today - timedelta(days=1) else 1
    return StreakUpdate(next_streak, max(best, next_streak), True, True)

def milestone_reached(previous: int, current: int) -> tuple[int, ...]:
    reached = [m for m in MILESTONES if previous < m <= current]
    if current > 100:
        reached.extend(m for m in range(200, current + 1, 100) if previous < m)
    return tuple(reached)

def daily_bonus(streak: int, level: int = 0) -> int:
    """Daily claim scales modestly with level and consecutive check-ins."""
    if streak < 1 or level < 0:
        raise ValueError("streak must be positive and level cannot be negative")
    level_bonus = level * DAILY_PER_LEVEL_REWARD
    streak_bonus = min(streak - 1, DAILY_STREAK_BONUS_CAP_DAYS) * DAILY_STREAK_BONUS_PER_DAY
    return DAILY_BASE_REWARD + level_bonus + streak_bonus
