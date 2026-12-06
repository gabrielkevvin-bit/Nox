"""Escrowed member-to-member trades with atomic acceptance and cancellation."""
from __future__ import annotations
from typing import Any
from .errors import RuleViolation
from .items import get_item
from .rules import MAX_PENDING_TRADES, MAX_TRADES_PER_PAIR_PER_DAY, MAX_TRADE_PAIRS_PER_DAY, TRADE_EXPIRY_MINUTES


def should_credit_trade_recipient(recipient_id: int, owner_id: int | None) -> bool:
    """Owner recipients have virtual unlimited NC; every other recipient is credited."""
    return owner_id is None or recipient_id != owner_id


def validate_trade_payload(item_key: str | None, quantity: int, coins: int) -> tuple[str | None, int, int]:
    if item_key:
        try:
            get_item(item_key)
        except ValueError as exc:
            raise RuleViolation("Unknown item key. Check /shop.") from exc
        item = get_item(item_key)
        if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 100:
            raise RuleViolation("Trade item quantity must be between 1 and 100.")
        if not item.stackable and quantity != 1:
            raise RuleViolation("This non-stackable item can only be traded one at a time.")
    elif quantity != 0:
        raise RuleViolation("Set item quantity to 0 when no item is selected.")
    if isinstance(coins, bool) or not isinstance(coins, int) or coins < 0:
        raise RuleViolation("Trade NC amount cannot be negative.")
    if not item_key and coins == 0:
        raise RuleViolation("Each side of a trade must offer an item or Noir Coins.")
    return item_key, quantity, coins


class TradeService:
    def __init__(self, pool: Any, owner_id: int | None = None):
        self.pool, self.owner_id = pool, owner_id

    def is_owner(self, user_id: int) -> bool:
        return self.owner_id is not None and user_id == self.owner_id

    async def create(self, guild_id: int, proposer_id: int, recipient_id: int,
                     give_item: str | None, give_qty: int, give_coins: int,
                     want_item: str | None, want_qty: int, want_coins: int) -> int:
        give_item, give_qty, give_coins = validate_trade_payload(give_item, give_qty, give_coins)
        want_item, want_qty, want_coins = validate_trade_payload(want_item, want_qty, want_coins)
        if proposer_id == recipient_id:
            raise RuleViolation("You cannot trade with yourself.")
        if give_item:
            get_item(give_item)
        if want_item:
            get_item(want_item)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                pending = await conn.fetchval(
                    "SELECT COUNT(*) FROM trade_offers WHERE guild_id=$1 AND proposer_id=$2 AND status='pending' AND expires_at>NOW()",
                    guild_id, proposer_id)
                if int(pending or 0) >= MAX_PENDING_TRADES:
                    raise RuleViolation(f"You can have at most {MAX_PENDING_TRADES} pending trade offers.")
                pair_count = await conn.fetchval(
                    "SELECT COUNT(*) FROM trade_offers WHERE guild_id=$1 AND created_at::date=CURRENT_DATE AND "
                    "((proposer_id=$2 AND recipient_id=$3) OR (proposer_id=$3 AND recipient_id=$2))",
                    guild_id, proposer_id, recipient_id)
                if int(pair_count or 0) >= MAX_TRADES_PER_PAIR_PER_DAY:
                    raise RuleViolation("Trade limit for this member pair reached today.")
                pair_count = await conn.fetchval(
                    "SELECT COUNT(DISTINCT recipient_id) FROM trade_offers WHERE guild_id=$1 AND proposer_id=$2 AND created_at::date=CURRENT_DATE",
                    guild_id, proposer_id)
                if int(pair_count or 0) >= MAX_TRADE_PAIRS_PER_DAY:
                    raise RuleViolation("You have reached today's unique trade-partner limit.")
                await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, proposer_id)
                member = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2 FOR UPDATE", guild_id, proposer_id)
                if not self.is_owner(proposer_id) and int(member["coins"]) < give_coins:
                    raise RuleViolation("You do not have enough NC to escrow this offer.")
                if give_item:
                    inv = await conn.fetchrow("SELECT quantity FROM inventory WHERE guild_id=$1 AND user_id=$2 AND item_key=$3 FOR UPDATE", guild_id, proposer_id, give_item)
                    if inv is None or int(inv["quantity"]) < give_qty:
                        raise RuleViolation("You do not have enough items to offer.")
                    await conn.execute("UPDATE inventory SET quantity=quantity-$4 WHERE guild_id=$1 AND user_id=$2 AND item_key=$3", guild_id, proposer_id, give_item, give_qty)
                if give_coins and not self.is_owner(proposer_id):
                    await conn.execute("UPDATE members SET coins=coins-$3 WHERE guild_id=$1 AND user_id=$2", guild_id, proposer_id, give_coins)
                row = await conn.fetchrow(
                    """INSERT INTO trade_offers(guild_id,proposer_id,recipient_id,give_item_key,give_item_qty,give_coins,
                       want_item_key,want_item_qty,want_coins,expires_at)
                       VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,NOW()+($10::int * INTERVAL '1 minute')) RETURNING id""",
                    guild_id, proposer_id, recipient_id, give_item, give_qty, give_coins,
                    want_item, want_qty, want_coins, TRADE_EXPIRY_MINUTES)
                return int(row["id"])

    async def resolve(self, guild_id: int, trade_id: int, actor_id: int, accept: bool) -> str:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                offer = await conn.fetchrow("SELECT * FROM trade_offers WHERE guild_id=$1 AND id=$2 FOR UPDATE", guild_id, trade_id)
                if offer is None or offer["status"] != "pending":
                    raise RuleViolation("This trade is no longer pending.")
                proposer, recipient = int(offer["proposer_id"]), int(offer["recipient_id"])
                if accept and actor_id != recipient:
                    raise RuleViolation("Only the recipient can accept this trade.")
                if not accept and actor_id not in {proposer, recipient}:
                    raise RuleViolation("Only a participant can cancel or reject this trade.")
                if accept:
                    expired = await conn.fetchval("SELECT expires_at<=NOW() FROM trade_offers WHERE id=$1", trade_id)
                    if expired:
                        await self._refund(conn, guild_id, offer)
                        await conn.execute("UPDATE trade_offers SET status='expired',resolved_at=NOW() WHERE id=$1", trade_id)
                        return "expired"
                    for uid in sorted((proposer, recipient)):
                        await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, uid)
                    rows = await conn.fetch("SELECT user_id,coins FROM members WHERE guild_id=$1 AND user_id=ANY($2::bigint[]) ORDER BY user_id FOR UPDATE", guild_id, [proposer, recipient])
                    balances = {int(r["user_id"]): int(r["coins"]) for r in rows}
                    want_coins = int(offer["want_coins"])
                    if not self.is_owner(recipient) and balances[recipient] < want_coins:
                        raise RuleViolation("You no longer have enough NC to accept this trade.")
                    give_coins = int(offer["give_coins"])
                    if offer["want_item_key"]:
                        inv = await conn.fetchrow("SELECT quantity FROM inventory WHERE guild_id=$1 AND user_id=$2 AND item_key=$3 FOR UPDATE", guild_id, recipient, offer["want_item_key"])
                        if inv is None or int(inv["quantity"]) < int(offer["want_item_qty"]):
                            raise RuleViolation("You no longer have enough items to accept this trade.")
                        await conn.execute("UPDATE inventory SET quantity=quantity-$4 WHERE guild_id=$1 AND user_id=$2 AND item_key=$3", guild_id, recipient, offer["want_item_key"], offer["want_item_qty"])
                    if want_coins and not self.is_owner(recipient):
                        await conn.execute("UPDATE members SET coins=coins-$3 WHERE guild_id=$1 AND user_id=$2", guild_id, recipient, want_coins)
                    # The Super Admin's offer is funded by the unlimited owner balance,
                    # not by a stored wallet debit; the recipient must still receive it.
                    if give_coins and should_credit_trade_recipient(recipient, self.owner_id):
                        await conn.execute("UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2", guild_id, recipient, give_coins)
                    if want_coins and not self.is_owner(proposer):
                        await conn.execute("UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2", guild_id, proposer, want_coins)
                    if offer["give_item_key"]:
                        await conn.execute("INSERT INTO inventory(guild_id,user_id,item_key,quantity) VALUES($1,$2,$3,$4) ON CONFLICT(guild_id,user_id,item_key) DO UPDATE SET quantity=inventory.quantity+EXCLUDED.quantity", guild_id, recipient, offer["give_item_key"], offer["give_item_qty"])
                    if offer["want_item_key"]:
                        await conn.execute("INSERT INTO inventory(guild_id,user_id,item_key,quantity) VALUES($1,$2,$3,$4) ON CONFLICT(guild_id,user_id,item_key) DO UPDATE SET quantity=inventory.quantity+EXCLUDED.quantity", guild_id, proposer, offer["want_item_key"], offer["want_item_qty"])
                    ledger_rows = []
                    if give_coins:
                        ledger_rows.extend([
                            (guild_id, proposer, recipient, give_coins, "trade_out", f"trade:{trade_id}:give"),
                            (guild_id, proposer, recipient, give_coins, "trade_in", f"trade:{trade_id}:give"),
                        ])
                    if want_coins:
                        ledger_rows.extend([
                            (guild_id, recipient, proposer, want_coins, "trade_out", f"trade:{trade_id}:want"),
                            (guild_id, recipient, proposer, want_coins, "trade_in", f"trade:{trade_id}:want"),
                        ])
                    if ledger_rows:
                        await conn.executemany(
                            "INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) VALUES($1,$2,$3,$4,$5,$6)",
                            ledger_rows)
                    await conn.execute("UPDATE trade_offers SET status='accepted',resolved_at=NOW() WHERE id=$1", trade_id)
                    return "accepted"
                await self._refund(conn, guild_id, offer)
                status = "cancelled" if actor_id == proposer else "rejected"
                await conn.execute("UPDATE trade_offers SET status=$2,resolved_at=NOW() WHERE id=$1", trade_id, status)
                return status

    async def _refund(self, conn: Any, guild_id: int, offer: Any) -> None:
        proposer = int(offer["proposer_id"])
        if offer["give_item_key"]:
            await conn.execute("INSERT INTO inventory(guild_id,user_id,item_key,quantity) VALUES($1,$2,$3,$4) ON CONFLICT(guild_id,user_id,item_key) DO UPDATE SET quantity=inventory.quantity+EXCLUDED.quantity", guild_id, proposer, offer["give_item_key"], offer["give_item_qty"])
        coins = int(offer["give_coins"])
        if coins and not self.is_owner(proposer):
            await conn.execute("UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2", guild_id, proposer, coins)

    async def expire_pending(self, guild_id: int) -> int:
        count = 0
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                rows = await conn.fetch("SELECT * FROM trade_offers WHERE guild_id=$1 AND status='pending' AND expires_at<=NOW() FOR UPDATE", guild_id)
                for offer in rows:
                    await self._refund(conn, guild_id, offer)
                    await conn.execute("UPDATE trade_offers SET status='expired',resolved_at=NOW() WHERE id=$1", offer["id"])
                    count += 1
        return count
