"""Central rules and tunable economy limits."""
XP_MIN, XP_MAX, XP_COOLDOWN_SECONDS = 15, 25, 60
# Progression economy: all rewards and limits are centralized here.
LEVEL_UP_BASE_REWARD = 50
LEVEL_UP_PER_LEVEL_REWARD = 10
DAILY_BASE_REWARD = 100
DAILY_PER_LEVEL_REWARD = 5
DAILY_STREAK_BONUS_PER_DAY = 10
DAILY_STREAK_BONUS_CAP_DAYS = 7

# A player's daily game-loss ceiling grows with their NOX level.
GAME_LOSS_BASE_LIMIT = 250
GAME_LOSS_PER_LEVEL_LIMIT = 75

FIRE_STREAK_MILESTONE_REWARDS = {3: 50, 7: 100, 14: 200, 30: 500, 60: 1_000, 100: 2_000}
FIRE_STREAK_EVERY_100_REWARD = 1_000
SEASON_RANK_REWARDS = {1: 3_000, 2: 2_000, 3: 1_000}
SEASON_RANK_REWARD_DEFAULT = 250  # ranks 4–10
DAILY_CHAT_QUEST_REWARD = 40
DAILY_CHECKIN_QUEST_REWARD = 30
WEEKLY_CHAT_QUEST_REWARD = 250
WEEKLY_CHECKIN_QUEST_REWARD = 200
PAIR_STREAK_MILESTONE_REWARDS = {7: 100, 30: 500, 100: 1_500}
COMMUNITY_STREAK_MILESTONE_REWARDS = {7: 75, 30: 300, 100: 1_000}
SOCIAL_STREAK_EVERY_100_REWARD = 500
COMMUNITY_MIN_MEMBERS = 5
MIN_BET = 1
GAME_COOLDOWN_SECONDS = 4
MARKET_FEE_PERCENT = 5
MAX_ACTIVE_LISTINGS = 10
LISTING_DURATION_DAYS = 7
TRADE_EXPIRY_MINUTES = 10
MAX_PENDING_TRADES = 5
MAX_TRADES_PER_PAIR_PER_DAY = 5
MAX_TRADE_PAIRS_PER_DAY = 5

# Provisional activity tuning; centralized so the owner can adjust without rewriting services.
WORK_MIN_REWARD, WORK_MAX_REWARD = 50, 150
WORK_COOLDOWN_SECONDS = 3600
MINING_COOLDOWN_SECONDS = 600
ROB_COOLDOWN_SECONDS = 3600
ROB_SUCCESS_PERCENT = 45
ROB_MIN_TARGET_WALLET = 100
ROB_STEAL_MIN_PERCENT, ROB_STEAL_MAX_PERCENT = 10, 25
ACTIVITY_DAILY_EARN_LIMIT = 5_000
CRIME_COOLDOWN_SECONDS = 10_800
CRIME_SUCCESS_PERCENT = 40
CRIME_REWARD_MIN, CRIME_REWARD_MAX = 100, 300
CRIME_FINE_MIN, CRIME_FINE_MAX = 25, 100


def level_up_reward(old_level: int, new_level: int) -> int:
    """Sum rewards for every newly reached level (handles multi-level XP gains)."""
    if old_level < 0 or new_level < old_level:
        raise ValueError("invalid level range")
    return sum(LEVEL_UP_BASE_REWARD + LEVEL_UP_PER_LEVEL_REWARD * level
               for level in range(old_level + 1, new_level + 1))


def game_loss_limit(level: int) -> int:
    if level < 0:
        raise ValueError("level cannot be negative")
    return GAME_LOSS_BASE_LIMIT + GAME_LOSS_PER_LEVEL_LIMIT * level


def fire_streak_reward(milestone: int) -> int:
    if milestone in FIRE_STREAK_MILESTONE_REWARDS:
        return FIRE_STREAK_MILESTONE_REWARDS[milestone]
    if milestone > 100 and milestone % 100 == 0:
        return FIRE_STREAK_MILESTONE_REWARDS[100] + ((milestone // 100) - 1) * FIRE_STREAK_EVERY_100_REWARD
    return 0


def season_rank_reward(rank: int) -> int:
    if rank < 1 or rank > 10:
        return 0
    return SEASON_RANK_REWARDS.get(rank, SEASON_RANK_REWARD_DEFAULT)


def _social_streak_reward(days: int, milestones: dict[int, int]) -> int:
    if days in milestones:
        return milestones[days]
    if days > 100 and days % 100 == 0:
        return milestones[100] + ((days // 100) - 1) * SOCIAL_STREAK_EVERY_100_REWARD
    return 0


def pair_streak_reward(days: int) -> int:
    return _social_streak_reward(days, PAIR_STREAK_MILESTONE_REWARDS)


def community_streak_reward(days: int) -> int:
    return _social_streak_reward(days, COMMUNITY_STREAK_MILESTONE_REWARDS)
