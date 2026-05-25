-- Migration 003: add proxy column to slave_accounts
ALTER TABLE slave_accounts
  ADD COLUMN IF NOT EXISTS proxy TEXT;
