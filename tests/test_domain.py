from datetime import date, timedelta
import pytest
from nox.levels import level_from_xp, total_xp_for, progress
from nox.economy import make_transfer
from nox.errors import InsufficientFunds, RuleViolation
from nox.streaks import checkin, daily_bonus, milestone_reached
from nox.games import coinflip, slots
from nox.modlib import RateWindow, RoleRank, validate_hierarchy

def test_level_boundaries():
    for level in range(100):
        assert level_from_xp(total_xp_for(level)) == level
        assert level_from_xp(total_xp_for(level + 1) - 1) == level
    assert progress(0) == (0, 0, 100)

def test_transfer_is_free_and_validated():
    t = make_transfer(1, 2, 10, 20, 0)
    assert t.fee == 0 and t.amount == 10
    with pytest.raises(InsufficientFunds):
        make_transfer(1, 2, 11, 10, 0)
    with pytest.raises(RuleViolation):
        make_transfer(1, 1, 1, 10, 0)

def test_streak():
    today = date(2026, 12, 6)
    assert checkin(today - timedelta(days=1), 4, 8, today).current == 5
    assert checkin(today, 4, 8, today).reward_eligible is False
    assert daily_bonus(8) == 170
    assert daily_bonus(1, level=10) == 150
    assert daily_bonus(8, level=10) == 220
    assert milestone_reached(100, 300) == (200, 300)

def test_games():
    assert coinflip(100, "heads", roll=0) == (True, 100)
    assert coinflip(100, "tails", roll=0) == (False, -100)
    assert slots(100, ("star", "star", "star"))[1] == 900
    # Two matching symbols return half the stake; the net is still a loss.
    assert slots(100, ("star", "star", "lemon"))[1] == -50
    assert slots(101, ("star", "star", "lemon"))[1] == -51

def test_moderation_hierarchy():
    with pytest.raises(RuleViolation):
        validate_hierarchy(RoleRank(5, 5, 10))
    validate_hierarchy(RoleRank(5, 5, 10, actor_is_owner=True))
    with pytest.raises(RuleViolation, match="NOX's highest role"):
        validate_hierarchy(RoleRank(10, 10, 10, actor_is_owner=True))

def test_rate_window():
    limiter = RateWindow(2, 10)
    assert limiter.allow(1, now=0)
    assert limiter.allow(1, now=1)
    assert not limiter.allow(1, now=2)
    assert limiter.allow(1, now=10)


def test_transfer_minimum_one_and_no_fixed_maximum():
    with pytest.raises(RuleViolation):
        make_transfer(1, 2, 0, 100, 0)
    transfer = make_transfer(1, 2, 2_000_000_000_000, 3_000_000_000_000, 1_000_000_000_000)
    assert transfer.amount == 2_000_000_000_000


def test_transfer_has_no_fee_and_preserves_total():
    before = 12_345 + 678
    receipt = make_transfer(1, 2, 345, 12_345, 678)
    after = (12_345 - receipt.amount) + (678 + receipt.amount)
    assert receipt.fee == 0
    assert before == after

from nox.games import hand_value, blackjack_result, validate_payout

def test_blackjack_ace_and_outcomes():
    assert hand_value((("A", "♠"), ("9", "♥"))) == 20
    assert hand_value((("A", "♠"), ("9", "♥"), ("5", "♦"))) == 15
    assert blackjack_result((("A", "♠"), ("K", "♥")), (("9", "♠"), ("7", "♥"))) == "blackjack"
    assert blackjack_result((("10", "♠"), ("8", "♥")), (("10", "♦"), ("8", "♣"))) == "push"
    # A dealer natural blackjack beats a non-natural 21.
    assert blackjack_result((("7", "♠"), ("7", "♥"), ("7", "♦")), (("A", "♣"), ("K", "♦"))) == "dealer_win"
    assert blackjack_result((("K", "♠"), ("9", "♥"), ("5", "♦")), (("10", "♦"), ("8", "♣"))) == "dealer_win"


def test_game_payout_validation_is_game_specific():
    assert validate_payout("coinflip", 100, 100) == 100
    assert validate_payout("slots", 100, 1900) == 1900
    assert validate_payout("blackjack", 101, 151) == 151
    with pytest.raises(RuleViolation):
        validate_payout("coinflip", 100, 1900)
    with pytest.raises(RuleViolation):
        validate_payout("blackjack", 100, 1900)
    with pytest.raises(RuleViolation):
        validate_payout("unknown", 100, 0)


def test_market_fee_rounds_down_and_is_five_percent():
    from nox.market import market_fee
    assert market_fee(1000) == 50
    assert market_fee(19) == 0


def test_market_listing_validation_rejects_unknown_item_and_bad_quantity():
    from nox.market import validate_listing
    from nox.errors import RuleViolation
    assert validate_listing("ember", 2, 100) == (2, 100)
    with pytest.raises(RuleViolation):
        validate_listing("unknown", 1, 100)
    with pytest.raises(RuleViolation):
        validate_listing("ember", 0, 100)


def test_market_fee_rejects_nonpositive_total():
    from nox.market import market_fee
    from nox.errors import RuleViolation
    with pytest.raises(RuleViolation):
        market_fee(0)


def test_trade_payload_validation():
    from nox.trades import validate_trade_payload
    from nox.errors import RuleViolation
    assert validate_trade_payload("ember", 2, 100) == ("ember", 2, 100)
    assert validate_trade_payload(None, 0, 100) == (None, 0, 100)
    with pytest.raises(RuleViolation):
        validate_trade_payload(None, 1, 0)
    with pytest.raises(RuleViolation):
        validate_trade_payload("ember", 0, 0)


def test_super_admin_owner_flag_is_scoped_to_configured_id():
    from nox.wallet import WalletService
    service = WalletService(pool=None, owner_id=12345)
    assert service.is_owner(12345)
    assert not service.is_owner(12346)


def test_market_and_trade_reject_multiple_nonstackable_items():
    from nox.market import validate_listing
    from nox.trades import validate_trade_payload
    from nox.errors import RuleViolation
    with pytest.raises(RuleViolation):
        validate_listing("eclipse", 2, 100)
    with pytest.raises(RuleViolation):
        validate_trade_payload("eclipse", 2, 0)


def test_settings_parse_required_and_optional_values(monkeypatch):
    from nox.config import Settings
    monkeypatch.setenv("DISCORD_TOKEN", "test-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.setenv("GEMINI_MODEL", "")
    monkeypatch.setenv("NOX_OWNER_ID", "123")
    monkeypatch.setenv("NOX_TEST_GUILD_ID", "456")
    settings = Settings.from_env()
    assert settings.owner_id == 123
    assert settings.sync_guild_id == 456
    assert settings.gemini_model == "gemini-3.5-flash-lite"


def test_settings_reject_invalid_owner_id(monkeypatch):
    from nox.config import Settings
    monkeypatch.setenv("DISCORD_TOKEN", "test-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.setenv("NOX_OWNER_ID", "not-a-number")
    with pytest.raises(RuntimeError):
        Settings.from_env()


def test_rate_window_cleanup_prunes_inactive_buckets():
    limiter = RateWindow(2, 10)
    limiter.allow(1, now=0)
    limiter.allow(2, now=1)
    assert limiter.cleanup(now=11) == 2
    assert limiter.events == {}


def test_game_bet_minimum_one_and_no_fixed_ceiling():
    from nox.games import validate_bet
    assert validate_bet(1) == 1
    assert validate_bet(10**15) == 10**15
    with pytest.raises(RuleViolation):
        validate_bet(0)


def test_activity_rolls_and_risk_outcomes():
    from nox.activities import roll_mining_drop, roll_work_reward, roll_rob, roll_crime
    assert roll_mining_drop(0) == "coal"
    assert roll_mining_drop(99) == "diamond"
    assert 50 <= roll_work_reward(100) <= 150
    assert roll_rob(1000, success_roll=0, percent_roll=20).delta == 200
    assert roll_rob(1000, success_roll=99, fine_roll=50).delta == -50
    assert roll_crime(success_roll=0, reward_roll=250).delta == 250
    assert roll_crime(success_roll=99, fine_roll=75).delta == -75


def test_trade_and_market_accept_large_positive_nc_amounts():
    from nox.market import validate_listing
    from nox.trades import validate_trade_payload
    assert validate_listing("ember", 1, 10**18) == (1, 10**18)
    assert validate_trade_payload(None, 0, 10**18) == (None, 0, 10**18)


def test_only_configured_super_admin_can_resolve_moderation():
    from nox.permissions import can_resolve_moderation_request
    assert can_resolve_moderation_request(12345, 12345)
    assert not can_resolve_moderation_request(12346, 12345)


def test_settings_require_a_super_admin(monkeypatch):
    from nox.config import Settings
    monkeypatch.setenv("DISCORD_TOKEN", "test-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.delenv("NOX_OWNER_ID", raising=False)
    with pytest.raises(RuntimeError, match="NOX_OWNER_ID is required"):
        Settings.from_env()


def test_super_admin_authority_is_exactly_one_configured_user():
    from nox.permissions import is_super_admin, can_resolve_moderation_request
    owner_id = 1337
    assert is_super_admin(owner_id, owner_id)
    assert can_resolve_moderation_request(owner_id, owner_id)
    assert not is_super_admin(owner_id + 1, owner_id)
    assert not can_resolve_moderation_request(owner_id + 1, owner_id)


def test_settings_require_a_valid_super_admin_id(monkeypatch):
    from nox.config import Settings
    monkeypatch.setenv("DISCORD_TOKEN", "test-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/nox")
    monkeypatch.delenv("NOX_OWNER_ID", raising=False)
    with pytest.raises(RuntimeError, match="NOX_OWNER_ID is required"):
        Settings.from_env()
    monkeypatch.setenv("NOX_OWNER_ID", "0")
    with pytest.raises(RuntimeError, match="positive Discord user ID"):
        Settings.from_env()
    monkeypatch.setenv("NOX_OWNER_ID", "1337")
    settings = Settings.from_env()
    assert settings.owner_id == 1337
    assert settings.gemini_model == "gemini-3.5-flash-lite"


def test_optional_daily_game_loss_limit():
    from nox.games import validate_daily_loss_limit
    from nox.errors import RuleViolation
    validate_daily_loss_limit(0, 10_000, -1)  # disabled
    validate_daily_loss_limit(500, 400, -100)  # exactly at limit
    with pytest.raises(RuleViolation, match="Daily game-loss limit reached"):
        validate_daily_loss_limit(500, 450, -100)
    validate_daily_loss_limit(500, 500, 100)  # wins do not increase losses


def test_moderator_access_sources_and_owner_precedence():
    from nox.permissions import can_moderate
    owner_id = 1337
    assert can_moderate(owner_id, owner_id, False, False)
    assert can_moderate(2000, owner_id, True, False)
    assert can_moderate(3000, owner_id, False, True)
    assert not can_moderate(4000, owner_id, False, False)


def test_super_admin_virtual_trade_balance_does_not_suppress_recipient_credit():
    from nox.trades import should_credit_trade_recipient
    owner_id = 1337
    assert should_credit_trade_recipient(2000, owner_id)  # owner sends; member receives
    assert not should_credit_trade_recipient(owner_id, owner_id)  # owner receives; virtual balance
    assert should_credit_trade_recipient(2000, None)  # no owner configured in isolated service


def test_settings_reject_invalid_test_guild_id(monkeypatch):
    from nox.config import Settings
    monkeypatch.setenv("DISCORD_TOKEN", "test-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/nox")
    monkeypatch.setenv("NOX_OWNER_ID", "1337")
    monkeypatch.setenv("NOX_TEST_GUILD_ID", "-1")
    with pytest.raises(RuntimeError, match="positive Discord server ID"):
        Settings.from_env()


def test_settings_phase2_defaults_and_message_content_toggle(monkeypatch):
    from nox.config import Settings
    monkeypatch.setenv("DISCORD_TOKEN", "test-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/nox")
    monkeypatch.setenv("NOX_OWNER_ID", "1337")
    monkeypatch.delenv("ENABLE_MESSAGE_CONTENT", raising=False)
    settings = Settings.from_env()
    assert settings.enable_message_content is True
    assert settings.timezone == "Asia/Jakarta"
    assert settings.deeptalk_idle_minutes == 30
    assert settings.max_memories == 100
    assert settings.initiative_min_idle_hours == 48
    monkeypatch.setenv("ENABLE_MESSAGE_CONTENT", "false")
    assert Settings.from_env().enable_message_content is False


def test_settings_reject_invalid_timezone_and_initiative_hours(monkeypatch):
    from nox.config import Settings
    monkeypatch.setenv("DISCORD_TOKEN", "test-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/nox")
    monkeypatch.setenv("NOX_OWNER_ID", "1337")
    monkeypatch.setenv("TIMEZONE", "Not/A_Real_Zone")
    with pytest.raises(RuntimeError, match="valid IANA timezone"):
        Settings.from_env()
    monkeypatch.setenv("TIMEZONE", "Asia/Jakarta")
    monkeypatch.setenv("INITIATIVE_START_HOUR", "21")
    monkeypatch.setenv("INITIATIVE_END_HOUR", "9")
    with pytest.raises(RuntimeError, match="Initiative hours"):
        Settings.from_env()


def test_transfer_amount_has_no_artificial_upper_cap():
    from nox.economy import validate_amount
    huge = 10 ** 1000
    assert validate_amount(huge) == huge


def test_progression_reward_and_level_scaled_game_loss_limits():
    from nox.rules import level_up_reward, game_loss_limit, fire_streak_reward, season_rank_reward
    assert level_up_reward(0, 1) == 60
    assert level_up_reward(0, 3) == 210
    assert level_up_reward(10, 10) == 0
    assert game_loss_limit(0) == 250
    assert game_loss_limit(10) == 1_000
    assert game_loss_limit(100) == 7_750
    assert fire_streak_reward(3) == 50
    assert fire_streak_reward(100) == 2_000
    assert fire_streak_reward(200) == 3_000
    assert fire_streak_reward(300) == 4_000
    assert season_rank_reward(1) == 3_000
    assert season_rank_reward(4) == 250
    assert season_rank_reward(11) == 0


def test_progression_rejects_invalid_levels_and_streaks():
    from nox.rules import level_up_reward, game_loss_limit
    from nox.streaks import daily_bonus
    with pytest.raises(ValueError):
        level_up_reward(5, 4)
    with pytest.raises(ValueError):
        game_loss_limit(-1)
    with pytest.raises(ValueError):
        daily_bonus(0, 1)


def test_content_guard_detects_repeats_and_mention_floods():
    from nox.modlib import ContentGuard
    guard = ContentGuard(repeat_limit=3, window_seconds=10, mention_limit=4)
    assert guard.inspect(1, "hello", now=0) is None
    assert guard.inspect(1, " HELLO  ", now=1) is None
    assert guard.inspect(1, "hello", now=2) == "repeated_message"
    assert guard.inspect(2, "hi", mention_count=4, now=2) == "mention_flood"
    assert guard.inspect(1, "hello", now=11) is None
    assert guard.cleanup(now=22) == 1


def test_social_streak_rewards_are_milestone_only():
    from nox.rules import pair_streak_reward, community_streak_reward
    assert pair_streak_reward(6) == 0
    assert pair_streak_reward(7) == 100
    assert pair_streak_reward(100) == 1_500
    assert pair_streak_reward(200) == 2_000
    assert community_streak_reward(7) == 75
    assert community_streak_reward(30) == 300
    assert community_streak_reward(100) == 1_000
    assert community_streak_reward(200) == 1_500

@pytest.mark.asyncio
async def test_season_service_distributes_ranked_rewards_and_excludes_super_admin():
    from nox.season_service import SeasonService

    class Tx:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False

    class Conn:
        def __init__(self): self.executed = []
        def transaction(self): return Tx()
        async def fetchrow(self, query, *args):
            if query.startswith("UPDATE seasons"):
                return {"id": 7, "name": "Winter"}
            if query.startswith("INSERT INTO wallet_operations"):
                return {"operation_key": args[1]}
            return None
        async def fetch(self, query, *args):
            assert "user_id<>$3" in query
            assert args[2] == 999
            return [{"user_id": 10}, {"user_id": 11}, {"user_id": 12}, {"user_id": 13}]
        async def execute(self, query, *args):
            self.executed.append((query, args))
            return "OK"

    class Acquire:
        def __init__(self, conn): self.conn = conn
        async def __aenter__(self): return self.conn
        async def __aexit__(self, *args): return False

    class Pool:
        def __init__(self): self.conn = Conn()
        def acquire(self): return Acquire(self.conn)

    pool = Pool()
    service = SeasonService(pool, owner_id=999)
    result = await service.end_active(123)
    assert result["name"] == "Winter"
    assert [p["reward"] for p in result["payouts"]] == [3_000, 2_000, 1_000, 250]
    coin_updates = [entry for entry in pool.conn.executed if entry[0].startswith("UPDATE members SET coins")]
    assert len(coin_updates) == 4
