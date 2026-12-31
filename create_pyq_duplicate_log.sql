-- pyq_duplicate_log: one row per PYQ question marked duplicate by hand from a pending-review
-- card (admin-pyq-preview.html's "Mark duplicate" button, /admin/pyq-mark-duplicate in
-- server.py). Separate from the existing "Reject (duplicate)" flow in the Find Duplicates /
-- Contractor Queue Duplicates views, which never writes here. Safe to run before or after
-- deploying: until this table exists the server's inserts just fail silently (logged, never
-- raised) and the reject itself still goes ahead; the payout table's "Duplicates (marked)"
-- column reads 0 until it's run. Safe to re-run.

create table if not exists public.pyq_duplicate_log (
  id uuid primary key default gen_random_uuid(),
  pyq_id uuid not null,
  uploader text null,
  marked_by text null,
  marked_at timestamptz not null default now(),
  reverted_at timestamptz null,
  note text null
);

-- One active (not yet reverted) mark per question -- re-marking an already-marked row is a
-- no-op at the application level, and this is the DB-level backstop against a race doing it
-- twice. Does not block ever re-marking the same question again after a revert.
create unique index if not exists pyq_duplicate_log_active_pyq_id_idx
  on public.pyq_duplicate_log (pyq_id) where reverted_at is null;

-- Per-uploader payout lookups (admin_contractor_tally's active-count query).
create index if not exists pyq_duplicate_log_uploader_marked_idx
  on public.pyq_duplicate_log (uploader, marked_at);

-- Internal telemetry: service-role only, same as pyq_delete_log -- no anon/authenticated policy.
alter table public.pyq_duplicate_log enable row level security;

-- Handy afterwards: all-time active marks per uploader.
-- select uploader, count(*) from public.pyq_duplicate_log where reverted_at is null group by 1 order by 2 desc;
