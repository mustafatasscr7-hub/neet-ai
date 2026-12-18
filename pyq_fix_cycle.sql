-- Fix-cycle tracking for the pyq table (shared by pyq and mock rows).
-- fix_count: how many times admin has sent this question to needs_fix (never decremented).
-- resubmitted_at: set when the contractor (or admin, editing directly) saves a needs_fix
--   correction and the row goes back to pending -- cleared the next time admin approves,
--   rejects, or sends it to needs_fix again.
-- last_fix_at: set at the same moment resubmitted_at is set, but never cleared afterward --
--   a durable "last fixed on" timestamp that survives whatever the admin does next.
-- No backfill: every existing row simply starts at fix_count=0 / both timestamps null.
alter table pyq add column if not exists fix_count int not null default 0;
alter table pyq add column if not exists resubmitted_at timestamptz;
alter table pyq add column if not exists last_fix_at timestamptz;
