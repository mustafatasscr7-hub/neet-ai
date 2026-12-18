-- Adds "Specific people" sharing (Claude-style Private/Specific people/Public) on top of the
-- existing chat_shares table. Purely additive: no existing row, column or table is touched, and
-- every existing share keeps working exactly as before (visibility defaults to 'public', which
-- is this app's only behavior until today). Safe to run once in the Supabase SQL editor.
--
-- server.py treats a missing visibility column / missing chat_share_invites table the same way
-- it already treats a missing chat_shares table: caught, logged, answered with a plain 503
-- instead of a 500 if this migration hasn't been run yet (see _share_db_error).

-- 'public' (today's only mode) or 'people' (owner-curated invite list, below). Not a CHECK
-- constraint on purpose -- every other constraint in this app's share feature lives in server.py,
-- not the schema, and a CHECK here would need its own idempotent DO-block to stay safe to re-run.
ALTER TABLE chat_shares ADD COLUMN IF NOT EXISTS visibility text NOT NULL DEFAULT 'public';

-- One row per invited email per share. Emails are always lowercased by server.py before they
-- ever reach here, so the UNIQUE constraint below can't be bypassed by case alone (same reasoning
-- as Supabase auth's own email uniqueness). ON DELETE CASCADE means removing a chat_shares row
-- (the account-deletion path's eventual hard delete, via its own ON DELETE CASCADE from
-- auth.users) always takes its invites with it; the far more common soft-revoke path (unsharing,
-- a deleted chat, the orphaned-share cleanup job) deletes matching invite rows explicitly in
-- server.py instead, since a revoke never deletes the chat_shares row itself.
CREATE TABLE IF NOT EXISTS chat_share_invites (
  id bigserial PRIMARY KEY,
  share_id text NOT NULL REFERENCES chat_shares(id) ON DELETE CASCADE,
  email text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (share_id, email)
);

CREATE INDEX IF NOT EXISTS chat_share_invites_share_id_idx ON chat_share_invites (share_id);

-- No policies -- locked down for anon/authenticated by default, same default-deny pattern as
-- chat_shares itself and active_sessions. server.py only ever reads/writes this with the
-- service-role key (ADMIN_HEADERS), which bypasses RLS entirely.
ALTER TABLE chat_share_invites ENABLE ROW LEVEL SECURITY;
