"""Moderation primitives: hierarchy and rolling rate limits."""
from collections import deque
from hashlib import sha256
from dataclasses import dataclass
from time import monotonic
from .errors import RuleViolation

@dataclass(frozen=True, slots=True)
class RoleRank:
    actor_top_position: int
    target_top_position: int
    bot_top_position: int
    actor_is_owner: bool = False

def validate_hierarchy(rank: RoleRank) -> None:
    # The NOX Super Admin bypasses Discord actor-role hierarchy, never the bot's.
    if not rank.actor_is_owner and rank.target_top_position >= rank.actor_top_position:
        raise RuleViolation("You cannot moderate a member with an equal or higher role.")
    if rank.target_top_position >= rank.bot_top_position:
        raise RuleViolation("NOX's highest role must be above the target member.")

class RateWindow:
    def __init__(self, limit: int, window_seconds: float):
        if limit < 1 or window_seconds <= 0:
            raise ValueError("invalid rate window")
        self.limit, self.window = limit, window_seconds
        self.events: dict[int, deque[float]] = {}

    def allow(self, key: int, now: float | None = None) -> bool:
        stamp = monotonic() if now is None else now
        queue = self.events.setdefault(key, deque())
        while queue and stamp - queue[0] >= self.window:
            queue.popleft()
        if len(queue) >= self.limit:
            return False
        queue.append(stamp)
        return True

    def cleanup(self, now: float | None = None) -> int:
        """Drop inactive user buckets to keep long-running bot memory bounded."""
        stamp = monotonic() if now is None else now
        stale = []
        for key, queue in self.events.items():
            while queue and stamp - queue[0] >= self.window:
                queue.popleft()
            if not queue:
                stale.append(key)
        for key in stale:
            self.events.pop(key, None)
        return len(stale)


class ContentGuard:
    """Small in-memory detector for repeated messages and mention floods."""
    def __init__(self, repeat_limit: int = 4, window_seconds: float = 15.0, mention_limit: int = 5):
        if repeat_limit < 2 or window_seconds <= 0 or mention_limit < 2:
            raise ValueError("invalid content guard settings")
        self.repeat_limit = repeat_limit
        self.window = window_seconds
        self.mention_limit = mention_limit
        self.events: dict[int, deque[tuple[float, str]]] = {}

    def inspect(self, key: int, content: str, mention_count: int = 0, now: float | None = None) -> str | None:
        stamp = monotonic() if now is None else now
        if mention_count >= self.mention_limit:
            return "mention_flood"
        normalized = " ".join(content.casefold().split())
        if not normalized:
            return None
        digest = sha256(normalized.encode("utf-8", "ignore")).hexdigest()
        queue = self.events.setdefault(key, deque())
        while queue and stamp - queue[0][0] >= self.window:
            queue.popleft()
        queue.append((stamp, digest))
        repeated = sum(1 for _, value in queue if value == digest)
        return "repeated_message" if repeated >= self.repeat_limit else None

    def cleanup(self, now: float | None = None) -> int:
        stamp = monotonic() if now is None else now
        stale = []
        for key, queue in self.events.items():
            while queue and stamp - queue[0][0] >= self.window:
                queue.popleft()
            if not queue:
                stale.append(key)
        for key in stale:
            self.events.pop(key, None)
        return len(stale)
