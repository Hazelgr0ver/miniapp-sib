-- Migration 002: add uid and account_type to slave_accounts,
--                make access_key / private_key optional.

ALTER TABLE slave_accounts
  ADD COLUMN IF NOT EXISTS uid          TEXT,
  ADD COLUMN IF NOT EXISTS account_type TEXT NOT NULL DEFAULT 'slave'
      CHECK (account_type IN ('master', 'slave')),
  ALTER COLUMN access_key  DROP NOT NULL,
  ALTER COLUMN private_key DROP NOT NULL;

-- Enforce: at most one master account per user
CREATE UNIQUE INDEX IF NOT EXISTS idx_slave_accounts_one_master
  ON slave_accounts (user_id)
  WHERE account_type = 'master';
