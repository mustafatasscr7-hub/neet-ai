-- mock_delete_log: one row per "Delete mock" action (admin-pyq-preview.html's Mocks panel,
-- POST /admin/mock-exams/delete in server.py). Records who deleted a mock, when, its mock_name,
-- and how many questions/approved questions it had -- no question text, no student data.
-- Same reasoning and shape as pyq_delete_log.sql/ncert_chapter_log.sql: safe to run before or
-- after deploying -- until it exists the server's insert just fails silently (printed to the
-- server log) and the delete itself still goes ahead unaffected. Safe to re-run.

create table if not exists public.mock_delete_log (
  id uuid primary key default gen_random_uuid(),
  mock_name text not null,
  deleted_by text,
  questions_count int not null default 0,
  approved_count int not null default 0,
  deleted_at timestamptz not null default now()
);

create index if not exists mock_delete_log_mock_name_idx
  on public.mock_delete_log (mock_name, deleted_at);

-- Internal telemetry: service-role only, same lockdown as pyq_delete_log/ncert_chapter_log --
-- no anon/authenticated policy.
alter table public.mock_delete_log enable row level security;

-- Handy afterwards: every mock ever deleted, newest first.
-- select mock_name, deleted_by, questions_count, approved_count, deleted_at
-- from public.mock_delete_log order by deleted_at desc;
