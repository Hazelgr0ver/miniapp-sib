-- Migration 001: initial schema
-- PostgreSQL

CREATE EXTENSION IF NOT EXISTS "pgcrypto";  -- for gen_random_uuid()

-- ---------------------------------------------------------------------------
-- Users
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    telegram_id   BIGINT      NOT NULL,
    password_hash TEXT        NOT NULL,
    status        TEXT        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'blocked')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    token         TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_users_telegram_id ON users (telegram_id);
CREATE INDEX        IF NOT EXISTS idx_users_token       ON users (token) WHERE token IS NOT NULL;

-- ---------------------------------------------------------------------------
-- Slave accounts
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS slave_accounts (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    uuid        UUID NOT NULL DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    access_key  TEXT NOT NULL,
    private_key TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_slave_accounts_user_id ON slave_accounts (user_id);

-- ---------------------------------------------------------------------------
-- Signal  (входящие сигналы с MEXC через WebSocket master-аккаунта)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS signals (
    id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id       UUID        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    symbol        TEXT        NOT NULL,
    side          TEXT        NOT NULL CHECK (side IN ('buy', 'sell')),
    type          TEXT        NOT NULL CHECK (type IN ('market', 'limit')),
    price         NUMERIC(24, 8),
    quantity      NUMERIC(24, 8),
    status        TEXT,
    external_id   TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    order_id      TEXT,
    position_id   TEXT,
    vol           NUMERIC(24, 8),
    deal_avg_price NUMERIC(24, 8),
    deal_vol      NUMERIC(24, 8),
    state         INTEGER,
    leverage      INTEGER,
    profit        NUMERIC(24, 8),
    total_fee     NUMERIC(24, 8),
    fee_currency  TEXT
);

CREATE INDEX IF NOT EXISTS idx_signals_user_id ON signals (user_id);
CREATE INDEX IF NOT EXISTS idx_signals_symbol  ON signals (symbol);

-- ---------------------------------------------------------------------------
-- Orders  (исходящие ордера на slave-аккаунты)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS orders (
    id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    master_user_id  UUID        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    slave_user_id   UUID        NOT NULL REFERENCES slave_accounts (id) ON DELETE CASCADE,
    symbol          TEXT        NOT NULL,
    side            TEXT        NOT NULL CHECK (side IN ('buy', 'sell')),
    type            TEXT        NOT NULL CHECK (type IN ('market', 'limit')),
    price           NUMERIC(24, 8),
    quantity        NUMERIC(24, 8),
    status          TEXT,
    external_id     TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    order_id        TEXT,
    position_id     TEXT,
    vol             NUMERIC(24, 8),
    deal_avg_price  NUMERIC(24, 8),
    deal_vol        NUMERIC(24, 8),
    state           INTEGER,
    leverage        INTEGER,
    profit          NUMERIC(24, 8),
    total_fee       NUMERIC(24, 8),
    fee_currency    TEXT
);

CREATE INDEX IF NOT EXISTS idx_orders_master_user_id ON orders (master_user_id);
CREATE INDEX IF NOT EXISTS idx_orders_slave_user_id  ON orders (slave_user_id);
CREATE INDEX IF NOT EXISTS idx_orders_symbol         ON orders (symbol);

-- ---------------------------------------------------------------------------
-- Outbox events  (transactional outbox pattern)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS outbox_events (
    id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    aggregate_type TEXT        NOT NULL,
    aggregate_id   UUID        NOT NULL,
    event_type     TEXT        NOT NULL,
    payload        JSONB       NOT NULL DEFAULT '{}',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    processed_at   TIMESTAMPTZ
);

-- worker reads: WHERE processed_at IS NULL ORDER BY created_at
CREATE INDEX IF NOT EXISTS idx_outbox_unprocessed
    ON outbox_events (created_at)
    WHERE processed_at IS NULL;
