"""Centralized NOX authority checks."""


def is_super_admin(user_id: int, owner_id: int) -> bool:
    """Return true only for the single configured NOX Super Admin."""
    return int(user_id) == int(owner_id)


def can_resolve_moderation_request(user_id: int, owner_id: int) -> bool:
    """Moderation approval authority is never inherited from Discord roles."""
    return is_super_admin(user_id, owner_id)


def can_moderate(user_id: int, owner_id: int, nox_moderator: bool, discord_permission: bool) -> bool:
    """Moderation access may come from the owner, NOX roster, or Discord permission."""
    return is_super_admin(user_id, owner_id) or bool(nox_moderator) or bool(discord_permission)
