-- Migration 006: fills and closed_positions tables

-- ---------------------------------------------------------------------------
-- Fills  (отдельные исполнения/частичные сделки по ордеру)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS fills (
    id           UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      UUID        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    wallet_name  TEXT        NOT NULL,          -- "master" / имя slave
    symbol       TEXT        NOT NULL,
    side         INTEGER     NOT NULL,          -- 1 open long, 2 close short, 3 open short, 4 close long
    qty          NUMERIC(24, 8) NOT NULL,
    price        NUMERIC(24, 8) NOT NULL,
    fee          NUMERIC(24, 8) NOT NULL DEFAULT 0,
    fill_id      TEXT,                          -- биржевой ID исполнения (дедуп)
    ts           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_fills_fill_id
    ON fills (fill_id) WHERE fill_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_fills_user_id ON fills (user_id);
CREATE INDEX IF NOT EXISTS idx_fills_symbol  ON fills (symbol);

-- ---------------------------------------------------------------------------
-- Closed positions  (закрытые позиции с realized PnL)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS closed_positions (
    id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id       UUID        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    wallet_name   TEXT        NOT NULL,
    symbol        TEXT        NOT NULL,
    direction     TEXT        NOT NULL CHECK (direction IN ('LONG', 'SHORT')),
    qty_closed    NUMERIC(24, 8) NOT NULL,
    entry_avg     NUMERIC(24, 8) NOT NULL,
    exit_avg      NUMERIC(24, 8) NOT NULL,
    realized_pnl  NUMERIC(24, 8) NOT NULL,
    fees          NUMERIC(24, 8) NOT NULL DEFAULT 0,
    roi           NUMERIC(10, 4),               -- в процентах, если известен leverage
    closed_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_closed_positions_user_id ON closed_positions (user_id);
CREATE INDEX IF NOT EXISTS idx_closed_positions_symbol  ON closed_positions (symbol);
