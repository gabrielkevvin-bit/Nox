"""Achievement catalogue and milestone evaluation."""
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class Achievement:
    key: str
    title: str
    description: str

ACHIEVEMENTS = (
    Achievement("first_step", "First Step", "Reach level 1"),
    Achievement("social_butterfly", "Social Butterfly", "Reach level 10"),
    Achievement("fire_7", "Kindled", "Maintain a 7-day Fire Streak"),
    Achievement("fire_30", "Unfading Flame", "Maintain a 30-day Fire Streak"),
    Achievement("fire_100", "One Hundred Suns", "Maintain a 100-day Fire Streak"),
)

def level_achievements(level: int) -> tuple[str, ...]:
    return tuple(key for threshold, key in ((1, "first_step"), (10, "social_butterfly")) if level >= threshold)


def streak_achievement_key(days: int) -> str | None:
    """Stable achievement key for fixed and 100-day Fire Streak milestones."""
    if days in {3, 7, 14, 30, 60, 100} or (days > 100 and days % 100 == 0):
        return f"fire_{days}"
    return None
