CREATE TABLE IF NOT EXISTS trading_settings (
    user_id            UUID PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
    leverage           TEXT NOT NULL DEFAULT '1',
    amount             TEXT NOT NULL DEFAULT '10',
    delay_seconds      TEXT NOT NULL DEFAULT '5',
    tpsl_percent       TEXT NOT NULL DEFAULT '5',
    default_leverage   TEXT NOT NULL DEFAULT '1',
    default_amount     TEXT NOT NULL DEFAULT '10',
    default_delay      TEXT NOT NULL DEFAULT '5',
    default_tpsl       TEXT NOT NULL DEFAULT '5',
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);