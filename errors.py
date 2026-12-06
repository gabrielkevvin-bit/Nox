"""Domain exceptions safe to show to users."""

class UserError(Exception):
    """A validated, user-facing error."""

class InsufficientFunds(UserError):
    """Raised when a wallet cannot cover a debit."""

class RuleViolation(UserError):
    """Raised when an action violates a game or community rule."""
