"""Transactional wallet operations backed by PostgreSQL/asyncpg.

All economy writes update balances and append ledger entries in one transaction.
Transfer requests are idempotent when callers supply a stable operation key.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from .economy import make_transfer, validate_amount
from .games import validate_payout, validate_daily_loss_limit
from .errors import RuleViolation
from .streaks import daily_bonus, milestone_reached
from .rules import (
    GAME_COOLDOWN_SECONDS, game_loss_limit, fire_streak_reward, WORK_COOLDOWN_SECONDS, MINING_COOLDOWN_SECONDS,
    ROB_COOLDOWN_SECONDS, CRIME_COOLDOWN_SECONDS, ROB_MIN_TARGET_WALLET,
    ACTIVITY_DAILY_EARN_LIMIT,
)
from .activities import roll_mining_drop, roll_work_reward, roll_rob, roll_crime


@dataclass(frozen=True, slots=True)
class WalletBalance:
    guild_id: int
    user_id: int
    coins: int


@dataclass(frozen=True, slots=True)
class TransferReceipt:
    guild_id: int
    sender_id: int
    recipient_id: int
    amount: int
    sender_balance: int
    recipient_balance: int
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class DailyReceipt:
    guild_id: int
    user_id: int
    reward: int
    streak: int
    balance: int
    milestone_reward: int = 0


@dataclass(frozen=True, slots=True)
class BankReceipt:
    wallet: int
    bank: int
    amount: int
    action: str
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class ActivityReceipt:
    action: str
    delta: int
    balance: int
    item_key: str | None = None
    subject_id: int | None = None
    replayed: bool = False


class WalletService:
    """Concurrency-safe wallet service; expects an asyncpg-like pool."""

    def __init__(self, pool: Any, owner_id: int | None = None):
        self.pool = pool
        self.owner_id = owner_id

    def is_owner(self, user_id: int) -> bool:
        return self.owner_id is not None and user_id == self.owner_id

    async def balance(self, guild_id: int, user_id: int) -> WalletBalance:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO members (guild_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                guild_id, user_id,
            )
            row = await conn.fetchrow(
                "SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2",
                guild_id, user_id,
            )
        return WalletBalance(guild_id, user_id, int(row["coins"]))

    async def transfer(
        self, guild_id: int, sender_id: int, recipient_id: int,
        amount: int, operation_key: str,
    ) -> TransferReceipt:
        validate_amount(amount)
        if not operation_key or len(operation_key) > 128:
            raise RuleViolation("Invalid transfer reference.")
        if sender_id == recipient_id:
            raise RuleViolation("You cannot transfer NC to yourself.")

        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchrow(
                    """INSERT INTO wallet_operations
                       (guild_id, operation_key, operation_type, actor_id, subject_id, amount)
                       VALUES ($1, $2, 'transfer', $3, $4, $5)
                       ON CONFLICT (guild_id, operation_key) DO NOTHING
                       RETURNING operation_key""",
                    guild_id, operation_key, sender_id, recipient_id, amount,
                )
                if inserted is None:
                    prior = await conn.fetchrow(
                        """SELECT operation_type, actor_id, subject_id, amount
                           FROM wallet_operations WHERE guild_id=$1 AND operation_key=$2""",
                        guild_id, operation_key,
                    )
                    if (prior is None or prior["operation_type"] != "transfer"
                        or int(prior["actor_id"]) != sender_id
                        or int(prior["subject_id"]) != recipient_id
                        or int(prior["amount"]) != amount):
                        raise RuleViolation("This transfer reference was already used.")
                    rows = await conn.fetch(
                        "SELECT user_id, coins FROM members WHERE guild_id=$1 AND user_id=ANY($2::bigint[])",
                        guild_id, [sender_id, recipient_id],
                    )
                    balances = {int(r["user_id"]): int(r["coins"]) for r in rows}
                    return TransferReceipt(guild_id, sender_id, recipient_id, amount,
                                           balances.get(sender_id, 0), balances.get(recipient_id, 0), True)

                # Lock accounts in a stable order to avoid opposite-direction deadlocks.
                for user_id in sorted((sender_id, recipient_id)):
                    await conn.execute(
                        "INSERT INTO members (guild_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                        guild_id, user_id,
                    )
                rows = await conn.fetch(
                    """SELECT user_id, coins FROM members
                       WHERE guild_id=$1 AND user_id=ANY($2::bigint[])
                       ORDER BY user_id FOR UPDATE""",
                    guild_id, [sender_id, recipient_id],
                )
                balances = {int(r["user_id"]): int(r["coins"]) for r in rows}
                sender_balance = amount if self.is_owner(sender_id) else balances[sender_id]
                transfer = make_transfer(sender_id, recipient_id, amount,
                                         sender_balance, balances[recipient_id])
                if not self.is_owner(sender_id):
                    await conn.execute(
                        "UPDATE members SET coins=coins-$3 WHERE guild_id=$1 AND user_id=$2",
                        guild_id, sender_id, transfer.amount,
                    )
                if not self.is_owner(recipient_id):
                    await conn.execute(
                        "UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2",
                        guild_id, recipient_id, transfer.amount,
                    )
                await conn.executemany(
                    """INSERT INTO coin_ledger
                       (guild_id, actor_id, subject_id, amount, entry_type, reference)
                       VALUES ($1, $2, $3, $4, $5, $6)""",
                    [
                        (guild_id, sender_id, recipient_id, amount, "transfer_out", operation_key),
                        (guild_id, sender_id, recipient_id, amount, "transfer_in", operation_key),
                    ],
                )
                return TransferReceipt(
                    guild_id, sender_id, recipient_id, amount,
                    balances[sender_id] if self.is_owner(sender_id) else balances[sender_id] - amount,
                    balances[recipient_id] if self.is_owner(recipient_id) else balances[recipient_id] + amount,
                )

    async def settle_game(
        self, guild_id: int, user_id: int, stake: int, net_delta: int,
        operation_key: str, game: str,
    ) -> int:
        """Atomically debit the stake and credit winnings; net_delta includes the stake return."""
        validate_amount(stake)
        if not operation_key or len(operation_key) > 128:
            raise RuleViolation("Invalid game reference.")
        validate_payout(game, stake, net_delta)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchrow(
                    """INSERT INTO wallet_operations
                       (guild_id, operation_key, operation_type, actor_id, subject_id, amount, result_delta)
                       VALUES ($1,$2,$3,$4,NULL,$5,$6)
                       ON CONFLICT (guild_id, operation_key) DO NOTHING
                       RETURNING operation_key""",
                    guild_id, operation_key, game, user_id, stake, net_delta,
                )
                if inserted is None:
                    prior = await conn.fetchrow(
                        "SELECT operation_type, actor_id, amount, result_delta FROM wallet_operations WHERE guild_id=$1 AND operation_key=$2",
                        guild_id, operation_key,
                    )
                    if (prior is None or prior["operation_type"] != game
                        or int(prior["actor_id"]) != user_id
                        or int(prior["amount"]) != stake
                        or prior["result_delta"] is None
                        or int(prior["result_delta"]) != net_delta):
                        raise RuleViolation("This game reference was already used.")
                    row = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
                    return int(row["coins"] if row else 0)
                await conn.execute(
                    "INSERT INTO members (guild_id,user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
                    guild_id, user_id,
                )
                row = await conn.fetchrow(
                    "SELECT coins,level,last_game_at FROM members WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                    guild_id, user_id,
                )
                cooldown = await conn.fetchval(
                    "SELECT ($1::timestamptz IS NOT NULL AND $1::timestamptz > NOW() - ($2::double precision * INTERVAL '1 second'))",
                    row["last_game_at"], GAME_COOLDOWN_SECONDS,
                )
                if cooldown:
                    raise RuleViolation("Please wait a few seconds before playing again.")
                if net_delta < 0 and not self.is_owner(user_id):
                    limit = game_loss_limit(int(row["level"]))
                    losses = await conn.fetchval(
                        "SELECT COALESCE(SUM(amount),0) FROM coin_ledger "
                        "WHERE guild_id=$1 AND actor_id=$2 AND entry_type LIKE 'game:%:loss' "
                        "AND created_at >= CURRENT_DATE",
                        guild_id, user_id,
                    )
                    validate_daily_loss_limit(limit, int(losses or 0), net_delta)
                balance = int(row["coins"])
                if not self.is_owner(user_id) and balance < stake:
                    raise RuleViolation("Your Noir Coins Wallet balance is insufficient. Bank savings cannot be used for bets.")
                new_balance = balance if self.is_owner(user_id) else balance + net_delta
                if new_balance < 0:
                    raise RuleViolation("Wallet balance cannot become negative.")
                if self.is_owner(user_id):
                    await conn.execute("UPDATE members SET last_game_at=NOW() WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
                else:
                    await conn.execute(
                        "UPDATE members SET coins=$3,last_game_at=NOW() WHERE guild_id=$1 AND user_id=$2",
                        guild_id, user_id, new_balance,
                    )
                await conn.execute(
                    "INSERT INTO coin_ledger (guild_id,actor_id,subject_id,amount,entry_type,reference) VALUES ($1,$2,NULL,$3,$4,$5)",
                    guild_id, user_id, abs(net_delta) or stake, f"game:{game}:{'win' if net_delta > 0 else 'loss' if net_delta < 0 else 'push'}", operation_key,
                )
                return new_balance

    async def buy_item(self, guild_id: int, user_id: int, item_key: str, price: int,
                       stackable: bool, operation_key: str) -> tuple[int, int]:
        validate_amount(price)
        if not operation_key or len(operation_key) > 128:
            raise RuleViolation("Invalid purchase reference.")
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchrow(
                    """INSERT INTO wallet_operations (guild_id,operation_key,operation_type,actor_id,subject_id,amount,item_key)
                       VALUES ($1,$2,'purchase',$3,NULL,$4,$5)
                       ON CONFLICT (guild_id,operation_key) DO NOTHING RETURNING operation_key""",
                    guild_id, operation_key, user_id, price, item_key,
                )
                if inserted is None:
                    prior = await conn.fetchrow(
                        "SELECT operation_type,actor_id,amount,item_key FROM wallet_operations WHERE guild_id=$1 AND operation_key=$2",
                        guild_id, operation_key,
                    )
                    if (prior is None or prior["operation_type"] != "purchase"
                        or int(prior["actor_id"]) != user_id
                        or int(prior["amount"]) != price
                        or prior["item_key"] != item_key):
                        raise RuleViolation("This purchase reference was already used.")
                    row = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
                    inv = await conn.fetchrow("SELECT quantity FROM inventory WHERE guild_id=$1 AND user_id=$2 AND item_key=$3", guild_id, user_id, item_key)
                    return int(row["coins"] if row else 0), int(inv["quantity"] if inv else 0)
                await conn.execute("INSERT INTO members (guild_id,user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING", guild_id, user_id)
                row = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2 FOR UPDATE", guild_id, user_id)
                balance = int(row["coins"])
                if not self.is_owner(user_id) and balance < price:
                    raise RuleViolation("Your Noir Coins balance is insufficient.")
                inv = await conn.fetchrow("SELECT quantity FROM inventory WHERE guild_id=$1 AND user_id=$2 AND item_key=$3 FOR UPDATE", guild_id, user_id, item_key)
                quantity = int(inv["quantity"]) if inv else 0
                if not self.is_owner(user_id) and not stackable and quantity >= 1:
                    raise RuleViolation("You already own this non-stackable item.")
                if not self.is_owner(user_id):
                    await conn.execute("UPDATE members SET coins=coins-$3 WHERE guild_id=$1 AND user_id=$2", guild_id, user_id, price)
                await conn.execute(
                    """INSERT INTO inventory (guild_id,user_id,item_key,quantity) VALUES ($1,$2,$3,1)
                       ON CONFLICT (guild_id,user_id,item_key) DO UPDATE SET quantity=inventory.quantity+1""",
                    guild_id, user_id, item_key,
                )
                await conn.execute(
                    "INSERT INTO coin_ledger (guild_id,actor_id,subject_id,amount,entry_type,reference) VALUES ($1,$2,NULL,$3,'shop_purchase',$4)",
                    guild_id, user_id, price, operation_key,
                )
                return (balance if self.is_owner(user_id) else balance - price), quantity + 1

    async def claim_daily(self, guild_id: int, user_id: int) -> DailyReceipt | None:
        """Claim the daily NC reward once per database day, updating the streak atomically."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO members (guild_id,user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
                    guild_id, user_id,
                )
                member = await conn.fetchrow(
                    "SELECT coins,level FROM members WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                    guild_id, user_id,
                )
                today_row = await conn.fetchrow("SELECT CURRENT_DATE AS today")
                today = today_row["today"]
                await conn.execute(
                    "INSERT INTO streaks (guild_id,user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
                    guild_id, user_id,
                )
                streak_row = await conn.fetchrow(
                    "SELECT current_days,best_days,last_checkin FROM streaks "
                    "WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                    guild_id, user_id,
                )
                last = streak_row["last_checkin"]
                if last == today:
                    return None
                previous_streak = int(streak_row["current_days"])
                current = previous_streak + 1 if last == today - timedelta(days=1) else 1
                best = max(int(streak_row["best_days"]), current)
                level = int(member["level"])
                reward = daily_bonus(current, level)
                balance = int(member["coins"])
                new_balance = balance if self.is_owner(user_id) else balance + reward
                operation_key = f"daily:{today.isoformat()}:{user_id}"
                if not self.is_owner(user_id):
                    await conn.execute(
                        "UPDATE members SET coins=$3 WHERE guild_id=$1 AND user_id=$2",
                        guild_id, user_id, new_balance,
                    )
                await conn.execute(
                    "UPDATE streaks SET current_days=$3,best_days=$4,last_checkin=$5 "
                    "WHERE guild_id=$1 AND user_id=$2",
                    guild_id, user_id, current, best, today,
                )
                await conn.execute(
                    "INSERT INTO wallet_operations "
                    "(guild_id,operation_key,operation_type,actor_id,subject_id,amount) "
                    "VALUES ($1,$2,'daily',$3,NULL,$4)",
                    guild_id, operation_key, user_id, reward,
                )
                if not self.is_owner(user_id):
                    await conn.execute(
                        "INSERT INTO coin_ledger "
                        "(guild_id,actor_id,subject_id,amount,entry_type,reference) "
                        "VALUES ($1,$2,NULL,$3,'daily_reward',$4)",
                        guild_id, user_id, reward, operation_key,
                    )
                total_milestone_reward = 0
                for milestone in milestone_reached(previous_streak, current):
                    key = f"fire_{milestone}"
                    title = f"Fire Streak {milestone}"
                    description = f"Maintain a {milestone}-day Fire Streak"
                    await conn.execute(
                        "INSERT INTO achievements(key,title,description) VALUES($1,$2,$3) ON CONFLICT(key) DO NOTHING",
                        key, title, description,
                    )
                    unlocked = await conn.fetchrow(
                        "INSERT INTO member_achievements(guild_id,user_id,achievement_key) VALUES($1,$2,$3) ON CONFLICT DO NOTHING RETURNING achievement_key",
                        guild_id, user_id, key,
                    )
                    milestone_reward = fire_streak_reward(milestone)
                    if unlocked is not None and milestone_reward:
                        milestone_operation = f"fire-reward:{milestone}:{user_id}"
                        inserted_reward = await conn.fetchrow(
                            "INSERT INTO wallet_operations(guild_id,operation_key,operation_type,actor_id,subject_id,amount) "
                            "VALUES($1,$2,'fire_streak_reward',$3,NULL,$4) ON CONFLICT DO NOTHING RETURNING operation_key",
                            guild_id, milestone_operation, user_id, milestone_reward,
                        )
                        if inserted_reward is not None and not self.is_owner(user_id):
                            await conn.execute(
                                "UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2",
                                guild_id, user_id, milestone_reward,
                            )
                            await conn.execute(
                                "INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) "
                                "VALUES($1,$2,NULL,$3,'fire_streak_reward',$4)",
                                guild_id, user_id, milestone_reward, milestone_operation,
                            )
                            new_balance += milestone_reward
                            total_milestone_reward += milestone_reward
                return DailyReceipt(guild_id, user_id, reward, current, new_balance, total_milestone_reward)

    async def bank_balance(self, guild_id: int, user_id: int) -> BankReceipt:
        async with self.pool.acquire() as conn:
            await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, user_id)
            row = await conn.fetchrow("SELECT coins,bank_balance FROM members WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
        return BankReceipt(int(row["coins"]), int(row["bank_balance"]), 0, "balance")

    async def deposit(self, guild_id: int, user_id: int, amount: int, operation_key: str) -> BankReceipt:
        validate_amount(amount)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchrow(
                    "INSERT INTO wallet_operations(guild_id,operation_key,operation_type,actor_id,amount) "
                    "VALUES($1,$2,'bank_deposit',$3,$4) ON CONFLICT DO NOTHING RETURNING operation_key",
                    guild_id, operation_key, user_id, amount)
                if inserted is None:
                    prior = await conn.fetchrow("SELECT operation_type,actor_id,amount FROM wallet_operations WHERE guild_id=$1 AND operation_key=$2", guild_id, operation_key)
                    if prior is None or prior["operation_type"] != "bank_deposit" or int(prior["actor_id"]) != user_id or int(prior["amount"]) != amount:
                        raise RuleViolation("This bank transaction reference was already used.")
                    row = await conn.fetchrow("SELECT coins,bank_balance FROM members WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
                    return BankReceipt(int(row["coins"]), int(row["bank_balance"]), amount, "deposit", True)
                await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, user_id)
                row = await conn.fetchrow("SELECT coins,bank_balance FROM members WHERE guild_id=$1 AND user_id=$2 FOR UPDATE", guild_id, user_id)
                wallet, bank = int(row["coins"]), int(row["bank_balance"])
                if not self.is_owner(user_id) and wallet < amount:
                    raise RuleViolation("Insufficient Wallet balance. Bank savings are separate.")
                if not self.is_owner(user_id):
                    await conn.execute("UPDATE members SET coins=coins-$3,bank_balance=bank_balance+$3 WHERE guild_id=$1 AND user_id=$2", guild_id, user_id, amount)
                else:
                    await conn.execute("UPDATE members SET bank_balance=bank_balance+$3 WHERE guild_id=$1 AND user_id=$2", guild_id, user_id, amount)
                await conn.execute("INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) VALUES($1,$2,NULL,$3,'bank_deposit',$4)", guild_id, user_id, amount, operation_key)
                return BankReceipt(wallet if self.is_owner(user_id) else wallet-amount, bank+amount, amount, "deposit")

    async def withdraw(self, guild_id: int, user_id: int, amount: int, operation_key: str) -> BankReceipt:
        validate_amount(amount)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchrow(
                    "INSERT INTO wallet_operations(guild_id,operation_key,operation_type,actor_id,amount) "
                    "VALUES($1,$2,'bank_withdraw',$3,$4) ON CONFLICT DO NOTHING RETURNING operation_key",
                    guild_id, operation_key, user_id, amount)
                if inserted is None:
                    prior = await conn.fetchrow("SELECT operation_type,actor_id,amount FROM wallet_operations WHERE guild_id=$1 AND operation_key=$2", guild_id, operation_key)
                    if prior is None or prior["operation_type"] != "bank_withdraw" or int(prior["actor_id"]) != user_id or int(prior["amount"]) != amount:
                        raise RuleViolation("This bank transaction reference was already used.")
                    row = await conn.fetchrow("SELECT coins,bank_balance FROM members WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
                    return BankReceipt(int(row["coins"]), int(row["bank_balance"]), amount, "withdraw", True)
                await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, user_id)
                row = await conn.fetchrow("SELECT coins,bank_balance FROM members WHERE guild_id=$1 AND user_id=$2 FOR UPDATE", guild_id, user_id)
                wallet, bank = int(row["coins"]), int(row["bank_balance"])
                if bank < amount:
                    raise RuleViolation("Insufficient Bank savings.")
                if not self.is_owner(user_id):
                    await conn.execute("UPDATE members SET coins=coins+$3,bank_balance=bank_balance-$3 WHERE guild_id=$1 AND user_id=$2", guild_id, user_id, amount)
                else:
                    await conn.execute("UPDATE members SET bank_balance=bank_balance-$3 WHERE guild_id=$1 AND user_id=$2", guild_id, user_id, amount)
                await conn.execute("INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) VALUES($1,$2,NULL,$3,'bank_withdraw',$4)", guild_id, user_id, amount, operation_key)
                return BankReceipt(wallet if self.is_owner(user_id) else wallet+amount, bank-amount, amount, "withdraw")

    async def _check_activity_cooldown(self, conn: Any, guild_id: int, user_id: int,
                                       action: str, seconds: int) -> None:
        inserted = await conn.fetchrow(
            "INSERT INTO economy_cooldowns(guild_id,user_id,action,last_used) VALUES($1,$2,$3,NOW()) "
            "ON CONFLICT DO NOTHING RETURNING action", guild_id, user_id, action)
        if inserted is not None:
            return
        row = await conn.fetchrow(
            "SELECT last_used FROM economy_cooldowns WHERE guild_id=$1 AND user_id=$2 AND action=$3 FOR UPDATE",
            guild_id, user_id, action)
        cooldown = await conn.fetchval(
            "SELECT $1::timestamptz > NOW() - ($2::double precision * INTERVAL '1 second')",
            row["last_used"], seconds)
        if cooldown:
            remaining = await conn.fetchval(
                "SELECT GREATEST(1,CEIL(EXTRACT(EPOCH FROM ($1::timestamptz + ($2::int * INTERVAL '1 second') - NOW())))::int)",
                row["last_used"], seconds)
            raise RuleViolation(f"You can use {action} again in {int(remaining)} seconds.")
        await conn.execute(
            "UPDATE economy_cooldowns SET last_used=NOW() WHERE guild_id=$1 AND user_id=$2 AND action=$3",
            guild_id, user_id, action)

    async def work(self, guild_id: int, user_id: int, operation_key: str) -> ActivityReceipt:
        reward = roll_work_reward()
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchrow(
                    "INSERT INTO wallet_operations(guild_id,operation_key,operation_type,actor_id,amount,result_delta) "
                    "VALUES($1,$2,'work',$3,$4,$4) ON CONFLICT DO NOTHING RETURNING operation_key",
                    guild_id, operation_key, user_id, reward)
                if inserted is None:
                    prior = await conn.fetchrow("SELECT operation_type,actor_id,result_delta FROM wallet_operations WHERE guild_id=$1 AND operation_key=$2", guild_id, operation_key)
                    if prior is None or prior["operation_type"] != "work" or int(prior["actor_id"]) != user_id:
                        raise RuleViolation("This activity reference was already used.")
                    row = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
                    return ActivityReceipt("work", int(prior["result_delta"]), int(row["coins"]), replayed=True)
                await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, user_id)
                row = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2 FOR UPDATE", guild_id, user_id)
                await self._check_activity_cooldown(conn, guild_id, user_id, "work", WORK_COOLDOWN_SECONDS)
                earned = int(await conn.fetchval(
                    "SELECT COALESCE(SUM(result_delta),0) FROM wallet_operations WHERE guild_id=$1 AND actor_id=$2 "
                    "AND operation_type IN ('work','crime') AND result_delta>0 AND created_at::date=CURRENT_DATE AND operation_key<>$3",
                    guild_id, user_id, operation_key))
                reward = min(reward, max(0, ACTIVITY_DAILY_EARN_LIMIT-earned))
                if reward <= 0:
                    raise RuleViolation("You reached today's Work/Crime earnings limit.")
                await conn.execute("UPDATE wallet_operations SET amount=$3,result_delta=$3 WHERE guild_id=$1 AND operation_key=$2", guild_id, operation_key, reward)
                if not self.is_owner(user_id):
                    await conn.execute("UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2", guild_id, user_id, reward)
                await conn.execute("INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) VALUES($1,$2,NULL,$3,'work_reward',$4)", guild_id, user_id, reward, operation_key)
                return ActivityReceipt("work", reward, int(row["coins"])+(0 if self.is_owner(user_id) else reward))

    async def mine(self, guild_id: int, user_id: int, operation_key: str) -> ActivityReceipt:
        item_key = roll_mining_drop()
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchrow(
                    "INSERT INTO wallet_operations(guild_id,operation_key,operation_type,actor_id,amount,item_key) "
                    "VALUES($1,$2,'mine',$3,1,$4) ON CONFLICT DO NOTHING RETURNING operation_key",
                    guild_id, operation_key, user_id, item_key)
                if inserted is None:
                    prior = await conn.fetchrow("SELECT operation_type,actor_id,item_key FROM wallet_operations WHERE guild_id=$1 AND operation_key=$2", guild_id, operation_key)
                    if prior is None or prior["operation_type"] != "mine" or int(prior["actor_id"]) != user_id:
                        raise RuleViolation("This activity reference was already used.")
                    row = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
                    return ActivityReceipt("mine", 0, int(row["coins"]), str(prior["item_key"]), replayed=True)
                await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, user_id)
                row = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2 FOR UPDATE", guild_id, user_id)
                await self._check_activity_cooldown(conn, guild_id, user_id, "mine", MINING_COOLDOWN_SECONDS)
                await conn.execute("INSERT INTO inventory(guild_id,user_id,item_key,quantity) VALUES($1,$2,$3,1) ON CONFLICT(guild_id,user_id,item_key) DO UPDATE SET quantity=inventory.quantity+1", guild_id, user_id, item_key)
                return ActivityReceipt("mine", 0, int(row["coins"]), item_key)

    async def crime(self, guild_id: int, user_id: int, operation_key: str) -> ActivityReceipt:
        outcome = roll_crime()
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchrow(
                    "INSERT INTO wallet_operations(guild_id,operation_key,operation_type,actor_id,amount,result_delta) "
                    "VALUES($1,$2,'crime',$3,$4,$5) ON CONFLICT DO NOTHING RETURNING operation_key",
                    guild_id, operation_key, user_id, abs(outcome.delta) or 1, outcome.delta)
                if inserted is None:
                    prior = await conn.fetchrow("SELECT operation_type,actor_id,result_delta FROM wallet_operations WHERE guild_id=$1 AND operation_key=$2", guild_id, operation_key)
                    if prior is None or prior["operation_type"] != "crime" or int(prior["actor_id"]) != user_id:
                        raise RuleViolation("This activity reference was already used.")
                    row = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
                    return ActivityReceipt("crime", int(prior["result_delta"]), int(row["coins"]), replayed=True)
                await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, user_id)
                row = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2 FOR UPDATE", guild_id, user_id)
                await self._check_activity_cooldown(conn, guild_id, user_id, "crime", CRIME_COOLDOWN_SECONDS)
                delta = outcome.delta
                if delta > 0:
                    earned = int(await conn.fetchval(
                        "SELECT COALESCE(SUM(result_delta),0) FROM wallet_operations WHERE guild_id=$1 AND actor_id=$2 "
                        "AND operation_type IN ('work','crime') AND result_delta>0 AND created_at::date=CURRENT_DATE AND operation_key<>$3",
                        guild_id, user_id, operation_key))
                    delta = min(delta, max(0, ACTIVITY_DAILY_EARN_LIMIT-earned))
                    if delta <= 0:
                        raise RuleViolation("You reached today's Work/Crime earnings limit.")
                else:
                    delta = -min(abs(delta), int(row["coins"]))
                await conn.execute("UPDATE wallet_operations SET amount=$3,result_delta=$4 WHERE guild_id=$1 AND operation_key=$2", guild_id, operation_key, abs(delta) or 1, delta)
                if delta and not self.is_owner(user_id):
                    await conn.execute("UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2", guild_id, user_id, delta)
                if delta:
                    await conn.execute("INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) VALUES($1,$2,NULL,$3,$4,$5)", guild_id, user_id, abs(delta), "crime_reward" if delta > 0 else "crime_fine", operation_key)
                return ActivityReceipt("crime", delta, int(row["coins"])+(0 if self.is_owner(user_id) else delta))

    async def rob(self, guild_id: int, robber_id: int, target_id: int, operation_key: str) -> ActivityReceipt:
        if robber_id == target_id:
            raise RuleViolation("You cannot rob yourself.")
        if self.is_owner(target_id):
            raise RuleViolation("The Super Admin's unlimited Wallet cannot be robbed.")
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchrow(
                    "INSERT INTO wallet_operations(guild_id,operation_key,operation_type,actor_id,subject_id,amount,result_delta) "
                    "VALUES($1,$2,'rob',$3,$4,1,0) ON CONFLICT DO NOTHING RETURNING operation_key",
                    guild_id, operation_key, robber_id, target_id)
                if inserted is None:
                    prior = await conn.fetchrow("SELECT operation_type,actor_id,subject_id,result_delta FROM wallet_operations WHERE guild_id=$1 AND operation_key=$2", guild_id, operation_key)
                    if prior is None or prior["operation_type"] != "rob" or int(prior["actor_id"]) != robber_id or int(prior["subject_id"]) != target_id:
                        raise RuleViolation("This activity reference was already used.")
                    row = await conn.fetchrow("SELECT coins FROM members WHERE guild_id=$1 AND user_id=$2", guild_id, robber_id)
                    return ActivityReceipt("rob", int(prior["result_delta"]), int(row["coins"] if row else 0), subject_id=target_id, replayed=True)
                await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, robber_id)
                await conn.execute("INSERT INTO members(guild_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", guild_id, target_id)
                rows = await conn.fetch("SELECT user_id,coins FROM members WHERE guild_id=$1 AND user_id=ANY($2::bigint[]) ORDER BY user_id FOR UPDATE", guild_id, [robber_id,target_id])
                balances = {int(r["user_id"]): int(r["coins"]) for r in rows}
                if balances[target_id] < ROB_MIN_TARGET_WALLET:
                    raise RuleViolation(f"Target needs at least {ROB_MIN_TARGET_WALLET:,} NC in Wallet to be robbed.")
                await self._check_activity_cooldown(conn, guild_id, robber_id, "rob", ROB_COOLDOWN_SECONDS)
                outcome = roll_rob(balances[target_id])
                delta = outcome.delta
                if delta < 0:
                    delta = -min(abs(delta), balances[robber_id])
                await conn.execute("UPDATE wallet_operations SET amount=$3,result_delta=$4 WHERE guild_id=$1 AND operation_key=$2", guild_id, operation_key, abs(delta) or 1, delta)
                if delta > 0:
                    await conn.execute("UPDATE members SET coins=coins-$3 WHERE guild_id=$1 AND user_id=$2", guild_id, target_id, delta)
                    if not self.is_owner(robber_id):
                        await conn.execute("UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2", guild_id, robber_id, delta)
                    await conn.executemany("INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) VALUES($1,$2,$3,$4,$5,$6)", [
                        (guild_id, robber_id, target_id, delta, "rob_success", operation_key),
                        (guild_id, target_id, robber_id, delta, "rob_loss", operation_key)])
                elif delta < 0 and not self.is_owner(robber_id):
                    await conn.execute("UPDATE members SET coins=coins+$3 WHERE guild_id=$1 AND user_id=$2", guild_id, robber_id, delta)
                    await conn.execute("INSERT INTO coin_ledger(guild_id,actor_id,subject_id,amount,entry_type,reference) VALUES($1,$2,$3,$4,'rob_fine',$5)", guild_id, robber_id, target_id, -delta, operation_key)
                new_balance = balances[robber_id] if self.is_owner(robber_id) else balances[robber_id]+delta
                return ActivityReceipt("rob", delta, new_balance, subject_id=target_id)

    async def inventory(self, guild_id: int, user_id: int) -> list[tuple[str, int]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT item_key,quantity FROM inventory WHERE guild_id=$1 AND user_id=$2 AND quantity>0 ORDER BY item_key",
                guild_id, user_id,
            )
        return [(str(row["item_key"]), int(row["quantity"])) for row in rows]
