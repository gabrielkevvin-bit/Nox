"""Deterministic game math; secure randomness should be supplied by the service layer."""
from secrets import randbelow
from .errors import RuleViolation
from .rules import MIN_BET

def validate_bet(bet: int) -> int:
    if isinstance(bet, bool) or not isinstance(bet, int) or bet < MIN_BET:
        raise RuleViolation(f"Bet must be at least {MIN_BET} NC; the maximum is your available Wallet balance.")
    return bet

def coinflip(bet: int, choice: str, roll: int | None = None) -> tuple[bool, int]:
    validate_bet(bet)
    choice = choice.lower()
    if choice not in {"heads", "tails"}:
        raise RuleViolation("Choose heads or tails.")
    result = roll if roll is not None else randbelow(2)
    if result not in (0, 1):
        raise ValueError("roll must be 0 or 1")
    won = (result == 0 and choice == "heads") or (result == 1 and choice == "tails")
    return won, bet if won else -bet

def slots(bet: int, reels: tuple[str, str, str] | None = None) -> tuple[tuple[str, ...], int]:
    validate_bet(bet)
    symbols = ("cherry", "lemon", "bell", "star", "diamond")
    result = reels or tuple(symbols[randbelow(len(symbols))] for _ in range(3))
    if len(result) != 3 or any(s not in symbols for s in result):
        raise ValueError("invalid reels")
    if result[0] == result[1] == result[2]:
        multiplier = {"cherry": 3, "lemon": 4, "bell": 6, "star": 10, "diamond": 20}[result[0]]
        return result, bet * multiplier - bet
    if len(set(result)) == 2:
        # A pair returns half the stake (gross), so the net result is a loss
        # of the unreturned half rather than a profit.
        returned = bet // 2
        return result, returned - bet
    return result, -bet


def validate_daily_loss_limit(limit: int, already_lost: int, net_delta: int) -> None:
    """Enforce an optional daily net-loss ceiling; zero means disabled."""
    if limit < 0 or already_lost < 0:
        raise ValueError("loss limit and prior losses cannot be negative")
    additional_loss = max(0, -net_delta)
    if limit and already_lost + additional_loss > limit:
        raise RuleViolation(
            f"Daily game-loss limit reached ({already_lost:,}/{limit:,} NC). Try again tomorrow."
        )

def validate_payout(game: str, stake: int, net_delta: int) -> int:
    """Validate a game's net wallet change, not merely a generic maximum payout."""
    validate_bet(stake)
    if game == "coinflip":
        allowed = {-stake, stake}
    elif game == "slots":
        allowed = set()  # Slots may return a range of integer net payouts.
        if -stake <= net_delta <= stake * 19:
            return net_delta
    elif game == "blackjack":
        allowed = {-stake, 0, stake, stake * 3 // 2}
    else:
        raise RuleViolation("Unknown game.")
    if net_delta not in allowed:
        raise RuleViolation("Invalid game payout.")
    return net_delta


# Blackjack uses an 11-point ace that is reduced to 1 when necessary.
BLACKJACK_DECK = tuple(
    (rank, suit)
    for suit in ("♠", "♥", "♦", "♣")
    for rank in ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
)

def hand_value(hand: tuple[tuple[str, str], ...] | list[tuple[str, str]]) -> int:
    total = 0
    aces = 0
    for rank, _suit in hand:
        if rank == "A":
            total += 11
            aces += 1
        elif rank in {"K", "Q", "J"}:
            total += 10
        else:
            total += int(rank)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total

def blackjack_result(player: tuple[tuple[str, str], ...], dealer: tuple[tuple[str, str], ...]) -> str:
    """Return player_win, dealer_win, push, or blackjack (natural player 21)."""
    p, d = hand_value(player), hand_value(dealer)
    natural = len(player) == 2 and p == 21
    dealer_natural = len(dealer) == 2 and d == 21
    if natural and not dealer_natural:
        return "blackjack"
    if dealer_natural and not natural:
        return "dealer_win"
    if p > 21:
        return "dealer_win"
    if d > 21 or p > d:
        return "player_win"
    if p < d:
        return "dealer_win"
    return "push"
