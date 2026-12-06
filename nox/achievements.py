"""Random activity outcomes. Numeric tuning lives in rules.py."""
from dataclasses import dataclass
from secrets import SystemRandom
from .rules import (
    WORK_MIN_REWARD, WORK_MAX_REWARD, ROB_SUCCESS_PERCENT,
    ROB_STEAL_MIN_PERCENT, ROB_STEAL_MAX_PERCENT,
    CRIME_SUCCESS_PERCENT, CRIME_REWARD_MIN, CRIME_REWARD_MAX,
    CRIME_FINE_MIN, CRIME_FINE_MAX,
)

_rng = SystemRandom()

MINING_DROPS = (
    ("coal", 45),
    ("copper_ore", 30),
    ("iron_ore", 15),
    ("gold_ore", 8),
    ("diamond", 2),
)

@dataclass(frozen=True, slots=True)
class ActivityOutcome:
    success: bool
    delta: int
    item_key: str | None = None


def roll_mining_drop(roll: int | None = None) -> str:
    value = _rng.randrange(100) if roll is None else roll
    if not 0 <= value < 100:
        raise ValueError("roll must be between 0 and 99")
    cursor = 0
    for item_key, weight in MINING_DROPS:
        cursor += weight
        if value < cursor:
            return item_key
    raise AssertionError("Mining drop weights must total 100")


def roll_work_reward(value: int | None = None) -> int:
    return _rng.randint(WORK_MIN_REWARD, WORK_MAX_REWARD) if value is None else value


def roll_rob(target_wallet: int, success_roll: int | None = None,
             percent_roll: int | None = None, fine_roll: int | None = None) -> ActivityOutcome:
    success_value = _rng.randrange(100) if success_roll is None else success_roll
    if not 0 <= success_value < 100:
        raise ValueError("success_roll must be between 0 and 99")
    if success_value < ROB_SUCCESS_PERCENT:
        percent = _rng.randint(ROB_STEAL_MIN_PERCENT, ROB_STEAL_MAX_PERCENT) if percent_roll is None else percent_roll
        if not ROB_STEAL_MIN_PERCENT <= percent <= ROB_STEAL_MAX_PERCENT:
            raise ValueError("percent_roll outside configured range")
        stolen = max(1, target_wallet * percent // 100)
        return ActivityOutcome(True, stolen)
    fine = _rng.randint(CRIME_FINE_MIN, CRIME_FINE_MAX) if fine_roll is None else fine_roll
    if not CRIME_FINE_MIN <= fine <= CRIME_FINE_MAX:
        raise ValueError("fine_roll outside configured range")
    return ActivityOutcome(False, -fine)


def roll_crime(success_roll: int | None = None, reward_roll: int | None = None,
               fine_roll: int | None = None) -> ActivityOutcome:
    success_value = _rng.randrange(100) if success_roll is None else success_roll
    if not 0 <= success_value < 100:
        raise ValueError("success_roll must be between 0 and 99")
    if success_value < CRIME_SUCCESS_PERCENT:
        reward = _rng.randint(CRIME_REWARD_MIN, CRIME_REWARD_MAX) if reward_roll is None else reward_roll
        if not CRIME_REWARD_MIN <= reward <= CRIME_REWARD_MAX:
            raise ValueError("reward_roll outside configured range")
        return ActivityOutcome(True, reward)
    fine = _rng.randint(CRIME_FINE_MIN, CRIME_FINE_MAX) if fine_roll is None else fine_roll
    if not CRIME_FINE_MIN <= fine <= CRIME_FINE_MAX:
        raise ValueError("fine_roll outside configured range")
    return ActivityOutcome(False, -fine)
