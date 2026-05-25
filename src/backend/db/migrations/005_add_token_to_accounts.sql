-- Migration 005: add MEXC WEB-token column to slave_accounts
ALTER TABLE slave_accounts ADD COLUMN IF NOT EXISTS token TEXT;
