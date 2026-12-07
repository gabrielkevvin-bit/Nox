-- NOX V2 fresh-start schema. Idempotent; never drops existing data.
CREATE TABLE IF NOT EXISTS guild_configs (
  guild_id BIGINT PRIMARY KEY,
  enabled BOOLEAN NOT NULL DEFAULT TRUE,
  log_channel_id BIGINT,
  welcome_channel_id BIGINT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS members (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  username TEXT,
  xp BIGINT NOT NULL DEFAULT 0 CHECK (xp >= 0),
  level INTEGER NOT NULL DEFAULT 0 CHECK (level >= 0),
  coins NUMERIC NOT NULL DEFAULT 500 CHECK (coins >= 0),
  bank_balance NUMERIC NOT NULL DEFAULT 0 CHECK (bank_balance >= 0),
  last_xp_at TIMESTAMPTZ,
  last_game_at TIMESTAMPTZ,
  joined_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS wallet_operations (
  guild_id BIGINT NOT NULL,
  operation_key TEXT NOT NULL,
  operation_type TEXT NOT NULL,
  actor_id BIGINT NOT NULL,
  subject_id BIGINT,
  amount NUMERIC NOT NULL CHECK (amount > 0),
  item_key TEXT,
  result_delta NUMERIC,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (guild_id, operation_key)
);
CREATE TABLE IF NOT EXISTS coin_ledger (
  id BIGSERIAL PRIMARY KEY,
  guild_id BIGINT NOT NULL,
  actor_id BIGINT NOT NULL,
  subject_id BIGINT,
  amount NUMERIC NOT NULL CHECK (amount > 0),
  entry_type TEXT NOT NULL,
  reference TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS inventory (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  item_key TEXT NOT NULL,
  quantity INTEGER NOT NULL DEFAULT 0 CHECK (quantity >= 0),
  PRIMARY KEY (guild_id, user_id, item_key)
);
CREATE TABLE IF NOT EXISTS streaks (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  current_days INTEGER NOT NULL DEFAULT 0,
  best_days INTEGER NOT NULL DEFAULT 0,
  last_checkin DATE,
  PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS achievements (
  key TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS member_achievements (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  achievement_key TEXT NOT NULL REFERENCES achievements(key),
  unlocked_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (guild_id, user_id, achievement_key)
);
CREATE TABLE IF NOT EXISTS moderation_cases (
  id BIGSERIAL PRIMARY KEY,
  guild_id BIGINT NOT NULL,
  target_id BIGINT NOT NULL,
  moderator_id BIGINT NOT NULL,
  action TEXT NOT NULL,
  reason TEXT,
  expires_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS audit_events (
  id BIGSERIAL PRIMARY KEY,
  guild_id BIGINT,
  actor_id BIGINT,
  event_type TEXT NOT NULL,
  payload JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS quest_progress (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  quest_key TEXT NOT NULL,
  period_key TEXT NOT NULL,
  progress INTEGER NOT NULL DEFAULT 0,
  completed_at TIMESTAMPTZ,
  PRIMARY KEY (guild_id, user_id, quest_key, period_key)
);
CREATE TABLE IF NOT EXISTS market_listings (
  id BIGSERIAL PRIMARY KEY,
  guild_id BIGINT NOT NULL,
  seller_id BIGINT NOT NULL,
  item_key TEXT NOT NULL,
  quantity INTEGER NOT NULL CHECK (quantity > 0),
  unit_price NUMERIC NOT NULL CHECK (unit_price > 0),
  expires_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_members_guild_xp ON members(guild_id, xp DESC);
CREATE INDEX IF NOT EXISTS idx_coin_ledger_member ON coin_ledger(guild_id, subject_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_moderation_target ON moderation_cases(guild_id, target_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_market_active ON market_listings(guild_id, expires_at);

-- Safe additive migrations for databases created by earlier NOX V2 builds.
ALTER TABLE members ADD COLUMN IF NOT EXISTS last_game_at TIMESTAMPTZ;
ALTER TABLE wallet_operations ADD COLUMN IF NOT EXISTS item_key TEXT;
ALTER TABLE wallet_operations ADD COLUMN IF NOT EXISTS result_delta NUMERIC;

-- Marketplace escrow state. Items are removed from seller inventory while listed.
ALTER TABLE market_listings ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active';
ALTER TABLE market_listings ADD COLUMN IF NOT EXISTS buyer_id BIGINT;
ALTER TABLE market_listings ADD COLUMN IF NOT EXISTS sold_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_market_status ON market_listings(guild_id,status,created_at DESC);

CREATE TABLE IF NOT EXISTS ai_memories (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  memory_key TEXT NOT NULL,
  memory_value TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY(guild_id,user_id,memory_key)
);
CREATE TABLE IF NOT EXISTS pair_streaks (
  guild_id BIGINT NOT NULL,
  user_low_id BIGINT NOT NULL,
  user_high_id BIGINT NOT NULL,
  current_days INTEGER NOT NULL DEFAULT 0,
  best_days INTEGER NOT NULL DEFAULT 0,
  last_checkin DATE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY(guild_id,user_low_id,user_high_id),
  CHECK(user_low_id < user_high_id)
);
CREATE TABLE IF NOT EXISTS community_streaks (
  guild_id BIGINT PRIMARY KEY,
  current_days INTEGER NOT NULL DEFAULT 0,
  best_days INTEGER NOT NULL DEFAULT 0,
  last_checkin DATE
);
CREATE TABLE IF NOT EXISTS member_titles (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  title_key TEXT NOT NULL,
  title_name TEXT NOT NULL,
  equipped BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY(guild_id,user_id,title_key)
);
CREATE TABLE IF NOT EXISTS trade_offers (
  id BIGSERIAL PRIMARY KEY,
  guild_id BIGINT NOT NULL,
  proposer_id BIGINT NOT NULL,
  recipient_id BIGINT NOT NULL,
  proposer_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
  recipient_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
  status TEXT NOT NULL DEFAULT 'pending',
  expires_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  resolved_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_trade_pending ON trade_offers(guild_id,recipient_id,status,expires_at);
CREATE TABLE IF NOT EXISTS verification_sessions (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  code_hash TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  expires_at TIMESTAMPTZ NOT NULL,
  verified_at TIMESTAMPTZ,
  PRIMARY KEY(guild_id,user_id)
);
ALTER TABLE guild_configs ADD COLUMN IF NOT EXISTS verified_role_id BIGINT;

INSERT INTO achievements(key,title,description) VALUES
 ('first_step','First Step','Reach level 1'),
 ('social_butterfly','Social Butterfly','Reach level 10'),
 ('fire_3','Kindled','Maintain a 3-day Fire Streak'),
 ('fire_7','Burning Bright','Maintain a 7-day Fire Streak'),
 ('fire_14','Two Weeks of Flame','Maintain a 14-day Fire Streak'),
 ('fire_30','Unfading Flame','Maintain a 30-day Fire Streak'),
 ('fire_60','Everlasting Ember','Maintain a 60-day Fire Streak'),
 ('fire_100','One Hundred Suns','Maintain a 100-day Fire Streak')
ON CONFLICT(key) DO NOTHING;
ALTER TABLE trade_offers ADD COLUMN IF NOT EXISTS give_item_key TEXT;
ALTER TABLE trade_offers ADD COLUMN IF NOT EXISTS give_item_qty INTEGER NOT NULL DEFAULT 0;
ALTER TABLE trade_offers ADD COLUMN IF NOT EXISTS give_coins NUMERIC NOT NULL DEFAULT 0;
ALTER TABLE trade_offers ADD COLUMN IF NOT EXISTS want_item_key TEXT;
ALTER TABLE trade_offers ADD COLUMN IF NOT EXISTS want_item_qty INTEGER NOT NULL DEFAULT 0;
ALTER TABLE trade_offers ADD COLUMN IF NOT EXISTS want_coins NUMERIC NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS pair_streak_checkins (
  guild_id BIGINT NOT NULL,
  user_low_id BIGINT NOT NULL,
  user_high_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  checkin_date DATE NOT NULL DEFAULT CURRENT_DATE,
  PRIMARY KEY(guild_id,user_low_id,user_high_id,user_id,checkin_date),
  CHECK(user_low_id < user_high_id),
  CHECK(user_id=user_low_id OR user_id=user_high_id)
);
CREATE TABLE IF NOT EXISTS community_streak_checkins (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  checkin_date DATE NOT NULL DEFAULT CURRENT_DATE,
  PRIMARY KEY(guild_id,user_id,checkin_date)
);

ALTER TABLE guild_configs ADD COLUMN IF NOT EXISTS automod_enabled BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS ai_conversations (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  mode TEXT NOT NULL,
  messages JSONB NOT NULL DEFAULT '[]'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY(guild_id,user_id,mode)
);

CREATE TABLE IF NOT EXISTS moderation_requests (
  id BIGSERIAL PRIMARY KEY,
  guild_id BIGINT NOT NULL,
  target_id BIGINT NOT NULL,
  requested_by BIGINT NOT NULL,
  action TEXT NOT NULL CHECK(action IN ('kick','ban')),
  reason TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','approved','rejected','cancelled','failed','expired')),
  resolved_by BIGINT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  expires_at TIMESTAMPTZ NOT NULL DEFAULT (NOW() + INTERVAL '30 minutes'),
  resolved_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_moderation_requests_pending ON moderation_requests(guild_id,status,expires_at);

-- Upgrade prior NOX V2 drafts to arbitrary-precision Noir Coins while preserving balances.
ALTER TABLE members ALTER COLUMN coins TYPE NUMERIC USING coins::numeric;
ALTER TABLE members ALTER COLUMN coins SET DEFAULT 500;
ALTER TABLE wallet_operations ALTER COLUMN amount TYPE NUMERIC USING amount::numeric;
ALTER TABLE wallet_operations ALTER COLUMN result_delta TYPE NUMERIC USING result_delta::numeric;
ALTER TABLE coin_ledger ALTER COLUMN amount TYPE NUMERIC USING amount::numeric;
ALTER TABLE market_listings ALTER COLUMN unit_price TYPE NUMERIC USING unit_price::numeric;
ALTER TABLE trade_offers ALTER COLUMN give_coins TYPE NUMERIC USING give_coins::numeric;
ALTER TABLE trade_offers ALTER COLUMN want_coins TYPE NUMERIC USING want_coins::numeric;

ALTER TABLE members ADD COLUMN IF NOT EXISTS bank_balance NUMERIC NOT NULL DEFAULT 0 CHECK (bank_balance >= 0);
CREATE TABLE IF NOT EXISTS economy_cooldowns (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  action TEXT NOT NULL,
  last_used TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY(guild_id,user_id,action)
);

CREATE TABLE IF NOT EXISTS seasons (
  id BIGSERIAL PRIMARY KEY,
  guild_id BIGINT NOT NULL,
  name TEXT NOT NULL,
  starts_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  ends_at TIMESTAMPTZ NOT NULL,
  status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','ended')),
  created_by BIGINT NOT NULL,
  ended_at TIMESTAMPTZ,
  CHECK(ends_at > starts_at)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active_season_per_guild ON seasons(guild_id) WHERE status='active';
CREATE TABLE IF NOT EXISTS season_xp (
  guild_id BIGINT NOT NULL,
  season_id BIGINT NOT NULL REFERENCES seasons(id),
  user_id BIGINT NOT NULL,
  xp BIGINT NOT NULL DEFAULT 0 CHECK(xp >= 0),
  PRIMARY KEY(guild_id,season_id,user_id)
);


-- NOX-managed moderators are granted and revoked only by the configured Super Admin.
CREATE TABLE IF NOT EXISTS nox_moderators (
  guild_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  granted_by BIGINT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY(guild_id,user_id)
);
CREATE INDEX IF NOT EXISTS idx_nox_moderators_guild ON nox_moderators(guild_id,created_at);

-- Phase 2 AI: adaptive numeric profile, private memories and resumable DeepTalk.
CREATE TABLE IF NOT EXISTS ai_user_profiles (
  user_id BIGINT PRIMARY KEY,
  username TEXT NOT NULL DEFAULT 'Discord user',
  formality DOUBLE PRECISION NOT NULL DEFAULT 0.4 CHECK(formality BETWEEN 0 AND 1),
  verbosity DOUBLE PRECISION NOT NULL DEFAULT 0.4 CHECK(verbosity BETWEEN 0 AND 1),
  humor DOUBLE PRECISION NOT NULL DEFAULT 0.5 CHECK(humor BETWEEN 0 AND 1),
  emoji DOUBLE PRECISION NOT NULL DEFAULT 0.3 CHECK(emoji BETWEEN 0 AND 1),
  samples INTEGER NOT NULL DEFAULT 0 CHECK(samples >= 0),
  auto_memory BOOLEAN NOT NULL DEFAULT TRUE,
  initiative_enabled BOOLEAN NOT NULL DEFAULT FALSE,
  last_interaction_at TIMESTAMPTZ,
  last_initiative_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS personal_memories (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL,
  content TEXT NOT NULL CHECK(char_length(content) BETWEEN 3 AND 300),
  category TEXT NOT NULL DEFAULT 'fact' CHECK(category IN ('fact','preference','goal','event')),
  importance SMALLINT NOT NULL DEFAULT 3 CHECK(importance BETWEEN 1 AND 5),
  source TEXT NOT NULL DEFAULT 'manual' CHECK(source IN ('manual','auto')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  last_used_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_personal_memories_unique ON personal_memories(user_id,LOWER(content));
CREATE INDEX IF NOT EXISTS idx_personal_memories_user ON personal_memories(user_id,importance DESC,created_at DESC);

CREATE TABLE IF NOT EXISTS deeptalk_sessions (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL,
  channel_id BIGINT NOT NULL,
  guild_id BIGINT,
  topic TEXT,
  origin TEXT NOT NULL DEFAULT 'user' CHECK(origin IN ('user','wake','initiative')),
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  last_active_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  ended_at TIMESTAMPTZ,
  turn_count INTEGER NOT NULL DEFAULT 0 CHECK(turn_count >= 0),
  summary TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_deeptalk_one_active_user ON deeptalk_sessions(user_id) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_deeptalk_user_history ON deeptalk_sessions(user_id,ended_at DESC);
CREATE INDEX IF NOT EXISTS idx_deeptalk_idle ON deeptalk_sessions(last_active_at) WHERE ended_at IS NULL;

CREATE TABLE IF NOT EXISTS deeptalk_messages (
  id BIGSERIAL PRIMARY KEY,
  session_id BIGINT NOT NULL REFERENCES deeptalk_sessions(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK(role IN ('user','model')),
  content TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_deeptalk_messages_session ON deeptalk_messages(session_id,id);

CREATE TABLE IF NOT EXISTS ai_usage (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL,
  model TEXT NOT NULL,
  prompt_chars INTEGER NOT NULL,
  response_chars INTEGER NOT NULL,
  ok BOOLEAN NOT NULL,
  latency_ms INTEGER NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ai_usage_created ON ai_usage(created_at DESC);

-- Supabase PostgREST roles receive no table policies; the bot connects through the DB owner/session pooler.
ALTER TABLE guild_configs ENABLE ROW LEVEL SECURITY;
ALTER TABLE members ENABLE ROW LEVEL SECURITY;
ALTER TABLE wallet_operations ENABLE ROW LEVEL SECURITY;
ALTER TABLE coin_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE inventory ENABLE ROW LEVEL SECURITY;
ALTER TABLE streaks ENABLE ROW LEVEL SECURITY;
ALTER TABLE achievements ENABLE ROW LEVEL SECURITY;
ALTER TABLE member_achievements ENABLE ROW LEVEL SECURITY;
ALTER TABLE moderation_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_memories ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_conversations ENABLE ROW LEVEL SECURITY;
ALTER TABLE market_listings ENABLE ROW LEVEL SECURITY;
ALTER TABLE trade_offers ENABLE ROW LEVEL SECURITY;
ALTER TABLE pair_streaks ENABLE ROW LEVEL SECURITY;
ALTER TABLE pair_streak_checkins ENABLE ROW LEVEL SECURITY;
ALTER TABLE community_streaks ENABLE ROW LEVEL SECURITY;
ALTER TABLE community_streak_checkins ENABLE ROW LEVEL SECURITY;
ALTER TABLE quest_progress ENABLE ROW LEVEL SECURITY;
ALTER TABLE moderation_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE economy_cooldowns ENABLE ROW LEVEL SECURITY;
ALTER TABLE seasons ENABLE ROW LEVEL SECURITY;
ALTER TABLE season_xp ENABLE ROW LEVEL SECURITY;
ALTER TABLE member_titles ENABLE ROW LEVEL SECURITY;
ALTER TABLE verification_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE nox_moderators ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_user_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE personal_memories ENABLE ROW LEVEL SECURITY;
ALTER TABLE deeptalk_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE deeptalk_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_usage ENABLE ROW LEVEL SECURITY;

-- Keep owner inventory quantities effectively unbounded; application code casts to Python int.
ALTER TABLE inventory ALTER COLUMN quantity TYPE NUMERIC USING quantity::NUMERIC;
CREATE TABLE IF NOT EXISTS daily_checkin_events (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    checkin_date DATE NOT NULL DEFAULT CURRENT_DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (guild_id, user_id, checkin_date)
);

CREATE INDEX IF NOT EXISTS idx_daily_checkin_events_date
    ON daily_checkin_events (guild_id, checkin_date);
