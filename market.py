"""Escrow-backed per-server marketplace rules and PostgreSQL service."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from .errors import RuleViolation
from .rules import MARKET_FEE_PERCENT, MAX_ACTIVE_LISTINGS, LISTING_DURATION_DAYS
from .items import get_item


@dataclass(frozen=True, slots=True)
class Listing:
    listing_id: int
    seller_id: int
    item_key: str
    quantity: int
    unit_price: int
    total_price: int
    expires_at: Any


def validate_listing(item_key: str, quantity: int, unit_price: int) -> tuple[int, int]:
    try:
        get_item(item_key)
    except ValueError as exc:
        raise RuleViolation("Unknown item key. Check /shop.") from exc
    item = get_item(item_key)
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 100:
        raise RuleViolation("Quantity must be between 1 and 100.")
    if not item.stackable and quantity != 1:
        raise RuleViolation("This item is non-stackable and can only be listed one at a time.")
    if isinstance(unit_price, bool) or not isinstance(unit_price, int) or unit_price < 1:
        raise RuleViolation("Unit price must be a positive whole number of NC.")
    return quantity, unit_price


def market_fee(total: int) -> int:
    if total < 1:
        raise RuleViolation("Listing total must be positive.")
    return total * MARKET_FEE_PERCENT // 100


class MarketService:
    def __init__(self, pool: Any, owner_id: int | None = None):
        self.pool = pool
        self.owner_id = owner_id

    def is_owner(self, user_id: int) -> bool:
        return self.owner_id is not None and user_id == self.owner_id

    async def create_listing(self, guild_id: int, seller_id: int, item_key: str,
                             quantity: int, unit_price: int) -> Listing:
        quantity, unit_price = validate_listing(item_key, quantity, unit_price)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                active = await conn.fetchval(
                    "SELECT COUNT(*) FROM market_listings WHERE guild_id=$1 AND seller_id=$2 AND status='active' AND expires_at>NOW()",
                    guild_id, seller_id,
                )
                if int(active or 0) >= MAX_ACTIVE_LISTINGS:
                    raise RuleViolation(f"You can have at most {MAX_ACTIVE_LISTINGS} active listings.")
                inv = await conn.fetchrow(
                    "SELECT quantity FROM inventory WHERE guild_id=$1 AND user_id=$2 AND item_key=$3 FOR UPDATE",
                    guild_id, seller_id, item_key,
                )
                if inv is None or int(inv["quantity"]) < quantity:
                    raise RuleViolation("You do not have enough of this item.")
                await conn.execute(
                    "UPDATE inventory SET quantity=quantity-$4 WHERE guild_id=$1 AND user_id=$2 AND item_key=$3",
                    guild_id, seller_id, item_key, quantity,
                )
                row = await conn.fetchrow(
                    """INSERT INTO market_listings
                       (guild_id,seller_id,item_key,quantity,unit_price,expires_at,status)
                       VALUES ($1,$2,$3,$4,$5,NOW()+($6::int * INTERVAL '1 day'),'active')
                       RETURNING id,expires_at""",
                    guild_id, seller_id, item_key, quantity, unit_price, LISTING_DURATION_DAYS,
                )
                return Listing(int(row["id"]), seller_id, item_key, quantity,
                               unit_price, quantity * unit_price, row["expires_at"])

    async def active_listings(self, guild_id: int, limit: int = 20) -> list[dict[str, Any]]:
        await self.return_expired(guild_id)
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id,seller_id,item_key,quantity,unit_price,expires_at
                   FROM market_listings WHERE guild_id=$1 AND status='active' AND expires_at>NOW()
                   ORDER BY created_at DESC LIMIT $2""", guild_id, min(max(limit, 1), 50),
            )
        return [dict(row) for row in rows]

    async def buy_listing(self, guild_id: int, buyer_id: int, listing_id: int) -> dict[str, int | str]:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                listing = await conn.fetchrow(
                    """SELECT * FROM market_listings WHERE guild_id=$1 AND id=$2
                       AND status='active' AND expires_at>NOW() FOR UPDATE""",
                    guild_id, listing_id,
                )
                if listing is None:
                    raise RuleViolation("This listing is no longer available.")
                seller_id = int(listing["seller_id"])
                if buyer_id == seller_id:
                    raise RuleViolation("You cannot buy your own listing.")
                total = int(listing["quantity"]) * int(listing["unit_price"])
                fee = market_fee(total)
                seller_credit = total - fee
                for uid in sorted((buyer_id, seller_id)):
                    await conn.execute(
                        "INSERT INTO members (guild_id,user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
                        guild_id, uid,
                    )
                rows = await conn.fetch(
                    "SELECT user_id,coins FROM members WHERE guild_id=$1 AND user_id=ANY($2::bigint[]) ORDER BY user_id FOR UPDATE",
                    guild_id, [buyer_id, seller_id],
                )
                balances = {int(r["user_id"]): int(r["coins"]) for r in rows}
                if balances[buyer_id] < total and not self.is_owner(buyer_id):
                    raise RuleViolation("Your Noir Coins Wallet balance is insufficient.")
                if not self.is_owner(buyer_id):
                    await conn.execute(
                        "UPDATE members SET coins=coins-$3 WHERE guild_id=$1 AND user_id=$2",
                        guild_id, buyer_id, total,
                    )
                if not self.is_owner(seller_id):
                    await conn.execute(
                        "UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2",
                        guild_id, seller_id, seller_credit,
                    )
                await conn.execute(
                    """INSERT INTO inventory(guild_id,user_id,item_key,quantity) VALUES($1,$2,$3,$4)
                       ON CONFLICT(guild_id,user_id,item_key) DO UPDATE SET quantity=inventory.quantity+EXCLUDED.quantity""",
                    guild_id, buyer_id, listing["item_key"], listing["quantity"],
                )
                await conn.execute(
                    "UPDATE market_listings SET status='sold',buyer_id=$3,sold_at=NOW() WHERE guild_id=$1 AND id=$2",
                    guild_id, listing_id, buyer_id,
                )
                await conn.executemany(
                    """INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference)
                       VALUES($1,$2,$3,$4,$5,$6)""",
                    [
                        (guild_id, buyer_id, seller_id, total, "market_purchase", f"market:{listing_id}"),
                        (guild_id, seller_id, buyer_id, seller_credit, "market_sale", f"market:{listing_id}"),
                        (guild_id, seller_id, buyer_id, fee, "market_fee", f"market:{listing_id}"),
                    ],
                )
                return {"item_key": str(listing["item_key"]), "quantity": int(listing["quantity"]),
                        "total": total, "fee": fee, "seller_credit": seller_credit,
                        "buyer_balance": balances[buyer_id] if self.is_owner(buyer_id) else balances[buyer_id] - total,
                        "seller_balance": balances[seller_id] if self.is_owner(seller_id) else balances[seller_id] + seller_credit}

    async def cancel_listing(self, guild_id: int, seller_id: int, listing_id: int) -> bool:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """UPDATE market_listings SET status='cancelled'
                       WHERE guild_id=$1 AND id=$2 AND seller_id=$3 AND status='active'
                       RETURNING item_key,quantity""",
                    guild_id, listing_id, seller_id,
                )
                if row is None:
                    return False
                await conn.execute(
                    """INSERT INTO inventory(guild_id,user_id,item_key,quantity) VALUES($1,$2,$3,$4)
                       ON CONFLICT(guild_id,user_id,item_key) DO UPDATE SET quantity=inventory.quantity+EXCLUDED.quantity""",
                    guild_id, seller_id, row["item_key"], row["quantity"],
                )
                return True
    async def return_expired(self, guild_id: int) -> int:
        """Return expired escrow items to sellers; safe to run repeatedly."""
        returned = 0
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                rows = await conn.fetch(
                    """UPDATE market_listings SET status='expired'
                       WHERE guild_id=$1 AND status='active' AND expires_at<=NOW()
                       RETURNING seller_id,item_key,quantity""", guild_id,
                )
                for row in rows:
                    await conn.execute(
                        """INSERT INTO inventory(guild_id,user_id,item_key,quantity) VALUES($1,$2,$3,$4)
                           ON CONFLICT(guild_id,user_id,item_key) DO UPDATE SET quantity=inventory.quantity+EXCLUDED.quantity""",
                        guild_id, row["seller_id"], row["item_key"], row["quantity"],
                    )
                    returned += 1
        return returned

