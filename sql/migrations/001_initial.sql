-- Migration 001: Initial schema
-- Idempotent: uses IF NOT EXISTS throughout.
-- To apply: psql $DATABASE_URL -f sql/migrations/001_initial.sql

\i sql/init.sql
