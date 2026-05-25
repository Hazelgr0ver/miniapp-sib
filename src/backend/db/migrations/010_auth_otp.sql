-- OTP-сессии (хранятся в БД согласно ТЗ)
CREATE TABLE IF NOT EXISTS otp_sessions (
    id           UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    telegram_id  BIGINT      NOT NULL,
    otp_code     TEXT        NOT NULL,
    session_id   UUID        NOT NULL DEFAULT gen_random_uuid(),
    expires_at   TIMESTAMPTZ NOT NULL,
    attempts_left INT        NOT NULL DEFAULT 5,
    used         BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_otp_telegram_id ON otp_sessions (telegram_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_otp_session_id ON otp_sessions (session_id);

-- Refresh-токены с поддержкой ротации
CREATE TABLE IF NOT EXISTS refresh_tokens (
    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    jti         UUID        NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    user_id     UUID        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    session_id  UUID        NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL,
    revoked     BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_refresh_jti     ON refresh_tokens (jti);
CREATE INDEX IF NOT EXISTS idx_refresh_user_id ON refresh_tokens (user_id);

-- Добавляем роль пользователя (если колонки ещё нет)
ALTER TABLE users ADD COLUMN IF NOT EXISTS role            TEXT DEFAULT 'user';
ALTER TABLE users ADD COLUMN IF NOT EXISTS organization_id UUID;

-- Лог авторизаций
CREATE TABLE IF NOT EXISTS auth_log (
    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    telegram_id BIGINT,
    user_id     UUID,
    event_type  TEXT        NOT NULL,  -- otp_requested | otp_success | otp_failed | otp_blocked | token_refreshed | logout
    detail      TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_auth_log_telegram_id ON auth_log (telegram_id);
CREATE INDEX IF NOT EXISTS idx_auth_log_user_id     ON auth_log (user_id);
