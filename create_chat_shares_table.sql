-- Public chat sharing (snapshot links), modelled on Claude's own "Share" feature. A share is a
-- frozen COPY of a chat at the moment it was shared (or last updated) -- never a live view of the
-- chat table -- so later messages in the real chat stay private until the owner explicitly hits
-- "Update shared chat" again.
--
-- id is NOT a serial/uuid-from-gen_random_uuid() primary key on purpose: server.py generates it
-- itself via secrets.token_urlsafe(16) before the insert, the same unguessable-token shape as
-- every other public, unauthenticated lookup key in this app (password reset tokens, etc) rather
-- than a sequential/predictable id a stranger could enumerate.
--
-- Purely additive: no existing table/column/row is touched. Safe to run once in the Supabase SQL
-- editor. server.py treats every query against this table as best-effort -- if this migration
-- hasn't been run yet, PostgREST's "table not found" response is caught and the sharing
-- endpoints answer with a plain 503 instead of a 500.
CREATE TABLE IF NOT EXISTS chat_shares (
  id text PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  chat_id uuid NOT NULL,
  title text,
  snapshot jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  revoked_at timestamptz,
  view_count integer NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS chat_shares_user_id_idx ON chat_shares (user_id);
CREATE INDEX IF NOT EXISTS chat_shares_chat_id_idx ON chat_shares (chat_id);

-- No policies added -- locked down for anon/authenticated by default, same pattern as
-- active_sessions and every other sensitive table in this app. The backend only ever reads/
-- writes this table with the service-role key (ADMIN_HEADERS), which bypasses RLS entirely --
-- including for the public, logged-out GET /public/shares/{id} route, which does its own
-- revoked_at/ownership-free lookup in application code rather than relying on a policy.
ALTER TABLE chat_shares ENABLE ROW LEVEL SECURITY;

-- Atomic view-count bump for the public share page -- a plain read-then-PATCH from server.py
-- would lose increments under concurrent viewers (two requests reading the same stale count and
-- writing back the same "+1" value). Mirrors this codebase's existing increment_bonus_tokens/
-- increment_daily_usage RPCs (see referral_program_migration.sql) rather than inventing a new
-- shape. Silently a no-op if the id doesn't exist (revoked/unknown) -- the caller has already
-- decided whether to 404 before ever reaching this call.
CREATE OR REPLACE FUNCTION increment_share_view_count(p_share_id text)
RETURNS void
LANGUAGE sql
AS $$
  UPDATE chat_shares SET view_count = view_count + 1 WHERE id = p_share_id;
$$;
