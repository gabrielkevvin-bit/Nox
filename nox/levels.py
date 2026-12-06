"""XP and level calculations."""

def xp_to_next(level: int) -> int:
    if level < 0:
        raise ValueError("level cannot be negative")
    return 100 + level * 25

def total_xp_for(level: int) -> int:
    if level < 0:
        raise ValueError("level cannot be negative")
    return 100 * level + 25 * level * (level - 1) // 2

def level_from_xp(xp: int) -> int:
    if xp < 0:
        raise ValueError("xp cannot be negative")
    low, high = 0, 1
    while total_xp_for(high) <= xp:
        high *= 2
    while low + 1 < high:
        mid = (low + high) // 2
        if total_xp_for(mid) <= xp:
            low = mid
        else:
            high = mid
    return low

def progress(xp: int) -> tuple[int, int, int]:
    level = level_from_xp(xp)
    earned = xp - total_xp_for(level)
    return level, earned, xp_to_next(level)
