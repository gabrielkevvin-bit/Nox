"""Pure wallet rules. Persistence and transaction boundaries live in repositories."""
from dataclasses import dataclass
from .errors import InsufficientFunds, RuleViolation

@dataclass(frozen=True, slots=True)
class Transfer:
    sender_id: int
    recipient_id: int
    amount: int
    fee: int = 0

def validate_amount(amount: int) -> int:
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
        raise RuleViolation("Amount must be at least 1 NC.")
    return amount

def make_transfer(sender_id: int, recipient_id: int, amount: int, sender_balance: int,
                  recipient_balance: int) -> Transfer:
    validate_amount(amount)
    if sender_id == recipient_id:
        raise RuleViolation("You cannot transfer NC to yourself.")
    if sender_balance < amount:
        raise InsufficientFunds("Your Noir Coins balance is insufficient.")
    return Transfer(sender_id, recipient_id, amount, 0)
