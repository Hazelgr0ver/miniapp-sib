-- Migration 004: remove access_key and private_key from slave_accounts
-- API keys are not required for the business logic

ALTER TABLE slave_accounts
  DROP COLUMN IF EXISTS access_key,
  DROP COLUMN IF EXISTS private_key;
