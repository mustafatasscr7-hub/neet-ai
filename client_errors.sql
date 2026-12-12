-- Lightweight client-error reports from the apps (first use: the mobile app's native markdown
-- renderer flagging content it couldn't render). To apply: run this whole file once in the
-- Supabase SQL editor. Not run automatically -- server.py's POST /client-errors will simply log
-- the insert failure and keep going (it still sends the Telegram alert either way) until this is
-- applied.
--
-- No FK on user_id: the reporting endpoint takes no auth (errors matter even before/without a
-- session), so user_id is whatever the client claims, not a verified identity.
--
-- RLS is enabled with NO policies, same lockdown as the other student-adjacent tables: every
-- real read/write goes through server.py using the service-role key, which bypasses RLS entirely,
-- so a client's anon-key session can never read or write this table directly.

create table if not exists client_errors (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  platform text,
  context text,
  message text,
  snippet text,
  user_id text
);

create index if not exists client_errors_created_at_idx
  on client_errors (created_at desc);

alter table client_errors enable row level security;

revoke all on client_errors from anon, authenticated;
