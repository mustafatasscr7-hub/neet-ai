-- Backs server.py's multi-worker support (UVICORN_WORKERS > 1): with several uvicorn worker
-- processes behind one Railway instance, a request can land on a different process than the one
-- that started a background job or is mid-way through a check-then-insert, so purely in-memory
-- state (_scan_jobs, _pdf_live_jobs, _ncert_content_previews, _mock_add_locks, all in server.py)
-- stops being visible to every caller. These two tables give that state a place any worker can
-- read/write. server.py falls back to its old in-memory-only behavior (same as before this file
-- existed) wherever either table is missing, so it is safe to deploy the server.py change before
-- running this SQL -- just run it before setting UVICORN_WORKERS above 1.
--
-- admin_jobs: a generic small-state table for background admin jobs (PDF scan jobs, the
-- processed_pdf_id -> live-job-kind mapping, NCERT content preview metadata). Never holds large
-- binary payloads (e.g. a PDF's raw bytes) -- those stay on local disk or in-memory on whichever
-- worker is handling that upload, which this table's own `payload` never needs to duplicate.
--
-- mock_locks: a short-lived lease row per name, used both as the cross-worker version of the
-- in-process "one mock test at a time" add-question lock, and as a generic "only one worker runs
-- this" election for startup tasks (the stuck-processed-pdfs repair, the GeoIP DB download) --
-- see server.py's _claim_startup_task. expires_at is always in the near future (30s-10min out,
-- depending on caller) so a worker that crashes mid-lock can never deadlock everyone else; it just
-- waits out the lease.
--
-- Safe to run more than once (every statement is guarded). RLS is enabled with no policies, same
-- as every other admin-only table here -- reachable only through server.py's own service-role key.

create table if not exists public.admin_jobs (
  id text primary key,
  kind text not null,
  status text not null,
  payload jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  expires_at timestamptz not null
);

create index if not exists idx_admin_jobs_kind on public.admin_jobs (kind);
create index if not exists idx_admin_jobs_expires_at on public.admin_jobs (expires_at);

alter table public.admin_jobs enable row level security;

create table if not exists public.mock_locks (
  mock_name text primary key,
  locked_by text not null,
  expires_at timestamptz not null
);

create index if not exists idx_mock_locks_expires_at on public.mock_locks (expires_at);

alter table public.mock_locks enable row level security;

-- ============================== checks ==============================
-- Expect both tables to exist with 0 rows (brand new).
select 'admin_jobs' as table_name, count(*) from public.admin_jobs
union all
select 'mock_locks', count(*) from public.mock_locks;
