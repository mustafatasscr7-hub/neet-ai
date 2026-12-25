-- ================================================================================================
-- NEET-AI staging database schema
-- ================================================================================================
-- Recreates the production database structure on an EMPTY Supabase project, for the `staging`
-- branch. Run this whole file ONCE, top to bottom, in that project's SQL editor (Supabase
-- dashboard -> SQL Editor -> New query -> paste -> Run). Every statement is written to be safe to
-- run once on an empty database -- it does not touch, and was never run against, production.
--
-- SCRIPT ORDER
-- Below the two `create extension` lines and a block of RECONSTRUCTED foundational tables (see
-- next section), this file is the repo's 91 root-level *.sql files concatenated in the exact
-- chronological order they were added to this repo's git history (reproduced with
-- `git log --diff-filter=A --name-only --reverse -- '*.sql'`), each under its own
-- `-- ===== <original filename> =====` marker so every statement below is traceable back to its
-- source file. That order matters: several later files assume an earlier file's table/column/
-- function already exists (e.g. add_rolling_cooldown.sql's ALTERs need usage_log/guest_usage_log,
-- which only this file's reconstructed section provides on a fresh database).
--
-- RECONSTRUCTED FOUNDATIONAL TABLES -- READ THIS
-- 15 tables (user_plan, chats, user_streaks, usage_log, guest_usage_log, pyq, mock_results,
-- saved_questions, question_reports, answer_cache, embedding_cache, max_usage_alerts,
-- personalised_test_sets, pyq_dismissed_duplicates, ncert_content) plus 2 RPC functions
-- (increment_daily_usage, increment_guest_usage) predate this repo's SQL-migration convention
-- entirely -- no CREATE script for any of them exists anywhere in this repo's git history, because
-- they were created directly in the Supabase dashboard on the live production project. Every one
-- is reconstructed here from server.py's and the frontend's actual column usage (confirmed by
-- grep, not assumed) -- see the per-table comment directly above each one, a few lines down, for
-- its own confidence level and what evidence backs it. THIS IS A BEST-EFFORT RECONSTRUCTION, NOT A
-- PG_DUMP OF THE LIVE SCHEMA -- verify against the real schema if staging ever behaves differently
-- from production in a way traceable to one of these tables.
--
-- KNOWN GAP, NOT GUESSED AT: `chats` and `saved_questions` are written directly by chat.html /
-- mockresults.html / savedquestions.html using the anon key, which means production almost
-- certainly has an owner-scoped RLS policy for each (`auth.uid() = user_id`, the same shape
-- fix_rls_open_tables.sql already uses below for user_streaks) -- but no SQL file anywhere in this
-- repo's history ever defines one, so none is invented here. Both tables come out of this script
-- RLS-enabled with NO policy, i.e. default-deny for anon/authenticated. Add the real policy by
-- hand (copy it from production's Dashboard -> Authentication -> Policies, or start from the
-- user_streaks pattern) before relying on staging for an end-to-end chat / saved-questions test.
-- See docs/staging.md.
--
-- SKIPPED FILES/PARTS -- full reasons are inline, at each file's own `-- ===== ... =====` marker,
-- a `-- SKIPPED: ...` line in its place. In short: check_pyq_rls.sql (pure diagnostic, no DDL),
-- drop_unused_tables.sql (drops two tables with no CREATE script here, never exist on a fresh DB),
-- cleanup_bad_answer_cache_rows.sql and embedding_cache_dedupe.sql (one-off cleanup of specific
-- historical rows / a VACUUM FULL, no-ops on an empty table), and add_chats_archived_column.sql
-- (a file that once existed in git history but was deleted when its feature was reverted -- marked
-- for traceability only, never actually part of this build). A further 14 files kept their real
-- DDL but had a "PART N: checks" / dashboard-only / diagnostic-SELECT section stripped -- same
-- inline-marker convention. retention_cleanup.sql's manual PART 0 (enable pg_cron/pg_net, add two
-- Vault secrets) is a one-time post-deploy step for staging too -- see docs/staging.md -- and its
-- PART 4 (the live cron.schedule(...) calls) is skipped here because it would hard-fail before
-- that manual step is done, which would break "safe to run once on an empty database".
--
-- No real student/user data is inserted anywhere in this file -- the only `insert` statements left
-- are either placeholder catalog rows with no personal data (neet_exam_dates: two rows, year +
-- NULL "TBD" exam date) or no-op backfills against tables that start empty on a fresh database.

create extension if not exists vector;
create extension if not exists pgcrypto;

-- ============================================================================================
-- RECONSTRUCTED FOUNDATIONAL OBJECTS
-- ============================================================================================
-- Every table and function below predates this repo's SQL-migration convention (the earliest
-- file in the chronological list, lock_down_pyq_rls.sql, already ALTERs/references several of
-- these as if they already exist). They were created directly in the Supabase dashboard on the
-- live production project, so there is no CREATE script for them anywhere in this repo's git
-- history. Each one is reconstructed here from how server.py (and, where noted, the frontend's
-- direct anon-key Supabase calls) actually read and write it as of 2026-12-25 -- confirmed by
-- grep, not assumed. Every later ALTER TABLE ... ADD COLUMN IF NOT EXISTS statement in this file
-- (below, in the real chronological migration order) layers on top of these base shapes exactly
-- as it already did in production, so each reconstruction only needs to cover the columns that
-- existed BEFORE this repo's first migration touched that table.
--
-- VERIFY BEFORE TRUSTING: this is a best-effort reconstruction, not a pg_dump of the live schema.
-- Confidence notes are given per table/function. If staging behaves differently from production
-- in any way traceable to one of these tables, check the live column list first.

-- ---------- public.user_plan ----------
-- Confidence: high. user_id/plan/updated_at all confirmed via server.py's GET (select=plan) and
-- its upsert (Prefer: resolution=merge-duplicates) at /admin/set-plan. referral_program_migration.sql
-- (below, later) ALTERs this table to add first_paid_at, which only makes sense if it already
-- exists here. The `plan` CHECK is NOT separately confirmed in production (server.py never reads
-- a constraint-violation path for it) -- added defensively since every code path only ever
-- treats 'free'/'pro'/'max' as meaningful; relax it if the live table has no such constraint.
create table if not exists public.user_plan (
  user_id uuid primary key references auth.users(id) on delete cascade,
  plan text not null default 'free' check (plan in ('free', 'pro', 'max')),
  updated_at timestamptz not null default now()
);
alter table public.user_plan enable row level security;
-- No policies: service-role only (ADMIN_HEADERS), same convention as every other admin-owned
-- table in this app -- no anon/authenticated access path was found for this table.

-- ---------- public.chats ----------
-- Confidence: high for id/user_id/title/messages/sort_order/is_pinned (all confirmed via
-- chat.html's own direct anon-key insert/update calls: client.from('chats').insert({user_id,
-- title, messages, sort_order}), .update({messages}), .update({title}), .update({is_pinned})).
-- `id` reconstructed as a bigint identity (not uuid) -- chat.html orders/pages chats by
-- "id.asc"/"id.desc" for chronological batching, which only makes sense for a sequential id.
-- `updated_at` confirmed read-only (server.py's GET .../chats?select=id,updated_at); whether it
-- auto-updates via a trigger in production, or is written explicitly on every message save, is
-- NOT confirmed here -- verify this if staging's chat list ever shows stale "last updated" times.
create table if not exists public.chats (
  id bigint generated by default as identity primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  title text,
  messages jsonb not null default '[]'::jsonb,
  sort_order integer,
  is_pinned boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
alter table public.chats enable row level security;
-- IMPORTANT, NOT RECONSTRUCTED: chat.html writes this table directly with the anon-key client
-- (unlike most other student tables in this app, which only server.py's service-role key ever
-- touches), which means production almost certainly has an owner-scoped RLS policy here (same
-- shape as fix_rls_open_tables.sql's user_streaks policies below) -- no SQL file in this repo
-- ever defines one, so none is reconstructed. Without it, this table is default-deny for
-- anon/authenticated on staging and chat.html's direct writes will fail there. Add the real
-- policy (or widen this one) before relying on staging for an end-to-end chat test.

-- ---------- public.user_streaks ----------
-- Confidence: high. All four columns confirmed via chat.html's direct client.from('user_streaks')
-- .select('*')/.insert({user_id, last_activity_date, current_streak, longest_streak})/.update(...).
-- The user_id -> auth.users FK is confirmed by fix_rls_open_tables.sql's own comment ("the column
-- carries a foreign key into auth.users, confirmed via a live FK-violation error").
create table if not exists public.user_streaks (
  user_id uuid primary key references auth.users(id) on delete cascade,
  current_streak integer not null default 0,
  longest_streak integer not null default 0,
  last_activity_date date,
  created_at timestamptz not null default now()
);
alter table public.user_streaks enable row level security;
-- fix_rls_open_tables.sql, already in this file below (chronologically later), adds this table's
-- own-row SELECT/INSERT/UPDATE policies -- it only needs the table to already exist, which this
-- reconstruction now provides.

-- ---------- public.usage_log / public.guest_usage_log ----------
-- Confidence: high. Columns and the (key, usage_date) composite primary key confirmed via
-- _fetch_usage_rows/_check_rolling_cooldown (select "usage_date,tokens_used,limit_reached_at",
-- upsert via the increment_daily_usage/increment_guest_usage RPCs below) and via
-- add_rolling_cooldown.sql's own ALTER (limit_reached_at) later in this file, which only makes
-- sense if these two tables already exist.
create table if not exists public.usage_log (
  user_id uuid not null references auth.users(id) on delete cascade,
  usage_date date not null,
  tokens_used integer not null default 0,
  limit_reached_at timestamptz,
  primary key (user_id, usage_date)
);
alter table public.usage_log enable row level security;

create table if not exists public.guest_usage_log (
  ip text not null,
  usage_date date not null,
  tokens_used integer not null default 0,
  limit_reached_at timestamptz,
  primary key (ip, usage_date)
);
alter table public.guest_usage_log enable row level security;

-- Also foundational and never defined by any SQL file in this repo (called via RPC since before
-- this repo's migration convention started) -- mirrors increment_guest_device_usage's own,
-- confirmed-correct upsert shape from create_guest_device_usage_log.sql exactly.
create or replace function public.increment_daily_usage(p_user_id uuid, p_date date, p_tokens integer)
returns void
language sql
set search_path = public
as $$
  insert into public.usage_log (user_id, usage_date, tokens_used)
  values (p_user_id, p_date, p_tokens)
  on conflict (user_id, usage_date)
  do update set tokens_used = public.usage_log.tokens_used + excluded.tokens_used;
$$;
revoke execute on function public.increment_daily_usage(uuid, date, integer) from public, anon, authenticated;
grant execute on function public.increment_daily_usage(uuid, date, integer) to service_role;

create or replace function public.increment_guest_usage(p_ip text, p_date date, p_tokens integer)
returns void
language sql
set search_path = public
as $$
  insert into public.guest_usage_log (ip, usage_date, tokens_used)
  values (p_ip, p_date, p_tokens)
  on conflict (ip, usage_date)
  do update set tokens_used = public.guest_usage_log.tokens_used + excluded.tokens_used;
$$;
revoke execute on function public.increment_guest_usage(text, date, integer) from public, anon, authenticated;
grant execute on function public.increment_guest_usage(text, date, integer) to service_role;

-- ---------- public.pyq (base) ----------
-- Confidence: high for every column listed. id/year/subject/question/option_a-d/correct_answer/
-- diagram_url/has_diagram/similarity are confirmed by match_pyq's own return shape (first defined
-- in add_diagram_url_to_match_pyq.sql, below); is_active by every match_pyq revision's WHERE
-- clause and by question_reports' "soft-deactivate, not delete" comment; chapter by
-- pyq_perf_index.sql's own index later in this file; source_pdf_filename and the four per-option
-- diagram url columns by pdf_list_stats.sql's own column references later in this file; embedding
-- by every match_pyq revision's "<=> query_embedding" comparison.
--
-- Every later "alter table public.pyq add column if not exists ..." statement in this file
-- (difficulty; uploaded_by/uploaded_at/batch_id/review_status/review_note/reviewed_at/
-- reviewed_by; reject_reason/rejected_at; auto_pass/auto_reasons/auto_checked_at/auto_approved/
-- auto_sampled; language; source/mock_name/mock_position; fix_count/resubmitted_at/last_fix_at;
-- uploader_name) layers on top of this base, in the real chronological order, below.
create table if not exists public.pyq (
  id uuid primary key default gen_random_uuid(),
  year integer,
  subject text not null,
  chapter text,
  question text not null,
  option_a text not null,
  option_b text not null,
  option_c text not null,
  option_d text not null,
  correct_answer text,
  diagram_url text,
  option_a_diagram_url text,
  option_b_diagram_url text,
  option_c_diagram_url text,
  option_d_diagram_url text,
  has_diagram boolean not null default false,
  is_active boolean not null default true,
  embedding vector(1536),
  source_pdf_filename text,
  created_at timestamptz not null default now()
);
alter table public.pyq enable row level security;

-- ---------- public.mock_results (base) ----------
-- Confidence: high. Every column confirmed directly in server.py's _grade_attempt(), the one
-- function that builds and inserts a new row (id pre-assigned from mock_test_attempts.result_id,
-- user_id, score/correct/wrong/skipped/total, time_taken, the three subject_*_score columns,
-- source defaulting to 'mock' except 'personalised'). mock_test_id/mock_name/question_details
-- are added by ALTERs already in this file (add_question_details_to_mock_results.sql,
-- create_mock_tests_tables.sql, mock_exams.sql) and layer on top of this base correctly.
create table if not exists public.mock_results (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  score integer not null default 0,
  correct integer not null default 0,
  wrong integer not null default 0,
  skipped integer not null default 0,
  total integer not null default 0,
  time_taken integer,
  subject_physics_score integer not null default 0,
  subject_chemistry_score integer not null default 0,
  subject_biology_score integer not null default 0,
  source text not null default 'mock',
  created_at timestamptz not null default now()
);
alter table public.mock_results enable row level security;

-- ---------- public.saved_questions ----------
-- Confidence: high. Every column below confirmed via chat.html's and mockresults.html's own
-- direct client.from('saved_questions').insert({...}) calls (identical payload shape in both
-- files) plus savedquestions.html's .select('*')/.delete().eq('id', id) (confirming a distinct
-- own `id` primary key, separate from question_id) and .order('saved_at', ...). question_id is
-- a loose reference-only copy of the source pyq.id (text, not a declared FK -- a saved question
-- must survive the original pyq row being edited or deleted).
create table if not exists public.saved_questions (
  id bigint generated by default as identity primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  question_id text,
  question text not null,
  option_a text,
  option_b text,
  option_c text,
  option_d text,
  correct_answer text,
  diagram_url text,
  option_a_diagram_url text,
  option_b_diagram_url text,
  option_c_diagram_url text,
  option_d_diagram_url text,
  subject text,
  chapter text,
  year integer,
  source text,
  saved_at timestamptz not null default now()
);
alter table public.saved_questions enable row level security;
-- IMPORTANT, NOT RECONSTRUCTED: same gap as `chats` above -- chat.html/mockresults.html/
-- savedquestions.html all write and read this table directly with the anon-key client, which
-- means production needs an owner-scoped RLS policy this repo never defines in SQL. Without it,
-- this table is default-deny on staging. Add the real policy before relying on Saved Questions
-- end-to-end on staging.

-- ---------- public.question_reports (base) ----------
-- Confidence: high. id/pyq_id/user_id/reason/optional_note/resolved/created_at all confirmed via
-- server.py's report_payload dict and the REPORT_REASONS constant (matches the CHECK constraint
-- exactly). user_id nullable per anonymise_referrals_diagram_reports.sql's later ALTER (which
-- drops a NOT NULL that must have existed on the live table at some point) -- reconstructed as
-- nullable directly here instead, since that ALTER is a no-op either way once applied after this.
-- solution_open_at_report is added by add_solution_open_to_question_reports.sql, already in this
-- file below, and layers on top correctly.
create table if not exists public.question_reports (
  id uuid primary key default gen_random_uuid(),
  pyq_id uuid not null,
  user_id uuid,
  reason text not null check (reason in ('wrong_answer', 'unclear', 'diagram_issue', 'duplicate', 'other', 'solution_wrong')),
  optional_note text,
  resolved boolean not null default false,
  created_at timestamptz not null default now()
);
alter table public.question_reports enable row level security;

-- ---------- public.answer_cache (base) ----------
-- Confidence: high. `id` (distinct uuid primary key, separate from question_hash) confirmed by
-- cleanup_bad_answer_cache_rows.sql's own "where id in (<uuid>, ...)" deletes, later in this file
-- (skipped there as a one-off, but the column reference itself is real). question_hash/answer/
-- alternate_method/created_at confirmed via _answer_cache_store()'s own upsert payload.
-- prompt_version/language/answer_style and the unique index on question_hash are added by
-- answer_cache_versioning.sql, already in this file below, and layer on top correctly.
create table if not exists public.answer_cache (
  id uuid primary key default gen_random_uuid(),
  question_hash text not null,
  answer text not null,
  alternate_method text,
  created_at timestamptz not null default now()
);
alter table public.answer_cache enable row level security;

-- ---------- public.embedding_cache ----------
-- Confidence: very high -- embedding_cache_dedupe.sql's own comment (later in this file, skipped
-- there as a one-off maintenance script, but its documentation is reused here) states the live
-- table has "exactly 4 columns": id uuid pk, question_hash text, embedding vector(1536), and
-- created_at as `timestamp without time zone` specifically (NOT timestamptz, unlike every other
-- table in this app) -- reproduced exactly as documented, not "corrected" to timestamptz.
create table if not exists public.embedding_cache (
  id uuid primary key default gen_random_uuid(),
  question_hash text,
  embedding vector(1536),
  created_at timestamp without time zone not null default now()
);
alter table public.embedding_cache enable row level security;

-- ---------- public.max_usage_alerts ----------
-- Confidence: medium. user_id/usage_date/tokens_used/tier/action_taken all confirmed via
-- log_max_usage_alert()'s own insert payload; created_at confirmed via retention_cleanup.sql's
-- own index on it, later in this file. NOT reconstructed: any unique constraint. server.py writes
-- with "Prefer: resolution=ignore-duplicates" but no on_conflict target, which Postgres/PostgREST
-- only honours against an existing unique/exclusion constraint -- if the live table has one (most
-- likely on (user_id, usage_date) or (user_id, usage_date, tier)) and this reconstruction omits
-- it, staging will simply accumulate duplicate alert rows instead of deduplicating them. Low
-- impact either way (this table is read-only analytics, nothing enforces against it), but verify
-- if alert counts ever need to be exact on staging.
create table if not exists public.max_usage_alerts (
  id bigint generated by default as identity primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  usage_date date not null,
  tokens_used integer,
  tier text,
  action_taken text,
  created_at timestamptz not null default now()
);
alter table public.max_usage_alerts enable row level security;

-- ---------- public.personalised_test_sets ----------
-- Confidence: medium. subject/test_number/title/description/question_count/question_ids all
-- confirmed via server.py's own SELECT column lists (/personalised-catalog and
-- /personalised-catalog-start). No INSERT/UPDATE path for this table was found anywhere in
-- server.py or the 91 migration files -- these rows are evidently seeded by hand or by an
-- offline script not in this repo, the same "admin fills this in separately" pattern as
-- create_neet_exam_dates_table.sql uses for its own two placeholder rows. (subject, test_number)
-- reconstructed as the primary key since every read filters on exactly that pair; NOT confirmed
-- against the live schema, which may instead use a separate surrogate id. No seed rows are
-- included here -- the real catalog data lives outside this repo and would have to be
-- re-entered by hand on a fresh staging database for personalised tests to show any content.
create table if not exists public.personalised_test_sets (
  subject text not null,
  test_number integer not null,
  title text,
  description text,
  question_count integer,
  question_ids jsonb,
  primary key (subject, test_number)
);
alter table public.personalised_test_sets enable row level security;

-- ---------- public.pyq_dismissed_duplicates ----------
-- Confidence: high. Not referenced by ANY of the 91 migration files -- found only by grepping
-- server.py directly (/admin/pyq-dismiss-duplicate and the duplicate-scan read). id_a/id_b (an
-- ordered uuid pair) and the upsert via "Prefer: resolution=merge-duplicates" with no separate
-- on_conflict param (meaning the conflict target IS the primary key itself) are both confirmed
-- directly from that code.
create table if not exists public.pyq_dismissed_duplicates (
  id_a uuid not null,
  id_b uuid not null,
  created_at timestamptz not null default now(),
  primary key (id_a, id_b)
);
alter table public.pyq_dismissed_duplicates enable row level security;

-- ---------- public.ncert_content (base) ----------
-- Confidence: high. subject/class/chapter_name/content/embedding all confirmed via match_ncert's
-- own return shape (first defined in update_match_ncert_language_filter.sql, below) and by
-- get_embedding()'s vector(1536) model (same OpenAI text-embedding-3-small used by `pyq.embedding`
-- above). id type (uuid) confirmed by match_ncert's own "id uuid" return column.
--
-- Every later "alter table public.ncert_content add column if not exists ..." statement in this
-- file (extraction_method; language/chapter_name_en; embedding_gemini) layers on top of this
-- base, in the real chronological order, below.
create table if not exists public.ncert_content (
  id uuid primary key default gen_random_uuid(),
  subject text not null,
  class integer,
  chapter_name text not null,
  content text not null,
  embedding vector(1536),
  created_at timestamptz not null default now()
);
alter table public.ncert_content enable row level security;
-- fix_rls_open_tables.sql, already in this file below, adds (then lock_down_ncert_personalised_
-- rls.sql, later still, removes) a public-select policy -- both only make sense if the table
-- already exists, which this reconstruction now provides.
-- ===== check_pyq_rls.sql =====
-- SKIPPED: check_pyq_rls.sql -- pure diagnostic (2 read-only SELECTs against pg_class/pg_policies), no DDL at all

-- ===== lock_down_pyq_rls.sql =====
-- Locks down the pyq table so the public anon key (embedded in every page's HTML)
-- can only READ questions, never write/edit/delete them. Only the service_role key
-- (used server-side by the admin dashboard) bypasses RLS and can still write.
-- Safe to re-run — DROP POLICY IF EXISTS avoids duplicate-policy errors.

ALTER TABLE public.pyq ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "pyq_public_select" ON public.pyq;
CREATE POLICY "pyq_public_select"
  ON public.pyq
  FOR SELECT
  TO anon, authenticated
  USING (true);

-- No INSERT/UPDATE/DELETE policy is created for anon/authenticated on purpose —
-- once RLS is enabled, any operation without a matching policy is denied by default.

-- ===== add_rolling_cooldown.sql =====
-- Adds the column needed for a rolling 24h cooldown, anchored to the moment a student's daily
-- token budget is actually crossed -- instead of the old behaviour of resetting at a fixed IST
-- midnight boundary (which meant the wait could be anywhere from 1 minute to ~24 hours depending
-- on what time of day the limit was hit).
--
-- Purely additive: no existing column, constraint, or row is touched. Safe to run once in the
-- Supabase SQL editor.

ALTER TABLE usage_log ADD COLUMN IF NOT EXISTS limit_reached_at timestamptz;
ALTER TABLE guest_usage_log ADD COLUMN IF NOT EXISTS limit_reached_at timestamptz;

-- ===== create_pyq_solution_cache.sql =====
-- Permanent cache for /solve: a PYQ's correct solution never changes once generated, so it's
-- keyed on the question's own row id (not a text hash) plus language, and never expires.
--
-- Purely additive: no existing table/column/row is touched. Safe to run once in the Supabase
-- SQL editor.

CREATE TABLE IF NOT EXISTS pyq_solution_cache (
  pyq_id text NOT NULL,
  language text NOT NULL DEFAULT 'en',
  solution text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (pyq_id, language)
);

-- No policies added -- locked down for anon/authenticated by default. The backend only ever
-- reads/writes this table with the service-role key, which bypasses RLS entirely.
ALTER TABLE pyq_solution_cache ENABLE ROW LEVEL SECURITY;

-- ===== create_processed_pdfs_table.sql =====
-- Tracks every PDF run through the admin-pdf-review.html scan pipeline, independent of
-- whether any questions from it ever get saved to `pyq`. Existing /admin/pdf-upload-history
-- infers history retroactively from pyq.source_pdf_filename, which can't represent a PDF
-- that was scanned but never saved, or one whose scan failed outright -- this table can.
create table if not exists processed_pdfs (
  id bigint generated by default as identity primary key,
  filename text not null,
  subject text,
  status text not null default 'pending' check (status in ('pending', 'processing', 'completed', 'failed')),
  questions_extracted integer not null default 0,
  error_message text,
  processed_by text,
  upload_date timestamptz not null default now(),
  processed_at timestamptz
);

create index if not exists idx_processed_pdfs_filename on processed_pdfs (filename);
create index if not exists idx_processed_pdfs_upload_date on processed_pdfs (upload_date desc);

-- ===== create_mock_tests_tables.sql =====
-- Official, admin-uploaded mock tests: a fixed, ordered 180-question set (Physics ->
-- Chemistry -> Biology) served to students instead of the random pyq draw used by
-- /mock-test-questions. mock_tests is both the tracking record (status/filename/timestamps,
-- like processed_pdfs) AND the strict FK parent of its questions -- one owns many via
-- cascade delete, unlike the loose processed_pdfs<->pyq filename-string relationship.
create table if not exists public.mock_tests (
  id bigint generated by default as identity primary key,
  title text not null,
  filename text,
  status text not null default 'pending' check (status in ('pending','processing','completed','failed')),
  is_published boolean not null default false,
  questions_extracted integer not null default 0,
  physics_count integer not null default 0,
  chemistry_count integer not null default 0,
  biology_count integer not null default 0,
  error_message text,
  created_at timestamptz not null default now(),
  published_at timestamptz
);

create table if not exists public.mock_test_questions (
  id bigint generated by default as identity primary key,
  mock_test_id bigint not null references public.mock_tests(id) on delete cascade,
  question_order integer not null,
  subject text not null check (subject in ('Physics','Chemistry','Biology')),
  chapter text,
  class integer,
  question text not null,
  option_a text not null,
  option_b text not null,
  option_c text not null,
  option_d text not null,
  correct_answer text not null default '',
  question_type text not null default 'mcq',
  year integer,
  has_diagram boolean not null default false,
  diagram_url text,
  option_a_diagram_url text,
  option_b_diagram_url text,
  option_c_diagram_url text,
  option_d_diagram_url text,
  unique (mock_test_id, question_order)
);
create index if not exists idx_mock_test_questions_order on public.mock_test_questions (mock_test_id, question_order);

-- Additive, nullable -- existing random-mode mock_results rows stay NULL, unaffected.
alter table public.mock_results add column if not exists mock_test_id bigint references public.mock_tests(id);
create index if not exists idx_mock_results_user_test on public.mock_results (user_id, mock_test_id);

-- Same anon-read-only pattern as lock_down_pyq_rls.sql. is_published gates visibility at
-- the DB layer itself, so a half-reviewed test can never leak even if an endpoint forgets
-- to filter -- important since mock_tests directly drives a student-facing picker, unlike
-- processed_pdfs which only ever fed an admin-only view.
alter table public.mock_tests enable row level security;
drop policy if exists "mock_tests_public_select" on public.mock_tests;
create policy "mock_tests_public_select" on public.mock_tests
  for select to anon, authenticated using (is_published = true);

alter table public.mock_test_questions enable row level security;
drop policy if exists "mock_test_questions_public_select" on public.mock_test_questions;
create policy "mock_test_questions_public_select" on public.mock_test_questions
  for select to anon, authenticated
  using (exists (select 1 from public.mock_tests t where t.id = mock_test_id and t.is_published = true));

-- No INSERT/UPDATE/DELETE policy for anon/authenticated on purpose -- all writes go
-- through server.py's service-role key, same as pyq.

-- ===== create_diagrams_table.sql =====
-- NCERT-style reference diagrams (Physics/Biology/Chemistry), uploaded via
-- admin-diagram-upload.html for later use in chat doubt-matching. This migration is
-- upload/storage schema only -- no matching logic depends on it yet.
create table if not exists public.diagrams (
  id bigint generated by default as identity primary key,
  subject text not null check (subject in ('Physics','Chemistry','Biology')),
  class integer,
  chapter text not null,
  name text not null,
  description text,
  image_url text not null,
  created_at timestamptz not null default now()
);

create index if not exists idx_diagrams_subject_chapter on public.diagrams (subject, chapter);

-- Same anon-read-only pattern as lock_down_pyq_rls.sql / create_mock_tests_tables.sql.
-- No INSERT/UPDATE/DELETE policy for anon/authenticated on purpose -- all writes go
-- through server.py's service-role key (ADMIN_HEADERS), same as pyq and mock_tests.
alter table public.diagrams enable row level security;
drop policy if exists "diagrams_public_select" on public.diagrams;
create policy "diagrams_public_select" on public.diagrams
  for select to anon, authenticated using (true);

-- ===== add_diagrams_reviewed_column.sql =====
-- Adds an admin-review flag to the diagrams table, mirroring pyq.reviewed's existing
-- "newly uploaded, needs a first check" queue pattern used by admin-pyq-preview.html's
-- Review Queue. Defaults false so every diagram uploaded before this migration (and any
-- new upload from admin-diagram-upload.html, which never sets this column) starts
-- "Pending Review" until an admin explicitly confirms it in the new Diagram Review section.
alter table public.diagrams add column if not exists reviewed boolean not null default false;

-- ===== add_diagrams_embedding_column.sql =====
-- Adds the embedding column chat.html's diagram-matching (doubt-solving) needs to run a
-- pgvector similarity search against uploaded reference diagrams. Same 1536-dim
-- text-embedding-3-small model already used for pyq/ncert_content embeddings elsewhere in this
-- project, so the vector comparison is apples-to-apples with everything else -- just a
-- different table.
alter table public.diagrams add column if not exists embedding vector(1536);

-- Mirrors the existing match_ncert RPC's shape/threshold convention (similarity = 1 - cosine
-- distance, match_threshold filters on similarity not distance) so the same mental model
-- applies elsewhere in the codebase. filter_chapter narrows the search to one chapter when the
-- doubt's chapter could be determined server-side; pass null to search all reviewed diagrams.
-- Only ever matches admin-CONFIRMED diagrams (reviewed = true) -- a newly-uploaded,
-- not-yet-checked diagram must not be shown to a student as if it were vetted.
create or replace function match_diagrams (
  query_embedding vector(1536),
  match_threshold float,
  match_count int,
  filter_chapter text default null
)
returns table (
  id bigint,
  subject text,
  chapter text,
  name text,
  description text,
  image_url text,
  similarity float
)
language sql stable
as $$
  select
    diagrams.id,
    diagrams.subject,
    diagrams.chapter,
    diagrams.name,
    diagrams.description,
    diagrams.image_url,
    1 - (diagrams.embedding <=> query_embedding) as similarity
  from diagrams
  where diagrams.reviewed = true
    and diagrams.embedding is not null
    and (filter_chapter is null or diagrams.chapter = filter_chapter)
    and 1 - (diagrams.embedding <=> query_embedding) > match_threshold
  order by diagrams.embedding <=> query_embedding
  limit match_count;
$$;

-- ===== fix_rls_open_tables.sql =====
-- Fixes the 3 tables found with RLS not enforced at all during the RLS audit
-- (2026-08-07): ncert_content, personalised_test_sets, user_streaks. Each was
-- confirmed wide open to the anon key -- full SELECT/INSERT/UPDATE/DELETE, no
-- restriction -- via live empirical testing (real seed row + real anon
-- request + service-role verification), not just by reading policy text.
-- Safe to re-run -- DROP POLICY IF EXISTS avoids duplicate-policy errors.

-- ncert_content: same public-read, service-role-write pattern as pyq.
-- RAG search (search_ncert() in server.py) reads this table with the anon
-- key from a plain user-facing request, so SELECT must stay open. Nothing
-- in the app ever writes to it from the frontend -- ingestion is the
-- standalone process_ncert.py script, which already uses the service key.
alter table public.ncert_content enable row level security;

drop policy if exists "ncert_content_public_select" on public.ncert_content;
create policy "ncert_content_public_select" on public.ncert_content
  for select to anon, authenticated using (true);

-- No INSERT/UPDATE/DELETE policy for anon/authenticated on purpose -- once RLS
-- is enabled, any operation without a matching policy is denied by default.

-- personalised_test_sets: same pattern. The test picker UI reads this list
-- with the anon key before a student even logs in, so SELECT must stay open.
-- Sets are only ever created by an admin/seed process, never from the
-- frontend -- same write-lockdown reasoning as ncert_content above.
alter table public.personalised_test_sets enable row level security;

drop policy if exists "personalised_test_sets_public_select" on public.personalised_test_sets;
create policy "personalised_test_sets_public_select" on public.personalised_test_sets
  for select to anon, authenticated using (true);

-- No INSERT/UPDATE/DELETE policy for anon/authenticated on purpose -- same as above.

-- user_streaks: different shape from the two above -- this is per-user data,
-- not shared public content, so a blanket USING (true) would leak every
-- student's activity streak to anyone holding the anon key (confirmed live in
-- the audit -- a real user_id + streak numbers came back on the very first
-- anon SELECT probe). Locked to the row's own owner instead.
--
-- user_id really does resolve against auth.uid(): the column carries a
-- foreign key into auth.users (confirmed via a live FK-violation error while
-- probing this table), and chat.html/pyqbank.html's updateStreak() both call
-- client.from('user_streaks') through the same Supabase JS client instance
-- that client.auth.verifyOtp() (login.html) already populated with a real
-- session -- so these requests carry a genuine authenticated JWT, not the
-- bare anon key, and auth.uid() resolves correctly.
--
-- Deviates from "SELECT and UPDATE only" by one policy: INSERT is included
-- too. updateStreak() does a plain .insert(...) the first time a user's
-- streak row doesn't exist yet (chat.html:657, pyqbank.html) -- SELECT+UPDATE
-- alone would RLS-block that insert and silently break streak tracking for
-- every new user. WITH CHECK (auth.uid() = user_id) keeps it exactly as
-- narrow as the other two: a user can only ever create their own row.
--
-- No policy at all for the anon role, deliberately -- both call sites only
-- invoke updateStreak() after confirming a real session exists and skip it
-- entirely for guests (chat.html:651-653), so guests never need or get any
-- access here, matching current real-world behavior exactly.
--
-- No DELETE policy -- neither call site ever deletes a streak row.
alter table public.user_streaks enable row level security;

drop policy if exists "user_streaks_own_select" on public.user_streaks;
create policy "user_streaks_own_select" on public.user_streaks
  for select to authenticated
  using (auth.uid() = user_id);

drop policy if exists "user_streaks_own_insert" on public.user_streaks;
create policy "user_streaks_own_insert" on public.user_streaks
  for insert to authenticated
  with check (auth.uid() = user_id);

drop policy if exists "user_streaks_own_update" on public.user_streaks;
create policy "user_streaks_own_update" on public.user_streaks
  for update to authenticated
  using (auth.uid() = user_id)
  with check (auth.uid() = user_id);

-- ===== add_difficulty_column.sql =====
-- Adds a permanent difficulty classification (Easy/Moderate/Difficult) to pyq and
-- mock_test_questions, computed once by DeepSeek-V4-Flash and cached forever --
-- server.py only classifies a row when this column reads null, never re-classifies
-- an already-set row. Nullable so existing rows start unclassified and get filled in
-- lazily (on first display) or via the one-time /admin/backfill-difficulty sweep.
-- Safe to re-run -- ADD COLUMN IF NOT EXISTS avoids duplicate-column errors.

alter table public.pyq
  add column if not exists difficulty text
  check (difficulty is null or difficulty in ('Easy', 'Moderate', 'Difficult'));

alter table public.mock_test_questions
  add column if not exists difficulty text
  check (difficulty is null or difficulty in ('Easy', 'Moderate', 'Difficult'));

-- ===== add_alternate_method_columns.sql =====
-- Multiple Solution Methods feature: cache the alternate-method verdict alongside each
-- existing cached answer, in the same two tables that already cache the primary answer.
--
-- Tri-state per row, same defensive pattern as pyq.correct_answer's null-vs-blank handling:
--   NULL           -> never checked yet, ask DeepSeek
--   '' (empty)     -> checked once, genuinely no alternate method exists -- never re-check
--   non-empty text -> checked once, this is the alternate method content

alter table public.answer_cache
  add column if not exists alternate_method text;

alter table public.pyq_solution_cache
  add column if not exists alternate_method text;

-- ===== add_diagrams_subtopic_column.sql =====
-- Lets diagrams be tagged more precisely than Subject -> Class -> Chapter (e.g. "2.3.1
-- Phycomycetes"). Free text, no fixed subtopic list exists yet -- admin types it manually
-- in admin-diagram-upload.html / admin-pyq-preview.html's Diagram Review section.
alter table public.diagrams add column if not exists subtopic text;

-- ===== add_diagrams_hindi_fields.sql =====
-- Optional Hindi-language display fields for diagrams, filled in side-by-side with the
-- existing English name/description at upload time (admin-diagram-upload.html) or added later
-- in admin-pyq-preview.html's Diagram Review section. Both nullable -- a diagram with no Hindi
-- text is exactly as valid as one with it, same as description already is. Deliberately not fed
-- into the diagrams.embedding column (build_diagram_embedding_text stays English-only) -- that's
-- a separate concern (matching a Hindi-phrased student doubt) this migration doesn't address.
alter table public.diagrams add column if not exists name_hi text;
alter table public.diagrams add column if not exists description_hi text;

-- ===== add_chats_archived_column.sql =====
-- SKIPPED: add_chats_archived_column.sql -- feature reverted (commit ddc1aab, 'Remove Archive from the chat context menu'); file no longer exists in the current repo, listed here only because it once existed in git history

-- ===== add_diagrams_subtopic_hindi_column.sql =====
alter table public.diagrams add column if not exists subtopic_hi text;

-- ===== create_provider_usage_log_table.sql =====
-- Queryable per-request provider/cost log for text-doubt generation (/chat, /solve -- DeepSeek
-- vs Qwen-Flash, see the peak-hour fallback in server.py) and image/PDF doubt generation (/chat
-- via Gemini). Upgrades the print-only "PROVIDER USAGE:" log line (still kept -- cheap, useful
-- for a quick Railway log check) to a real table, so the real per-provider cost/usage split can
-- be queried over time instead of assumed.
--
-- Purely additive: no existing table/column/row is touched. Safe to run once in the Supabase
-- SQL editor.

create table if not exists public.provider_usage_log (
  id bigint generated by default as identity primary key,
  user_id uuid,
  provider text not null check (provider in ('deepseek-v4-flash', 'qwen-flash', 'gemini-3.5-flash-lite')),
  peak_window boolean not null default false,
  input_tokens integer not null default 0,
  output_tokens integer not null default 0,
  cost numeric(12, 8) not null default 0,
  endpoint text not null check (endpoint in ('/chat', '/solve')),
  created_at timestamptz not null default now()
);

-- Both indexes serve the obvious analytics queries: "cost/volume by provider over time" and
-- "everything in a given time range" (e.g. this month's spend).
create index if not exists idx_provider_usage_log_provider_created on public.provider_usage_log (provider, created_at);
create index if not exists idx_provider_usage_log_created on public.provider_usage_log (created_at);

-- Locked down entirely, same pattern as create_pyq_solution_cache.sql -- this is internal cost
-- telemetry, not user-facing content, so unlike pyq/mock_tests there's deliberately no public
-- SELECT policy either. The backend only ever reads/writes this table with the service-role
-- key (ADMIN_HEADERS in server.py), which bypasses RLS entirely.
alter table public.provider_usage_log enable row level security;

-- ===== add_ncert_content_extraction_method_column.sql =====
-- Tracks how each Hindi ncert_content chunk's source text was actually recovered, for the
-- Hindi NCERT ingestion pipeline (legacy Chanakya-font PDFs requiring vision-based OCR instead
-- of plain text extraction -- see the RECITATION-block testing this session).
--
-- 'gemini_direct'  -- whole page transcribed cleanly, no blocking, highest confidence.
-- 'gemini_split'   -- the page (or a sub-region of it) was blocked on the first attempt, but a
--                     smaller crop of the SAME region succeeded via Gemini -- still Gemini
--                     output, still high confidence.
-- 'qwen_fallback'  -- even the smallest Gemini crop of this fragment stayed blocked, so this
--                     specific fragment was recovered via Qwen vision instead. Confirmed working
--                     and mostly accurate, but measured with a real (if small) error rate on
--                     isolated fragments in testing, including one case of a dropped formula
--                     term -- treat as lower-confidence than the two Gemini-sourced tiers,
--                     without blocking on it.
--
-- NULL for all existing (English) rows -- not applicable, they were never part of this pipeline.
--
-- Purely additive: no existing column, constraint, or row is touched. Safe to run once in the
-- Supabase SQL editor.

alter table public.ncert_content add column if not exists extraction_method text
  check (extraction_method is null or extraction_method in ('gemini_direct', 'gemini_split', 'qwen_fallback'));

create index if not exists idx_ncert_content_extraction_method on public.ncert_content (extraction_method)
  where extraction_method is not null;

-- ===== add_ncert_content_language_column.sql =====
-- Adds language support to ncert_content ahead of Hindi NCERT ingestion.
--
-- language: 'en' (default, all 1,501 existing rows) or 'hi' -- lets search_ncert() filter
-- vector search to the student's query language instead of mixing both.
--
-- chapter_name_en: nullable, only ever set on 'hi' rows. Hindi and English NCERT editions are
-- literal chapter-for-chapter translations, but chapter_name itself is stored in real Hindi
-- (matching the same "extract the real title, not a filename" approach already used for
-- English) -- which means it can't be looked up directly against NEET_SYLLABUS (the canonical
-- chapter-number list server.py already ports from the frontend, which is English-only) the way
-- English chapter_name already is. chapter_name_en carries the matching English chapter name
-- purely so _ncert_chapter_citation() can resolve the real chapter NUMBER for Hindi content too
-- -- the citation text shown to a Hindi-answered student still uses the real chapter_name (Hindi).
--
-- Purely additive: no existing column, constraint, or row is touched. Safe to run once in the
-- Supabase SQL editor.

alter table public.ncert_content add column if not exists language text not null default 'en';
alter table public.ncert_content add column if not exists chapter_name_en text;

-- Explicit backfill (the column default already covers this for any row that existed before
-- the ALTER ran, but doing it explicitly leaves nothing implicit).
update public.ncert_content set language = 'en' where language is null or language = 'en';

create index if not exists idx_ncert_content_language on public.ncert_content (language);

-- ===== update_match_ncert_language_filter.sql =====
-- Recreates match_ncert to (a) return the two new columns added by
-- add_ncert_content_language_column.sql (language, chapter_name_en -- needed so server.py can
-- build correct chapter citations for Hindi rows) and (b) accept an optional filter_language
-- parameter, so search_ncert() can restrict vector search to the student's query language
-- instead of mixing 'en' and 'hi' rows in the same similarity ranking.
--
-- Mirrors match_diagrams' existing filter_chapter pattern (NULL = no filter, matching everything;
-- a value = only rows where that column matches).
--
-- Run this in the Supabase SQL editor. This repo has no DDL/DATABASE_URL access to inspect the
-- live function definition directly, so this is a best-effort reconstruction based on its known
-- call signature and return shape as used in server.py (query_embedding, match_threshold,
-- match_count -> subject/class/chapter_name/content/similarity) -- if any column name/type here
-- doesn't match the live schema, this will fail loudly with a clear Postgres error rather than
-- silently doing the wrong thing, so it's safe to attempt.

create or replace function match_ncert(
  query_embedding vector(1536),
  match_threshold float,
  match_count int,
  filter_language text default null
)
returns table (
  id uuid,
  subject text,
  class int,
  chapter_name text,
  chapter_name_en text,
  language text,
  content text,
  similarity float
)
language sql stable
as $$
  select
    ncert_content.id,
    ncert_content.subject,
    ncert_content.class,
    ncert_content.chapter_name,
    ncert_content.chapter_name_en,
    ncert_content.language,
    ncert_content.content,
    1 - (ncert_content.embedding <=> query_embedding) as similarity
  from ncert_content
  where 1 - (ncert_content.embedding <=> query_embedding) > match_threshold
    and (filter_language is null or ncert_content.language = filter_language)
  order by ncert_content.embedding <=> query_embedding
  limit match_count;
$$;

-- ===== create_active_sessions_table.sql =====
-- Backs device-limit enforcement (Pro = 1 device, Max = 2, Free = unenforced): one row per
-- (user, device) the student has ever logged into chat.html from. "Active" is determined at
-- query time in application code (last_active_at within a rolling window), not a boolean column
-- here, so a session naturally drops out of the count once the device goes idle/closes the tab --
-- no explicit logout tracking needed.
--
-- kick_grace_deadline/kicked_at implement the warning-then-kick flow: when a new login would
-- exceed the plan's device limit, the OLDEST other active session gets a kick_grace_deadline
-- (now + grace period) instead of being kicked immediately. Any subsequent heartbeat from that
-- device (or a fresh check from elsewhere) that finds `now() > kick_grace_deadline` sets
-- kicked_at and the device is told to log out, one time, on its next check-in -- this is
-- deliberately lazy/on-check-in rather than a background job, matching this app's existing
-- pattern of not running scheduled jobs.
--
-- Purely additive: no existing table/column/row is touched. Safe to run once in the Supabase
-- SQL editor.

CREATE TABLE IF NOT EXISTS active_sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  device_id text NOT NULL,
  device_label text,
  created_at timestamptz NOT NULL DEFAULT now(),
  last_active_at timestamptz NOT NULL DEFAULT now(),
  kick_grace_deadline timestamptz,
  kicked_at timestamptz,
  UNIQUE (user_id, device_id)
);

CREATE INDEX IF NOT EXISTS active_sessions_user_id_idx ON active_sessions (user_id);

-- No policies added -- locked down for anon/authenticated by default. The backend only ever
-- reads/writes this table with the service-role key, which bypasses RLS entirely.
ALTER TABLE active_sessions ENABLE ROW LEVEL SECURITY;

-- ===== add_location_to_active_sessions.sql =====
-- Adds a `location` column to the active_sessions table (built for the device-limit feature)
-- to back the new "Active Sessions" list in chat.html's Account settings tab.
--
-- Location is a plain text label (e.g. "Mumbai, Maharashtra" or "Unknown"), resolved once via a
-- free IP-geolocation lookup at session-creation/relogin time and cached here -- never looked up
-- on every page load, since it never needs to change while a session stays alive.
--
-- Purely additive: no existing row/column is touched. Safe to run once in the Supabase SQL editor.

ALTER TABLE active_sessions ADD COLUMN IF NOT EXISTS location text;

-- ===== add_diagram_url_to_match_pyq.sql =====
-- Adds diagram_url and has_diagram to match_pyq's returned columns. Currently, diagram-bearing
-- PYQ rows (has_diagram=true) are found by search correctly (the WHERE/ORDER BY only touch the
-- embedding column) but diagram_url isn't in the SELECT list, so chat.html never receives it and
-- students never see the diagram even when the matched question needs it.
--
-- Run this in the Supabase SQL editor. This repo has no DDL/DATABASE_URL access to inspect the
-- live function definition directly, so this is a best-effort reconstruction based on its known
-- call signature and return shape as used in server.py's search_pyq() (query_embedding,
-- match_threshold, match_count -> id/year/subject/question/option_a-d/correct_answer/similarity,
-- confirmed empirically this session) -- if any column name/type here doesn't match the live
-- schema, this will fail loudly with a clear Postgres error rather than silently doing the wrong
-- thing, so it's safe to attempt. Mirrors the same reconstruction approach used for match_ncert's
-- prior fixes (update_match_ncert_language_filter.sql, exclude_appendix_from_match_ncert.sql).

drop function if exists match_pyq(vector, double precision, integer);

create or replace function match_pyq(
  query_embedding vector(1536),
  match_threshold float,
  match_count int
)
returns table (
  id uuid,
  year int,
  subject text,
  question text,
  option_a text,
  option_b text,
  option_c text,
  option_d text,
  correct_answer text,
  diagram_url text,
  has_diagram boolean,
  similarity float
)
language sql stable
as $$
  select
    pyq.id,
    pyq.year,
    pyq.subject,
    pyq.question,
    pyq.option_a,
    pyq.option_b,
    pyq.option_c,
    pyq.option_d,
    pyq.correct_answer,
    pyq.diagram_url,
    pyq.has_diagram,
    1 - (pyq.embedding <=> query_embedding) as similarity
  from pyq
  where 1 - (pyq.embedding <=> query_embedding) > match_threshold
  order by pyq.embedding <=> query_embedding
  limit match_count;
$$;

-- ===== add_question_details_to_mock_results.sql =====
-- Adds question_details to mock_results so a PAST attempt can show a real per-question review
-- (question text, selected answer, correct answer, right/wrong/skipped) on scoreboard.html.
--
-- This data already exists at test-completion time (mocktest.html/personalised-test.html both
-- build a full `results` array -- question + userAnswer + status -- right before submitting) but
-- was NEVER persisted anywhere: only aggregate stats (score/correct/wrong/skipped/subject
-- scores) get written to mock_results. The per-question array only ever lived in sessionStorage,
-- which is why mockresults.html's own "Question Review" section works (it reads that same-session
-- sessionStorage value) but scoreboard.html's history view -- loaded fresh from the DB, often much
-- later -- has never had this data to show.
--
-- Nullable, no default: existing rows (attempts taken before this column existed) will have
-- question_details = null. scoreboard.html handles that case with an honest "not available for
-- this older attempt" message rather than a broken/empty question list.
--
-- Run this in the Supabase SQL editor.

alter table mock_results add column if not exists question_details jsonb;

-- ===== create_diagram_reports_table.sql =====
-- Lets students flag a problem with a diagram (wrong image, mislabeled, low quality, incorrect
-- content) from wherever it's shown -- chat.html's auto-embedded/button diagrams and the Diagram
-- Library, the two places a standalone `diagrams` row is displayed. Deliberately a SEPARATE table
-- from question_reports rather than reusing it: question_reports.pyq_id is a uuid tied to the
-- `pyq` table, while diagrams.id is a bigint identity column from a completely different table --
-- there's no clean way to overload one column for both without a nullable-either-way redesign of
-- an already-working table. A question's own attached diagram_url (PYQ Bank, mock tests, saved
-- questions, etc.) is a different case entirely -- that's already reportable today via
-- question_reports' existing reason='diagram_issue', since that diagram IS part of the question
-- row, not a standalone diagrams entry.
create table if not exists public.diagram_reports (
  id uuid primary key default gen_random_uuid(),
  diagram_id bigint not null references public.diagrams(id) on delete cascade,
  user_id uuid not null,
  source text not null check (source in ('chat', 'library')),
  reason text not null check (reason in ('wrong_image', 'mislabeled', 'low_quality', 'incorrect_content', 'other')),
  optional_note text,
  created_at timestamptz not null default now(),
  resolved boolean not null default false
);

create index if not exists idx_diagram_reports_diagram_id on public.diagram_reports (diagram_id);
create index if not exists idx_diagram_reports_resolved on public.diagram_reports (resolved);

-- Same lock-down as diagrams itself (create_diagrams_table.sql) -- all reads/writes go through
-- server.py's service-role key (ADMIN_HEADERS), never the anon key directly. Unlike diagrams,
-- there's no public-select policy here either: report rows carry a student's user_id and
-- freeform note text, which has no reason to be anon-readable the way the diagram catalog itself
-- does.
alter table public.diagram_reports enable row level security;

-- ===== add_ncert_content_gemini_embedding_shadow.sql =====
-- SHADOW migration for the Hindi-only Gemini embedding trial (gemini-embedding-001, 3072 dims).
-- Purely additive: does not touch the existing `embedding` vector(1536) column (OpenAI
-- text-embedding-3-small) or any English row. The new column is populated for Hindi rows only
-- (language='hi') by a separate Python backfill script -- this file only creates the column and
-- the parallel RPC function, it does not write any data itself.
--
-- This repo has no DDL/DATABASE_URL access (same situation as update_match_ncert_language_filter.sql
-- and add_ncert_content_extraction_method_column.sql before it) -- run this once in the Supabase
-- SQL editor.

-- 1. New column, nullable, no default -- stays NULL for every English row and for every Hindi
--    row until the backfill script actually embeds it. Requires the pgvector extension, already
--    in use by the existing `embedding` column on this same table.
alter table public.ncert_content add column if not exists embedding_gemini vector(3072);

-- 2. New RPC function, parallel to (not replacing) the existing match_ncert. Hardcoded to
--    language='hi' rather than taking filter_language as a parameter, since this function only
--    exists to serve the Hindi-only shadow trial -- English keeps using match_ncert against the
--    original `embedding` column, untouched, for the entire duration of this trial.
create or replace function match_ncert_hi_gemini(
  query_embedding vector(3072),
  match_threshold float,
  match_count int
)
returns table (
  id uuid,
  subject text,
  class int,
  chapter_name text,
  chapter_name_en text,
  language text,
  content text,
  similarity float
)
language sql stable
as $$
  select
    ncert_content.id,
    ncert_content.subject,
    ncert_content.class,
    ncert_content.chapter_name,
    ncert_content.chapter_name_en,
    ncert_content.language,
    ncert_content.content,
    1 - (ncert_content.embedding_gemini <=> query_embedding) as similarity
  from ncert_content
  where ncert_content.language = 'hi'
    and ncert_content.embedding_gemini is not null
    and 1 - (ncert_content.embedding_gemini <=> query_embedding) > match_threshold
  order by ncert_content.embedding_gemini <=> query_embedding
  limit match_count;
$$;

-- ===== create_neet_exam_dates_table.sql =====
-- Backs the pricing page's NEET-year selector (date-based annual pricing, pre-Razorpay). One
-- row per NEET exam year; exam_date starts NULL ("TBD") for every year until Mustafa fills in
-- the real, NTA-confirmed date -- deliberately never fabricated/guessed here, since NTA can (and
-- has) shifted announced dates. Rows can be added/edited freely later for new years; nothing in
-- the app hardcodes which years exist, the frontend always reads this table directly.
create table if not exists public.neet_exam_dates (
  year integer primary key,
  exam_date date,  -- NULL = not yet announced ("TBD"); real date only, never a placeholder guess
  updated_at timestamptz not null default now()
);

-- Public read (anon) so the pricing page's year selector works for a logged-out visitor same as
-- everything else on that page -- writes go through server.py's service-role key only (see
-- /admin/set-neet-exam-date), same pattern as every other admin-owned table in this project.
alter table public.neet_exam_dates enable row level security;
drop policy if exists "neet_exam_dates_public_select" on public.neet_exam_dates;
create policy "neet_exam_dates_public_select" on public.neet_exam_dates
  for select to anon, authenticated using (true);

-- Seed placeholder rows, both TBD -- update the real exam_date for these (or add further years)
-- via POST /admin/set-neet-exam-date once NTA announces it. Picked 2027/2028 as forward-looking
-- starting rows purely because this migration is being run in mid/late-2026; delete or ignore
-- whichever doesn't end up mattering.
insert into public.neet_exam_dates (year, exam_date) values (2027, null), (2028, null)
  on conflict (year) do nothing;

-- ===== referral_program_migration.sql =====
-- Referral program migration. Run this in the Supabase SQL editor before the new
-- /referral/* endpoints or the bonus-token billing path will work.

-- Referral tracking: one row per referred student, ever. referred_id is UNIQUE so a student
-- can only ever be tied to one referral code for the lifetime of their account -- enforced at
-- the database level, not just in application code.
create table if not exists referrals (
  id uuid primary key default gen_random_uuid(),
  referrer_id uuid not null,
  referred_id uuid not null unique,
  referral_code text not null,
  status text not null default 'pending' check (status in ('pending', 'completed')),
  created_at timestamptz not null default now(),
  reward_granted_at timestamptz,
  subscription_purchase_id text
);
create index if not exists idx_referrals_referrer_id on referrals(referrer_id);
create index if not exists idx_referrals_status on referrals(status);

-- Bonus token balance -- separate from the daily plan cap (usage_log/guest_usage_log), never
-- resets at the normal daily boundary. Only ever moves via a referral credit or being spent by
-- a text-based doubt.
create table if not exists bonus_tokens (
  user_id uuid primary key,
  balance bigint not null default 0,
  updated_at timestamptz not null default now()
);

-- First-ever paid-plan timestamp, set once and never overwritten. Needed to tell a genuine
-- first purchase apart from a later re-subscription (a student set back to 'free' and then
-- 'pro' again later must NOT re-trigger a referral reward).
alter table user_plan add column if not exists first_paid_at timestamptz;

-- Atomic credit (same RPC-based pattern as the existing increment_daily_usage/
-- increment_guest_usage functions this codebase already uses for the daily cap).
create or replace function increment_bonus_tokens(p_user_id uuid, p_amount bigint)
returns bigint
language plpgsql
as $$
declare
  new_balance bigint;
begin
  insert into bonus_tokens (user_id, balance, updated_at)
  values (p_user_id, p_amount, now())
  on conflict (user_id) do update
    set balance = bonus_tokens.balance + excluded.balance,
        updated_at = now()
  returning balance into new_balance;
  return new_balance;
end;
$$;

-- Atomic debit, capped at the available balance -- returns the amount ACTUALLY deducted (may be
-- less than p_amount once the balance runs out mid-doubt), so the caller knows how much of the
-- doubt's real cost still needs to be charged to the student's normal daily plan allowance.
create or replace function decrement_bonus_tokens(p_user_id uuid, p_amount bigint)
returns bigint
language plpgsql
as $$
declare
  current_balance bigint;
  actually_deducted bigint;
begin
  select balance into current_balance from bonus_tokens where user_id = p_user_id for update;
  if current_balance is null then
    return 0;
  end if;
  actually_deducted := least(current_balance, p_amount);
  update bonus_tokens set balance = balance - actually_deducted, updated_at = now()
    where user_id = p_user_id;
  return actually_deducted;
end;
$$;

-- ===== add_diagrams_importance_rating.sql =====
-- Manual "importance rating" for reference diagrams (1-5 stars), set by an admin in Diagram
-- Review / at upload time and shown to students wherever a diagram appears. Null/unset means
-- "not rated yet" -- deliberately distinct from 0, since an unrated diagram must show no stars
-- at all, not an empty 0-star row.
alter table public.diagrams add column if not exists importance_rating smallint;
alter table public.diagrams drop constraint if exists diagrams_importance_rating_check;
alter table public.diagrams add constraint diagrams_importance_rating_check
  check (importance_rating is null or importance_rating between 1 and 5);

-- match_diagrams needs to also return importance_rating so chat.html's diagram-match result (and
-- therefore the in-chat auto-embedded diagram / lightbox) can show the same star rating the
-- Diagram Library and admin review screen show. Postgres won't let CREATE OR REPLACE change an
-- existing function's return type, so the old signature is dropped first -- this is still
-- non-destructive, it just recreates the function.
drop function if exists match_diagrams(vector(1536), float, int, text);

create or replace function match_diagrams (
  query_embedding vector(1536),
  match_threshold float,
  match_count int,
  filter_chapter text default null
)
returns table (
  id bigint,
  subject text,
  chapter text,
  name text,
  description text,
  image_url text,
  importance_rating smallint,
  similarity float
)
language sql stable
as $$
  select
    diagrams.id,
    diagrams.subject,
    diagrams.chapter,
    diagrams.name,
    diagrams.description,
    diagrams.image_url,
    diagrams.importance_rating,
    1 - (diagrams.embedding <=> query_embedding) as similarity
  from diagrams
  where diagrams.reviewed = true
    and diagrams.embedding is not null
    and (filter_chapter is null or diagrams.chapter = filter_chapter)
    and 1 - (diagrams.embedding <=> query_embedding) > match_threshold
  order by diagrams.embedding <=> query_embedding
  limit match_count;
$$;

-- ===== create_media_doubt_log_table.sql =====
-- Server-side audit trail for image/PDF doubts (Gemini 3.5 Flash-Lite path in /chat).
--
-- Before this table existed, the only record of an image/PDF doubt was provider_usage_log
-- (token counts/cost, no content) plus whatever the *client* chose to save to `chats` after
-- receiving the full stream -- which turned out to be nothing for every real image/PDF call ever
-- logged (confirmed via a live audit: 6 real Gemini calls total, zero matching `chats` rows for
-- any of them). This table is written server-side, unconditionally, the moment generation
-- completes -- independent of whether the client is still connected or ever saves anything.
--
-- Raw images/PDFs are never stored anywhere (sent as base64 straight to Gemini and discarded) --
-- `files` stores only a hash + mime type + byte size per submitted file, enough for a future
-- audit to confirm what kind of input triggered a given response without paying real storage
-- cost or retaining student-submitted file content.
create table if not exists media_doubt_log (
    id bigint generated always as identity primary key,
    user_id uuid null,
    ip text null,
    doubt_type text not null check (doubt_type in ('image', 'pdf')),
    files jsonb not null default '[]'::jsonb,
    response_text text not null,
    created_at timestamptz not null default now()
);

create index if not exists media_doubt_log_user_id_idx on media_doubt_log (user_id);
create index if not exists media_doubt_log_created_at_idx on media_doubt_log (created_at);

alter table media_doubt_log enable row level security;
-- Locked to the service-role key only -- no anon/authenticated policy at all, same as
-- provider_usage_log and pyq_solution_cache. This is internal audit telemetry, never served to
-- a client.

-- ===== referral_short_code_migration.sql =====
-- Referral short-code redesign. Run this in the Supabase SQL editor before the updated
-- /referral/* endpoints in server.py will work.
--
-- Replaces the old "code" -- which was never actually stored, just the student's own user_id
-- with hyphens stripped (32 raw hex characters, e.g. "a1b2c3d4e5f6...") -- with a real, stored,
-- short, human-readable code (7 characters, e.g. "7K4XPQR"). The old scheme was mechanically a
-- referral code but never designed as one: unreadable, untypeable by hand, and it exposed the
-- referrer's real user_id to anyone who received a link.
--
-- This is a CLEAN CUTOVER, not a dual-format transition -- old ?ref=<32-hex-uuid> links stop
-- resolving once this ships (see server.py's _user_id_from_referral_code, which now only
-- recognizes the new short-code format). Chosen deliberately: this app has 7 real registered
-- users total right now, so there is essentially no real-world link circulation to preserve
-- compatibility for, and keeping two code formats alive indefinitely is real permanent
-- complexity for approximately zero real benefit at this stage. If that calculus changes later
-- (many more users, links already shared widely), the old derivation function is preserved
-- verbatim in git history and can be restored as a fallback branch in
-- _user_id_from_referral_code.

create table if not exists user_referral_codes (
  user_id uuid primary key,
  code text not null unique,
  created_at timestamptz not null default now()
);

-- No separate index on `code` -- the `unique` constraint above already creates one implicitly.

-- ===== lock_down_ncert_personalised_rls.sql =====
-- Closes the anon/authenticated SELECT policies on ncert_content and personalised_test_sets
-- (scraping audit, 2026-09-19). Both were opened for public SELECT in fix_rls_open_tables.sql
-- (2026-08-07) with the stated reasoning "the app reads this with the anon key directly" -- that
-- reasoning no longer holds for either table:
--
--   - ncert_content: only ever read by server.py's search_ncert(), via the match_ncert /
--     match_ncert_hi_gemini RPCs -- no frontend page queries this table directly (confirmed via a
--     full grep across every .html file, zero matches). server.py has been switched to the
--     service-role key for this, which bypasses RLS entirely regardless of policy.
--   - personalised_test_sets: only ever read by server.py's /personalised-catalog and
--     /personalised-catalog-start -- same confirmation, same fix already applied.
--
-- RLS stays ENABLED on both (already was, from fix_rls_open_tables.sql) -- this just drops the
-- permissive policy, which makes both tables default-deny for anon/authenticated (no matching
-- policy = denied), same "no policy = no access" pattern already used for INSERT/UPDATE/DELETE
-- on every table this repo's RLS migrations touch. Safe to re-run -- DROP POLICY IF EXISTS avoids
-- an error if this has already been applied.
--
-- Deliberately does NOT touch pyq's own RLS (still public SELECT, on purpose) -- pyqbank.html
-- still reads that table directly from the browser, a separate, parked architecture decision.

drop policy if exists "ncert_content_public_select" on public.ncert_content;
drop policy if exists "personalised_test_sets_public_select" on public.personalised_test_sets;

-- ===== lock_down_pyq_rls_select.sql =====
-- Closes pyq's anon/authenticated SELECT policy (scraping audit, 2026-09-19 -> 09-20). pyq was
-- the one table the earlier two rounds of this same audit deliberately left open for SELECT
-- (see lock_down_pyq_rls.sql, which only ever locked down INSERT/UPDATE/DELETE) -- at the time,
-- pyqbank.html queried this table directly from the browser (client.from('pyq').select('*')
-- ...range(...)) for its whole subject -> chapter -> question browsing flow, so removing anon
-- SELECT would have broken the page outright.
--
-- That's no longer true: pyqbank.html has been migrated to two new/updated server.py endpoints
-- (GET /pyq-browse for the actual question rows, GET /pyq-chapters -- now also returning a
-- `total` field -- for subject/chapter counts), both using the service-role key, which bypasses
-- RLS regardless of this policy. Every OTHER server.py function that reads pyq (search_pyq,
-- get_mock_test_questions, get_personalised_test_questions, start_personalised_catalog_test) was
-- also switched off the anon key as part of this same change, specifically so this migration
-- wouldn't silently break any of them the moment it runs.
--
-- RLS stays ENABLED (already was, from lock_down_pyq_rls.sql) -- this just drops the permissive
-- SELECT policy, which makes the table default-deny for anon/authenticated (no matching policy =
-- denied), same "no policy = no access" pattern already applied to ncert_content and
-- personalised_test_sets. Safe to re-run -- DROP POLICY IF EXISTS avoids an error if this has
-- already been applied.

drop policy if exists "pyq_public_select" on public.pyq;

-- ===== add_diagrams_hi_fields_to_match_diagrams.sql =====
-- Diagram language-awareness fix (2026-09-20): match_diagrams never returned name_hi/
-- description_hi even though the diagrams table has carried both columns since the bilingual
-- diagram-upload work (diagram_upload_tool memory). /diagram-match's response was built straight
-- from this RPC's own return row, so even a diagram WITH real Hindi content filled in could never
-- reach chat.html's Show Diagram flow -- confirmed live: zero of the current 14 diagrams have
-- name_hi set yet (pyq_diagram_hindi_content_gap memory), so this was undetectable until now, but
-- the gap is real and would silently misfire the moment Hindi diagram content is added.
--
-- Purely additive to the returned columns -- matching/ordering/threshold logic (the embedding
-- comparison itself) is untouched. The embedding column itself is still built from English
-- name/description/chapter only (build_diagram_embedding_text, server.py) -- this migration does
-- NOT add Hindi-aware matching, only Hindi-aware display of whatever already matched.
--
-- Postgres won't let CREATE OR REPLACE change an existing function's return type (same issue
-- add_diagrams_importance_rating.sql already hit), so the old signature is dropped first -- this
-- is still non-destructive, it just recreates the function with importance_rating (added by that
-- migration) plus the two new hi columns.
drop function if exists match_diagrams(vector(1536), float, int, text);

create or replace function match_diagrams (
  query_embedding vector(1536),
  match_threshold float,
  match_count int,
  filter_chapter text default null
)
returns table (
  id bigint,
  subject text,
  chapter text,
  name text,
  description text,
  name_hi text,
  description_hi text,
  image_url text,
  importance_rating smallint,
  similarity float
)
language sql stable
as $$
  select
    diagrams.id,
    diagrams.subject,
    diagrams.chapter,
    diagrams.name,
    diagrams.description,
    diagrams.name_hi,
    diagrams.description_hi,
    diagrams.image_url,
    diagrams.importance_rating,
    1 - (diagrams.embedding <=> query_embedding) as similarity
  from diagrams
  where diagrams.reviewed = true
    and diagrams.embedding is not null
    and (filter_chapter is null or diagrams.chapter = filter_chapter)
    and 1 - (diagrams.embedding <=> query_embedding) > match_threshold
  order by diagrams.embedding <=> query_embedding
  limit match_count;
$$;

-- ===== create_response_feedback_table.sql =====
-- Thumbs up/down on any AI chat response (chat.html's message toolbar, next to Copy). Purely a
-- review log for Mustafa to spot response-quality patterns later -- no feature reads this table
-- back today, so it's kept deliberately small: a snapshot of the question/answer text at the time
-- of the vote (not a live join to `chats`, since retry/edit can change that message's content
-- later), the rating, and an optional "what was wrong?" comment for a thumbs-down.
--
-- Deliberately no FK to chats.id -- that table predates this repo's create-table-via-SQL-file
-- convention and its schema isn't declared anywhere in SQL, so chat_id is stored as a plain
-- reference-only uuid (nullable: best-effort, in the rare case a vote is cast before the chat's
-- own Supabase row exists yet).
create table if not exists public.response_feedback (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  chat_id uuid,
  msg_index int not null,
  question_text text,
  answer_text text,
  rating text not null check (rating in ('up', 'down')),
  comment text,
  created_at timestamptz not null default now()
);

create index if not exists idx_response_feedback_user_id on public.response_feedback (user_id);
create index if not exists idx_response_feedback_created_at on public.response_feedback (created_at);

-- chat.html writes this directly with the anon-key client (matching saved_questions' existing
-- client-direct pattern, rather than a new FastAPI endpoint for something this small) -- RLS scopes
-- every student to their own rows for insert/select/update (switching up<->down, adding a comment
-- after the fact) and delete (toggling a vote off removes the row).
alter table public.response_feedback enable row level security;

create policy "Users can insert their own feedback" on public.response_feedback
  for insert to authenticated with check (auth.uid() = user_id);

create policy "Users can view their own feedback" on public.response_feedback
  for select to authenticated using (auth.uid() = user_id);

create policy "Users can update their own feedback" on public.response_feedback
  for update to authenticated using (auth.uid() = user_id);

create policy "Users can delete their own feedback" on public.response_feedback
  for delete to authenticated using (auth.uid() = user_id);

-- ===== alter_provider_usage_log_add_classify_difficulty_endpoint.sql =====
-- Widens provider_usage_log's endpoint CHECK constraint to also allow '/classify-difficulty' --
-- create_provider_usage_log_table.sql originally scoped this to just ('/chat', '/solve'), the
-- only two endpoints that spent real provider tokens at the time. classify_difficulty() has
-- always made a real, unlogged DeepSeek call from both /classify-difficulty (live, on-demand,
-- triggered by ordinary student page loads) and /admin/backfill-difficulty (the one-time sweep) --
-- this migration is what lets the code fix that now logs both of those actually succeed at
-- inserting, instead of failing the CHECK constraint and being silently swallowed by the
-- existing best-effort try/except around every log_provider_usage() call.
--
-- Both routes share the same '/classify-difficulty' endpoint tag rather than getting two separate
-- values -- they're the same underlying operation (classify one question's difficulty), just
-- triggered two different ways; splitting the tag would only fragment cost analytics for no
-- benefit.
--
-- Safe to run once in the Supabase SQL editor -- purely widens an existing constraint, touches no
-- existing rows.
alter table public.provider_usage_log drop constraint if exists provider_usage_log_endpoint_check;
alter table public.provider_usage_log add constraint provider_usage_log_endpoint_check
  check (endpoint in ('/chat', '/solve', '/classify-difficulty'));

-- ===== alter_provider_usage_log_add_ensure_correct_answer_endpoint.sql =====
-- Widens provider_usage_log's endpoint CHECK constraint to also allow '/ensure-correct-answer' --
-- same gap, same fix shape as alter_provider_usage_log_add_classify_difficulty_endpoint.sql did
-- for '/classify-difficulty'. solve_correct_answer() has always made a real, unlogged DeepSeek
-- call from both /ensure-correct-answer (live, triggered by a student clicking a blank-answer
-- PYQ's option) and /admin/pyq-backfill-correct-answer (the one-time sweep) -- this migration is
-- what lets the code fix that now logs both of those actually succeed at inserting.
--
-- A distinct tag from '/classify-difficulty' (not reused) -- unlike that fix's own live+admin
-- pair, which share a tag because they're the exact same operation triggered two ways, resolving
-- a correct_answer is a genuinely different operation from rating difficulty and deserves its own
-- bucket in cost analytics.
--
-- Safe to run once in the Supabase SQL editor -- purely widens an existing constraint, touches no
-- existing rows.
alter table public.provider_usage_log drop constraint if exists provider_usage_log_endpoint_check;
alter table public.provider_usage_log add constraint provider_usage_log_endpoint_check
  check (endpoint in ('/chat', '/solve', '/classify-difficulty', '/ensure-correct-answer'));

-- ===== alter_provider_usage_log_add_chat_summary_endpoint.sql =====
-- Widens provider_usage_log's endpoint CHECK constraint to also allow '/chat-summary' -- the new
-- running-summary layer on top of /chat's sliding-2 window makes a real, fire-and-forget DeepSeek
-- call (_update_running_summary) every time a /chat text doubt's exchange falls out of the
-- sliding-2 window. A distinct tag from '/chat' itself (not reused) -- this is a genuinely
-- separate backend operation (background summarization) from the student-facing answer call, and
-- deserves its own bucket in cost analytics, same reasoning as '/ensure-correct-answer' getting
-- its own tag instead of reusing '/classify-difficulty''s.
--
-- Safe to run once in the Supabase SQL editor -- purely widens an existing constraint, touches no
-- existing rows.
alter table public.provider_usage_log drop constraint if exists provider_usage_log_endpoint_check;
alter table public.provider_usage_log add constraint provider_usage_log_endpoint_check
  check (endpoint in ('/chat', '/solve', '/classify-difficulty', '/ensure-correct-answer', '/chat-summary'));

-- ===== alter_provider_usage_log_add_chat_summary_truncated_endpoint.sql =====
-- Widens provider_usage_log's endpoint CHECK constraint to also allow
-- '/chat-summary-truncated' -- a distinct tag from '/chat-summary' used ONLY when the running-
-- summary background call (_update_running_summary) hit its max_tokens cap and got cut off
-- mid-generation (stop_reason == "max_tokens") instead of stopping naturally. Visibility only --
-- a truncated summary is still used exactly as before (no retry, no behavior change), this just
-- makes the event queryable (by endpoint + the existing user_id/created_at columns) instead of
-- invisible, so a recurrence of the original replace-instead-of-merge bug's mechanical cousin
-- (facts silently dropped because they didn't fit in the cap) can actually be noticed.
--
-- Re-lists '/chat-summary' too (not just appends) so this migration is self-sufficient whether
-- or not alter_provider_usage_log_add_chat_summary_endpoint.sql has already been run -- re-adding
-- an already-allowed literal to a CHECK constraint is a no-op, not an error.
--
-- Safe to run once in the Supabase SQL editor -- purely widens an existing constraint, touches no
-- existing rows.
alter table public.provider_usage_log drop constraint if exists provider_usage_log_endpoint_check;
alter table public.provider_usage_log add constraint provider_usage_log_endpoint_check
  check (endpoint in ('/chat', '/solve', '/classify-difficulty', '/ensure-correct-answer', '/chat-summary', '/chat-summary-truncated'));

-- ===== exclude_appendix_from_match_ncert.sql =====
-- Excludes Appendix rows from match_ncert's candidate pool at the SQL level, instead of only
-- filtering them out of the top-N results after the fact in search_ncert() (server.py). With
-- match_count typically 1-3, an Appendix chunk sitting in the raw top-N can crowd out a
-- genuinely relevant chapter that would otherwise have ranked in that window -- confirmed live:
-- Hindi queries about Mendel's law of segregation had Appendix chunks occupying 2 of the top 3
-- raw slots (a coincidental lexical collision on the shared root word "पृथक्"/separate), while
-- the actually-correct Genetics chapter ranked #6.
--
-- Safe to do universally (not language-conditional): server.py's NCERT_NON_CHAPTER_LABELS
-- filter already strips Appendix from every citation today, for both languages -- Appendix was
-- never actually reachable as an answer source before this change either. This only changes
-- which REAL chapters get a chance to compete for the top-N slots; it removes no working
-- behavior a student could previously get an answer from.
--
-- Preliminary Pages/Answer Key are left alone here -- Appendix is the only one of the three
-- NCERT_NON_CHAPTER_LABELS entries confirmed (via live testing) to actually win real-topic
-- matches; add the same WHERE clause for the others if they're ever observed doing the same.
--
-- Run this in the Supabase SQL editor. This repo has no DDL/DATABASE_URL access to inspect the
-- live function definition directly, so this is a best-effort reconstruction based on its known
-- call signature and return shape as used in server.py -- if any column name/type here doesn't
-- match the live schema, this will fail loudly with a clear Postgres error rather than silently
-- doing the wrong thing, so it's safe to attempt.

create or replace function match_ncert(
  query_embedding vector(1536),
  match_threshold float,
  match_count int,
  filter_language text default null
)
returns table (
  id uuid,
  subject text,
  class int,
  chapter_name text,
  chapter_name_en text,
  language text,
  content text,
  similarity float
)
language sql stable
as $$
  select
    ncert_content.id,
    ncert_content.subject,
    ncert_content.class,
    ncert_content.chapter_name,
    ncert_content.chapter_name_en,
    ncert_content.language,
    ncert_content.content,
    1 - (ncert_content.embedding <=> query_embedding) as similarity
  from ncert_content
  where 1 - (ncert_content.embedding <=> query_embedding) > match_threshold
    and (filter_language is null or ncert_content.language = filter_language)
    and coalesce(ncert_content.chapter_name_en, ncert_content.chapter_name) != 'Appendix'
  order by ncert_content.embedding <=> query_embedding
  limit match_count;
$$;

-- ===== add_solution_open_to_question_reports.sql =====
-- Records whether the student had the solution panel open at the moment they filed a report --
-- lets admin-pyq-preview.html's Reports view tell "reported the explanation itself" (new
-- reason='solution_wrong', only offered client-side while Hide Solution is showing) apart from a
-- report filed before ever opening the solution, without needing a second table or endpoint.
-- Nullable/defaulted false rather than required: existing rows predate this column and never
-- captured the panel's state, so they default to false (a question reported with the panel never
-- opened) which is the correct, truthful value for all of them, not an unknown placeholder.
-- Safe to re-run -- ADD COLUMN IF NOT EXISTS avoids duplicate-column errors.

alter table public.question_reports
  add column if not exists solution_open_at_report boolean not null default false;

-- ===== anonymise_referrals_diagram_reports.sql =====
-- Lets POST /account/delete (server.py) ANONYMISE a deleted student's rows in these tables
-- instead of deleting them: their user id is set to NULL, the row itself stays.
--   referrals.referrer_id / referred_id -- keeps the OTHER student's referral history and
--     completed-referral count intact when one side of a referral deletes their account.
--   diagram_reports.user_id / question_reports.user_id -- keeps the content-quality signal
--     (which diagrams/questions were reported, and why) after the reporter is gone.
-- All four columns were NOT NULL, so the anonymise step would fail without this.
--
-- Safe to run more than once. No data changes -- only drops the NOT NULL constraints.
-- referrals.referred_id's UNIQUE constraint is unaffected: Postgres allows any number of NULLs
-- in a unique column, so several anonymised rows can coexist.
--
-- Run BEFORE deploying the /account/delete endpoint -- until then every deletion aborts at its
-- first step (anonymising), before any of the student's data has been deleted.

alter table public.referrals alter column referrer_id drop not null;
alter table public.referrals alter column referred_id drop not null;
alter table public.diagram_reports alter column user_id drop not null;
alter table public.question_reports alter column user_id drop not null;

-- ===== alter_response_feedback_add_review_fields.sql =====
-- Admin review fields for response_feedback (Feedback tab in admin-dashboard.html, 2026-10-13).
--
-- Extends the existing table rather than creating a new one, so every vote already collected
-- stays reviewable and the mobile app (which still writes this table directly with the anon key,
-- see neet-ai-mobile/src/lib/chatStore.tsx) keeps working unchanged.
--
--   reviewed / reviewed_at / admin_note  -- set only by POST /admin/feedback/{id}/review
--   model        -- provider that generated the rated reply, inferred server-side from
--                   provider_usage_log at vote time (null when it couldn't be matched)
--   text_source  -- 'server': question/answer copied by POST /feedback from the stored chats row;
--                   'client': text as sent by the app (direct anon-key insert, or the chat row
--                   wasn't saved yet). null = rows from before this migration (all client-sent).
alter table public.response_feedback
  add column if not exists reviewed boolean not null default false,
  add column if not exists reviewed_at timestamptz,
  add column if not exists admin_note text,
  add column if not exists model text,
  add column if not exists text_source text check (text_source in ('server', 'client'));

-- Admin list is always "newest first, optionally filtered by rating/reviewed".
create index if not exists idx_response_feedback_rating_reviewed_created
  on public.response_feedback (rating, reviewed, created_at desc);

-- The existing per-user RLS policies stay (the mobile app still inserts/updates/deletes its own
-- rows directly), which means a student could otherwise write the admin/server-owned columns on
-- their own rows through the anon-key API -- e.g. insert with reviewed=true, or edit the
-- question/answer snapshot after the fact. This trigger pins those columns whenever the write
-- comes from a student session (role authenticated/anon); the service-role key used by
-- server.py is unaffected.
create or replace function public.response_feedback_guard_fields()
returns trigger
language plpgsql
as $$
begin
  if current_user in ('authenticated', 'anon') then
    if tg_op = 'INSERT' then
      new.reviewed := false;
      new.reviewed_at := null;
      new.admin_note := null;
      new.model := null;
      new.text_source := 'client';
    else
      new.reviewed := old.reviewed;
      new.reviewed_at := old.reviewed_at;
      new.admin_note := old.admin_note;
      new.model := old.model;
      new.text_source := old.text_source;
      new.user_id := old.user_id;
      new.chat_id := old.chat_id;
      new.msg_index := old.msg_index;
      new.question_text := old.question_text;
      new.answer_text := old.answer_text;
      new.created_at := old.created_at;
    end if;
  end if;
  return new;
end;
$$;

drop trigger if exists response_feedback_guard_fields on public.response_feedback;
create trigger response_feedback_guard_fields
  before insert or update on public.response_feedback
  for each row execute function public.response_feedback_guard_fields();

-- ===== create_session_feedback_table.sql =====
-- Session-level feedback: the one-line "How is NEET-AI doing this session?" strip above chat.html's
-- input (Bad / Fine / Good, optional "What went wrong?" comment on Bad). Reviewed in
-- admin-dashboard.html's Feedback tab under "Session ratings".
--
-- Deliberately no conversation text: only the rating, the optional comment, which chat was open
-- (reference-only uuid, same no-FK reasoning as response_feedback.chat_id) and how many AI replies
-- the student had received in that page session.
--
-- chat.html writes through server.py's POST /session-feedback (service role; user taken from the
-- verified JWT, one write per user per hour). It reads the student's own latest row directly with
-- the anon key to respect the 14-day "already rated" cooldown across devices.
create table if not exists public.session_feedback (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  rating text not null check (rating in ('bad', 'fine', 'good')),
  comment text check (comment is null or char_length(comment) <= 500),
  chat_id uuid,
  ai_reply_count int not null default 0 check (ai_reply_count >= 0),
  created_at timestamptz not null default now()
);

-- "Latest rating for this student" (cooldown check + server rate limit) and the admin list
-- ("newest first, optionally filtered by rating").
create index if not exists idx_session_feedback_user_created on public.session_feedback (user_id, created_at desc);
create index if not exists idx_session_feedback_rating_created on public.session_feedback (rating, created_at desc);

-- Students can insert and read only their own rows. No update/delete policy exists, so both are
-- denied for client roles; the privileges are revoked too so that holds even if a permissive
-- policy is added by mistake later. The service-role key used by server.py bypasses RLS.
alter table public.session_feedback enable row level security;

drop policy if exists "Students can insert their own session feedback" on public.session_feedback;
create policy "Students can insert their own session feedback" on public.session_feedback
  for insert to authenticated with check (auth.uid() = user_id);

drop policy if exists "Students can view their own session feedback" on public.session_feedback;
create policy "Students can view their own session feedback" on public.session_feedback
  for select to authenticated using (auth.uid() = user_id);

revoke all on public.session_feedback from anon;
revoke update, delete, truncate on public.session_feedback from authenticated;

-- A direct anon-key insert could otherwise backdate or future-date created_at, which would skew
-- that student's own cooldown and the admin ordering. Pin it for client roles (same
-- current_user check as response_feedback_guard_fields).
create or replace function public.session_feedback_guard_fields()
returns trigger
language plpgsql
as $$
begin
  if current_user in ('authenticated', 'anon') then
    new.created_at := now();
  end if;
  return new;
end;
$$;

drop trigger if exists session_feedback_guard_fields on public.session_feedback;
create trigger session_feedback_guard_fields
  before insert on public.session_feedback
  for each row execute function public.session_feedback_guard_fields();

-- ===== create_mock_test_attempts_table.sql =====
-- Server-side mock-test attempts (secure grading path, 2026-10-15). See MOCKTEST_GRADING_NOTES.md.
--
-- POST /mock-tests/attempts records one row per started test: who, which questions (in the order
-- served), when it started (server clock) and how long it may run. POST
-- /mock-tests/attempts/{id}/submit claims the row once (submitted_at, the student's answers,
-- is_late, and a pre-assigned result_id), grades on the server and writes the normal mock_results
-- row under that result_id -- which is what makes a repeat submit return the same result instead
-- of a duplicate. Only server.py (service-role key) ever writes here.
create table if not exists public.mock_test_attempts (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  kind text not null check (kind in ('random', 'official', 'personalised', 'personalised_catalog')),
  mock_test_id bigint references public.mock_tests(id) on delete set null,
  -- pyq ids (uuid text) or mock_test_questions ids (bigint as text), in the order served.
  question_ids text[] not null check (cardinality(question_ids) between 1 and 300),
  duration_seconds integer not null check (duration_seconds > 0),
  started_at timestamptz not null default now(),
  submitted_at timestamptz,
  answers jsonb,          -- {question_id: 'a'..'d'} as submitted; fixed once submitted
  is_late boolean,        -- submitted after started_at + duration + MOCK_TEST_SUBMIT_GRACE_SECONDS
  result_id uuid unique,  -- mock_results.id for this attempt (no FK: assigned just before the row exists)
  created_at timestamptz not null default now()
);

create index if not exists idx_mock_test_attempts_user_started on public.mock_test_attempts (user_id, started_at desc);

-- Students may read their own attempts and nothing else; all writes go through server.py.
alter table public.mock_test_attempts enable row level security;

drop policy if exists "Students can view their own mock test attempts" on public.mock_test_attempts;
create policy "Students can view their own mock test attempts" on public.mock_test_attempts
  for select to authenticated using (auth.uid() = user_id);

revoke all on public.mock_test_attempts from anon;
revoke insert, update, delete, truncate on public.mock_test_attempts from authenticated;

-- Close the answer-key hole on official mock tests: this policy let anyone holding the page's
-- anon key read every column of a published test's questions, correct_answer included.
-- server.py now reads mock_test_questions only with the service-role key
-- (/mock-tests/{id}/questions, /mock-tests/attempts, /classify-difficulty, admin tools), and no web
-- page or app screen queries this table directly, so nothing else depends on the policy.
drop policy if exists "mock_test_questions_public_select" on public.mock_test_questions;

-- ===== create_chat_uploads_bucket.sql =====
-- STEP 2 (create the bucket) --------------------------------------------------------------------
-- 20 MB = the largest PDF any plan allows (server.py MAX_CHAT_PDF_BYTES); images are capped at
-- 8 MB by the backend. Only the types the upload endpoints actually write.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('chat-uploads', 'chat-uploads', false, 20971520,
        array['image/jpeg', 'image/png', 'image/webp', 'image/gif', 'application/pdf'])
on conflict (id) do update
  set public = false,
      file_size_limit = excluded.file_size_limit,
      allowed_mime_types = excluded.allowed_mime_types;



-- ===== drop_unused_tables.sql =====
-- SKIPPED: drop_unused_tables.sql -- drops public.usage_limits and public."ncert-daigrams" (a mistakenly-named table, not the storage bucket) -- neither has a CREATE script anywhere in this repo (created ad hoc in the dashboard, then decommissioned); they will never exist on a fresh DB, so there is nothing to drop

-- ===== retention_cleanup.sql =====
-- retention_cleanup.sql: PART 0 (manual dashboard step: enable pg_cron/pg_net, add
-- two Vault secrets by hand) is a one-time manual post-deploy step, same as production --
-- see docs/staging.md. PART 3 (dry-run reads) and PART 4 (the live run + cron.schedule
-- calls) are skipped here: cron.schedule would hard-fail on a fresh project before PART 0's
-- manual step has been done, which would break "every statement safe to run once on an
-- empty database". Run PART 0 by hand, then PART 3/4 from the original file, after this
-- script has been applied.

-- PART 1 (schema: run once) -----------------------------------------------------------------------
-- Anonymising feedback means clearing user_id, which was NOT NULL on these two.
alter table public.response_feedback alter column user_id drop not null;
alter table public.session_feedback alter column user_id drop not null;

-- The cleanup filters by date; without these indexes every daily run would scan whole tables.
create index if not exists guest_usage_log_usage_date_idx on public.guest_usage_log (usage_date);
-- guest_device_usage_log and its index come from create_guest_device_usage_log.sql (run that first).
create index if not exists usage_log_usage_date_idx on public.usage_log (usage_date);
create index if not exists active_sessions_last_active_at_idx on public.active_sessions (last_active_at);
create index if not exists media_doubt_log_created_at_idx on public.media_doubt_log (created_at);
create index if not exists max_usage_alerts_created_at_idx on public.max_usage_alerts (created_at);
create index if not exists provider_usage_log_created_at_idx on public.provider_usage_log (created_at);
create index if not exists question_reports_created_at_idx on public.question_reports (created_at);
create index if not exists diagram_reports_created_at_idx on public.diagram_reports (created_at);
create index if not exists response_feedback_created_at_idx on public.response_feedback (created_at);
create index if not exists session_feedback_created_at_idx on public.session_feedback (created_at);
create index if not exists chats_user_id_idx on public.chats (user_id);

-- Counts from every run. No personal data except, for the file sweep, the deleted files' names
-- (<user_id>/<hex>.<ext>), kept 90 days so a wrong deletion could be traced.
create table if not exists public.retention_runs (
  id bigint generated always as identity primary key,
  job text not null,
  dry_run boolean not null,
  ran_at timestamptz not null default now(),
  summary jsonb not null
);
alter table public.retention_runs enable row level security;
revoke all on public.retention_runs from anon, authenticated;

-- Which chat files each chat links to, maintained by the trigger below. Only a candidate filter for
-- the sweep (which re-checks the chats themselves), so a missed trigger can never delete a file.
create table if not exists public.chat_upload_refs (
  chat_id uuid not null references public.chats (id) on delete cascade,
  user_id uuid not null,
  file_hex text not null,
  primary key (chat_id, file_hex)
);
create index if not exists chat_upload_refs_user_hex_idx on public.chat_upload_refs (user_id, file_hex);
alter table public.chat_upload_refs enable row level security;
revoke all on public.chat_upload_refs from anon, authenticated;

-- Never lets a chat save fail: any error is swallowed (logged as a warning) and the sweep's re-check
-- covers for it. Skips the regex entirely for the common case of a chat with no attachments.
create or replace function public.sync_chat_upload_refs() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
  begin
    delete from public.chat_upload_refs where chat_id = new.id;
    if new.user_id is not null and new.messages is not null and strpos(new.messages::text, 'chat-upload') > 0 then
      insert into public.chat_upload_refs (chat_id, user_id, file_hex)
      select distinct new.id, new.user_id, m[1]
      from regexp_matches(new.messages::text, 'chat-upload(?:s/|://)(?:[0-9a-f-]{36}/)?(?:pdfs/)?([0-9a-f]{32})\.', 'g') as m
      on conflict do nothing;
    end if;
  exception when others then
    raise warning 'sync_chat_upload_refs: chat %: %', new.id, sqlerrm;
  end;
  return null;
end $$;

drop trigger if exists chats_sync_upload_refs on public.chats;
create trigger chats_sync_upload_refs
  after insert or update of messages, user_id on public.chats
  for each row execute function public.sync_chat_upload_refs();

-- Backfill for the chats that already exist.
insert into public.chat_upload_refs (chat_id, user_id, file_hex)
select distinct c.id, c.user_id, m[1]
from public.chats c,
     regexp_matches(c.messages::text, 'chat-upload(?:s/|://)(?:[0-9a-f-]{36}/)?(?:pdfs/)?([0-9a-f]{32})\.', 'g') as m
where c.user_id is not null
on conflict do nothing;


-- PART 2 (the cleanup functions) ------------------------------------------------------------------
-- One rule: delete (p_set null) or update (p_set = 'col = null, ...') rows matching p_where, in
-- batches of p_batch rows by ctid, at most p_max_batches batches. Dry run = count only.
create or replace function public._retention_apply(p_table text, p_where text, p_set text, p_dry_run boolean, p_batch int, p_max_batches int)
returns jsonb language plpgsql security definer set search_path = public, pg_temp as $$
declare
  v_n bigint;
  v_total bigint := 0;
  v_batches int := 0;
begin
  if p_dry_run then
    execute format('select count(*) from %s where %s', p_table, p_where) into v_n;
    return jsonb_build_object('eligible', v_n);
  end if;
  loop
    if p_set is null then
      execute format('delete from %1$s where ctid = any (array(select ctid from %1$s where %2$s limit %3$s))', p_table, p_where, p_batch);
    else
      execute format('update %1$s set %4$s where ctid = any (array(select ctid from %1$s where %2$s limit %3$s))', p_table, p_where, p_batch, p_set);
    end if;
    get diagnostics v_n = row_count;
    v_total := v_total + v_n;
    v_batches := v_batches + 1;
    exit when v_n < p_batch or v_batches >= p_max_batches;
  end loop;
  return jsonb_build_object(case when p_set is null then 'deleted' else 'anonymised' end, v_total, 'capped', v_n >= p_batch);
end $$;

create or replace function public.run_retention_cleanup(p_dry_run boolean default true, p_batch int default 10000, p_max_batches int default 20)
returns jsonb language plpgsql security definer set search_path = public, pg_temp as $$
declare
  -- guest_usage_log / usage_log store the IST calendar day (server.py), so cut off on IST days too.
  v_ist_today date := (now() at time zone 'Asia/Kolkata')::date;
  v_rules text[][] := array[
    -- label,                         table,                       where,                                                                                    set
    array['guest_usage_log',          'public.guest_usage_log',    format('usage_date < %L', v_ist_today - 30),                                              null],
    array['guest_device_usage_log',   'public.guest_device_usage_log', format('usage_date < %L', v_ist_today - 30),                                          null],
    array['active_sessions',          'public.active_sessions',    $w$last_active_at < now() - interval '90 days'$w$,                                       null],
    array['media_doubt_log',          'public.media_doubt_log',    $w$created_at < now() - interval '90 days'$w$,                                           null],
    array['answer_cache',             'public.answer_cache',       $w$created_at < now() - interval '30 days'$w$,                                           null],
    array['answer_cache_log',         'public.answer_cache_log',   $w$created_at < now() - interval '90 days'$w$,                                           null],
    array['usage_log',                'public.usage_log',          format('usage_date < %L', (v_ist_today - interval '12 months')::date),                   null],
    array['max_usage_alerts',         'public.max_usage_alerts',   $w$created_at < now() - interval '12 months'$w$,                                         null],
    array['provider_usage_log.user',  'public.provider_usage_log', $w$user_id is not null and created_at < now() - interval '12 months'$w$,                 'user_id = null'],
    array['provider_usage_log',       'public.provider_usage_log', $w$created_at < now() - interval '24 months'$w$,                                         null],
    array['question_reports',         'public.question_reports',   $w$user_id is not null and created_at < now() - interval '12 months'$w$,                 'user_id = null'],
    array['diagram_reports',          'public.diagram_reports',    $w$user_id is not null and created_at < now() - interval '12 months'$w$,                 'user_id = null'],
    array['response_feedback',        'public.response_feedback',  $w$(user_id is not null or chat_id is not null) and created_at < now() - interval '12 months'$w$, 'user_id = null, chat_id = null'],
    array['session_feedback',         'public.session_feedback',   $w$(user_id is not null or chat_id is not null) and created_at < now() - interval '12 months'$w$, 'user_id = null, chat_id = null'],
    array['auth.audit_log_entries',   'auth.audit_log_entries',    $w$created_at < now() - interval '12 months'$w$,                                         null],
    array['cron.job_run_details',     'cron.job_run_details',      $w$end_time < now() - interval '30 days'$w$,                                             null],
    array['retention_runs',           'public.retention_runs',     $w$ran_at < now() - interval '90 days'$w$,                                               null]
  ];
  v_summary jsonb := '{}'::jsonb;
  v_result jsonb;
  v_total bigint;
  i int;
begin
  for i in 1 .. array_length(v_rules, 1) loop
    begin
      v_result := public._retention_apply(v_rules[i][2], v_rules[i][3], v_rules[i][4], p_dry_run, p_batch, p_max_batches);
      if p_dry_run then
        execute format('select count(*) from %s', v_rules[i][2]) into v_total;
        v_result := v_result || jsonb_build_object('total_rows', v_total);
      end if;
    exception when others then
      -- One table failing (e.g. no permission on auth.audit_log_entries) never stops the others.
      v_result := jsonb_build_object('error', sqlerrm);
    end;
    v_summary := v_summary || jsonb_build_object(v_rules[i][1], v_result);
  end loop;
  insert into public.retention_runs (job, dry_run, summary) values ('rows', p_dry_run, v_summary);
  return v_summary;
end $$;

create or replace function public.sweep_orphan_chat_uploads(p_dry_run boolean default true, p_min_age interval default '7 days', p_max_files int default 1000)
returns jsonb language plpgsql security definer set search_path = public, pg_temp as $$
declare
  v_names text[];
  v_unexpected bigint;
  v_url text;
  v_key text;
  v_name text;
  v_summary jsonb;
begin
  with candidates as materialized (
    select o.name, o.created_at,
           split_part(o.name, '/', 1)::uuid as owner,
           substring(o.name from '([0-9a-f]{32})\.[a-z]+$') as file_hex
    from storage.objects o
    where o.bucket_id = 'chat-uploads'
      and o.created_at < now() - p_min_age
      and o.name ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/(pdfs/)?[0-9a-f]{32}\.(jpg|jpeg|png|webp|gif|pdf)$'
  )
  select array_agg(name order by created_at) into v_names
  from (
    select c.name, c.created_at
    from candidates c
    where not exists (select 1 from public.chat_upload_refs r where r.user_id = c.owner and r.file_hex = c.file_hex)
      and not exists (select 1 from public.chats ch where ch.user_id = c.owner and strpos(ch.messages::text, c.file_hex) > 0)
    order by c.created_at
    limit p_max_files
  ) s;

  -- Anything the backend wouldn't have written; never deleted automatically, just reported.
  select count(*) into v_unexpected
  from storage.objects o
  where o.bucket_id = 'chat-uploads'
    and o.name !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/(pdfs/)?[0-9a-f]{32}\.(jpg|jpeg|png|webp|gif|pdf)$';

  if not p_dry_run and coalesce(array_length(v_names, 1), 0) > 0 then
    select decrypted_secret into v_url from vault.decrypted_secrets where name = 'retention_project_url';
    select decrypted_secret into v_key from vault.decrypted_secrets where name = 'retention_service_role_key';
    if v_url is null or v_key is null then
      raise exception 'Vault secrets retention_project_url / retention_service_role_key are missing (PART 0)';
    end if;
    -- Queued now, sent by pg_net's worker after this transaction commits (about 200 per second).
    -- A delete that fails leaves the file in place, so tomorrow's run simply finds it again.
    foreach v_name in array v_names loop
      perform net.http_delete(
        url := rtrim(v_url, '/') || '/storage/v1/object/chat-uploads/' || v_name,
        headers := jsonb_build_object('apikey', v_key),
        timeout_milliseconds := 10000
      );
    end loop;
  end if;

  v_summary := jsonb_build_object(
    case when p_dry_run then 'orphans_found' else 'delete_requests_sent' end, coalesce(array_length(v_names, 1), 0),
    'capped', coalesce(array_length(v_names, 1), 0) >= p_max_files,
    'unexpected_names', v_unexpected,
    'min_age', p_min_age::text,
    'files', coalesce(to_jsonb(v_names), '[]'::jsonb)
  );
  insert into public.retention_runs (job, dry_run, summary) values ('chat_uploads', p_dry_run, v_summary);
  return v_summary;
end $$;

-- Supabase grants EXECUTE on new public functions to anon/authenticated by default -- without these
-- revokes any student could call them through the API.
revoke all on function public._retention_apply(text, text, text, boolean, int, int) from public, anon, authenticated;
revoke all on function public.run_retention_cleanup(boolean, int, int) from public, anon, authenticated;
revoke all on function public.sweep_orphan_chat_uploads(boolean, interval, int) from public, anon, authenticated;
revoke all on function public.sync_chat_upload_refs() from public, anon, authenticated;



-- ===== create_guest_device_usage_log.sql =====
-- Guest daily AI budget per device (rate-limit redesign, 2026-10-17).
--
-- Carrier NAT puts many students behind one public IP, so the guest budget (14,000 tokens a day)
-- moves from the IP to the device: the random X-Device-Id the website already generates. The
-- existing guest_usage_log stays, now as the per-IP total of every guest's tokens: server.py stops
-- new guest answers from an IP once that total reaches 280,000 in an IST day (20 guests' worth),
-- so making up device ids gets one IP no further than that.
--
-- Written only by server.py with the service-role key (log_token_usage, /guest-usage-status,
-- /merge-guest-usage). Rows older than 30 days are deleted by run_retention_cleanup()
-- (retention_cleanup.sql).
--
-- Run once in the Supabase SQL editor BEFORE deploying the server.py that uses it -- until then
-- that server.py fails open on the device budget (guests limited only by the per-IP total).
-- Safe to re-run.

create table if not exists public.guest_device_usage_log (
  device_id text not null check (char_length(device_id) between 1 and 64),
  usage_date date not null,           -- IST calendar day, same as guest_usage_log / usage_log
  tokens_used integer not null default 0,
  limit_reached_at timestamptz,       -- start of the 24h block once the day's budget is crossed
  primary key (device_id, usage_date)
);

-- The retention job deletes by date.
create index if not exists guest_device_usage_log_usage_date_idx on public.guest_device_usage_log (usage_date);

-- Service role only: RLS on with no policies, and no client privileges at all.
alter table public.guest_device_usage_log enable row level security;
revoke all on public.guest_device_usage_log from anon, authenticated;

-- Same job as increment_guest_usage for the IP table: add tokens to today's row, creating it.
create or replace function public.increment_guest_device_usage(p_device_id text, p_date date, p_tokens integer)
returns void
language sql
set search_path = public
as $$
  insert into public.guest_device_usage_log (device_id, usage_date, tokens_used)
  values (p_device_id, p_date, p_tokens)
  on conflict (device_id, usage_date)
  do update set tokens_used = public.guest_device_usage_log.tokens_used + excluded.tokens_used;
$$;

revoke execute on function public.increment_guest_device_usage(text, date, integer) from public, anon, authenticated;
grant execute on function public.increment_guest_device_usage(text, date, integer) to service_role;

-- Make the new table and function visible to the API straight away.
notify pgrst, 'reload schema';

-- ===== alter_provider_usage_log_cache_hits_and_endpoints.sql =====
-- provider_usage_log: cache-hit tokens, an output-cap flag, and every call that was being dropped.
-- Run this BEFORE deploying the matching server.py (2026-10-17 cost batch). Safe to re-run.
--
-- 1. cache_hit_tokens: the part of input_tokens the provider billed at its cache-hit rate. Until
--    now this only existed inside the cost figure (it had to be worked backwards from `cost`).
-- 2. output_capped: the reply stopped at its max_tokens (cut off). server.py also prints
--    "OUTPUT CAP HIT" for these.
-- 3. provider: 'deepseek-flash' is DeepSeek's current name for the Flash model ('deepseek-v4-flash'
--    is retired and kept only for old rows), and 'gemini-3.5-flash-lite-cache-storage' is the
--    hourly storage cost of the Gemini system-prompt cache -- every one of those rows was being
--    rejected by the old constraint, silently.
-- 4. endpoint: '/chat-verify' (the Qwen verification passes) and '/gemini-cache-storage' were also
--    being rejected; '/title', '/summarize-answer', '/chat-alternate-method' and
--    '/solve-alternate-method' were never logged at all and now are.
--
-- Existing rows are untouched (new columns default to 0 / false).

alter table public.provider_usage_log add column if not exists cache_hit_tokens integer not null default 0;
alter table public.provider_usage_log add column if not exists output_capped boolean not null default false;

alter table public.provider_usage_log drop constraint if exists provider_usage_log_provider_check;
alter table public.provider_usage_log add constraint provider_usage_log_provider_check
  check (provider in ('deepseek-flash', 'deepseek-v4-flash', 'qwen-flash', 'gemini-3.5-flash-lite',
                      'gemini-3.5-flash-lite-cache-storage'));

alter table public.provider_usage_log drop constraint if exists provider_usage_log_endpoint_check;
alter table public.provider_usage_log add constraint provider_usage_log_endpoint_check
  check (endpoint in ('/chat', '/solve', '/classify-difficulty', '/ensure-correct-answer', '/chat-summary',
                      '/chat-summary-truncated', '/chat-verify', '/gemini-cache-storage', '/title',
                      '/summarize-answer', '/chat-alternate-method', '/solve-alternate-method'));

-- Check: expect exactly two CHECK constraints, provider_usage_log_provider_check and
-- provider_usage_log_endpoint_check, both listing the values above. If a third, older provider or
-- endpoint check shows up under a different name, drop it -- it would still reject the new values.
select conname, pg_get_constraintdef(oid)
from pg_constraint
where conrelid = 'public.provider_usage_log'::regclass and contype = 'c';

-- ===== answer_cache_versioning.sql =====
-- answer_cache: versioned, language/style-keyed entries that expire, plus a hit/miss log.
-- Run this BEFORE deploying the matching server.py (2026-10-17 cost batch). Safe to re-run.
--
-- server.py now keys each entry on prompt version + language + answer style + the message text
-- (see _answer_cache_key), only for a chat's first message, and only serves rows that match the
-- current ANSWER_CACHE_PROMPT_VERSION and are under 30 days old. Rows written before this change
-- have no prompt_version, so they can never be served again -- cleanup_bad_answer_cache_rows.sql
-- deletes them.
--
-- Until this has been run, the new server code simply gets no cache hits and stores nothing (its
-- reads and writes fail and are treated as misses) -- it never errors.

-- 1. New columns on the cache itself (informational + used by the lookup filter).
alter table public.answer_cache add column if not exists prompt_version text;
alter table public.answer_cache add column if not exists language text;
alter table public.answer_cache add column if not exists answer_style text;

-- 2. Stores are upserts on question_hash (an expired row for the same key gets replaced), which
--    needs a unique index. There are no duplicate hashes today (checked 2026-10-17, 113 rows).
create unique index if not exists answer_cache_question_hash_key on public.answer_cache (question_hash);
-- For the 30-day retention delete (retention_cleanup.sql).
create index if not exists answer_cache_created_at_idx on public.answer_cache (created_at);

-- 3. One row per lookup (hit / miss / skip, with the skip reason: history, retry, media) and per
--    store decision (stored / not_stored, with the reason: clarifying, name, capped, corrected,
--    personalised, self_correction, ...). No user id and no message text -- just the question
--    hash, so repeat questions can be counted.
create table if not exists public.answer_cache_log (
  id bigint generated by default as identity primary key,
  created_at timestamptz not null default now(),
  event text not null check (event in ('hit', 'miss', 'skip', 'stored', 'not_stored')),
  reason text,
  question_hash text,
  prompt_version text,
  language text,
  answer_style text,
  is_guest boolean not null default false
);
create index if not exists answer_cache_log_created_at_idx on public.answer_cache_log (created_at);

-- Internal telemetry: service-role only, same as provider_usage_log -- no anon/authenticated policy.
alter table public.answer_cache_log enable row level security;

-- Handy afterwards: hit rate by day.
-- select date_trunc('day', created_at) as day,
--        count(*) filter (where event = 'hit')  as hits,
--        count(*) filter (where event = 'miss') as misses,
--        count(*) filter (where event = 'skip') as skips,
--        round(100.0 * count(*) filter (where event = 'hit')
--              / nullif(count(*) filter (where event in ('hit', 'miss')), 0), 1) as hit_rate_pct
-- from public.answer_cache_log group by 1 order by 1 desc;
-- Why answers weren't stored:
-- select reason, count(*) from public.answer_cache_log where event = 'not_stored' group by 1 order by 2 desc;

-- ===== cleanup_bad_answer_cache_rows.sql =====
-- SKIPPED: cleanup_bad_answer_cache_rows.sql -- one-off DELETE of specific historical answer_cache rows by hardcoded UUID, superseded by answer_cache_versioning.sql's STEP 2 (delete every prompt_version IS NULL row) which already runs later in this file and covers the same ground generically; a no-op on a fresh empty table either way

-- ===== add_ncert_hi_gemini_hnsw_index.sql =====
-- STEP 2. Build the index (~50 MB; check Dashboard -> Database size stays under the Free 500 MB).
--         Partial index on Hindi rows only, matching the RPC's WHERE clause exactly. Not
--         CONCURRENTLY: the SQL editor runs in a transaction, and nothing writes this table at
--         runtime. If the editor times out, the build keeps running server-side -- check with
--         `select * from pg_stat_progress_create_index;` and wait for STEP 3 to show the index.
--         No parallel workers: a parallel HNSW build puts maintenance_work_mem in a shared memory
--         segment, and at 128MB Supabase Free failed with "53200: could not resize shared memory
--         segment ... Cannot allocate memory". If the graph outgrows 64MB, pgvector logs a NOTICE
--         and keeps building, only slower.
set statement_timeout = '15min';
set max_parallel_maintenance_workers = 0;
set maintenance_work_mem = '64MB';
create index if not exists ncert_content_embedding_gemini_hi_hnsw
  on public.ncert_content
  using hnsw ((embedding_gemini::halfvec(3072)) halfvec_cosine_ops)
  where language = 'hi' and embedding_gemini is not null;



-- STEP 4. Swap the RPC to use it. Same signature, same returned columns, same similarity formula,
--         so server.py needs no change. ef_search 100 (default 40) so the index reliably returns
--         all 40 candidates. Function-level `set` only affects this function's queries.
create or replace function match_ncert_hi_gemini(
  query_embedding vector(3072),
  match_threshold float,
  match_count int
)
returns table (
  id uuid,
  subject text,
  class int,
  chapter_name text,
  chapter_name_en text,
  language text,
  content text,
  similarity float
)
language sql stable
set hnsw.ef_search = 100
as $$
  with candidates as (
    select ncert_content.id
    from ncert_content
    where ncert_content.language = 'hi'
      and ncert_content.embedding_gemini is not null
    order by ncert_content.embedding_gemini::halfvec(3072) <=> query_embedding::halfvec(3072)
    limit greatest(match_count * 4, 40)
  )
  select
    ncert_content.id,
    ncert_content.subject,
    ncert_content.class,
    ncert_content.chapter_name,
    ncert_content.chapter_name_en,
    ncert_content.language,
    ncert_content.content,
    1 - (ncert_content.embedding_gemini <=> query_embedding) as similarity
  from candidates
  join ncert_content on ncert_content.id = candidates.id
  where 1 - (ncert_content.embedding_gemini <=> query_embedding) > match_threshold
  order by ncert_content.embedding_gemini <=> query_embedding
  limit match_count;
$$;


-- ===== create_ncert_retrieval_log_table.sql =====
-- ncert_retrieval_log: one row per /chat answer that ran NCERT search (see _log_ncert_retrieval in
-- server.py). Chunk ids, scores and chapters only -- no question or answer text, no user id.
-- Safe to run before or after deploying; until it exists the server's inserts just fail silently.
-- Safe to re-run.
--
-- chunks: [{id, score, subject, class, chapter, used}] -- the chunks search_ncert returned (above
--   the similarity threshold), best first; used=false means the relevance check set it aside.
-- top_raw_score: the raw query's best similarity before any threshold/filter.
-- outcome: grounded (some chunks used) | set_aside (all chunks were another subject) | none.

create table if not exists public.ncert_retrieval_log (
  id bigint generated by default as identity primary key,
  created_at timestamptz not null default now(),
  language text not null check (language in ('en', 'hi')),
  question_subject text,
  top_raw_score double precision,
  outcome text not null check (outcome in ('grounded', 'set_aside', 'none')),
  chunks jsonb not null default '[]'::jsonb
);
create index if not exists ncert_retrieval_log_created_at_idx on public.ncert_retrieval_log (created_at);

-- Internal telemetry: service-role only, same as answer_cache_log -- no anon/authenticated policy.
alter table public.ncert_retrieval_log enable row level security;

-- Handy afterwards: outcomes by language.
-- select language, outcome, count(*), round(avg(top_raw_score)::numeric, 3) as avg_top
-- from public.ncert_retrieval_log group by 1, 2 order by 1, 2;
-- Score of every chunk that was retrieved, used or set aside (for calibrating thresholds):
-- select c->>'subject' as subject, (c->>'used')::boolean as used, (c->>'score')::float as score
-- from public.ncert_retrieval_log, jsonb_array_elements(chunks) c;

-- ===== add_pyq_review_status.sql =====
-- Contractor upload review (2026-10-18). Contractor PYQ uploads stay hidden from students until
-- an admin approves them in admin-pyq-preview.html.
--
--   uploaded_by    'admin' | 'contractor' -- set by the server from the key used, never the browser.
--                  NULL for rows from before this migration (who uploaded them isn't recorded).
--   uploaded_at    when the row was uploaded (backfilled from created_at for existing rows).
--   batch_id       one id per upload session (a PDF's review). NULL for existing rows.
--   review_status  'pending' | 'approved' | 'needs_fix'. Existing rows -> approved. New rows
--                  default to pending, so an insert that forgets to set it stays hidden.
--   review_note    the admin's "what to fix" note.
--   reviewed_at / reviewed_by   when (and by whom) the last Approve / Needs fix happened.
--
-- server.py filters every student read on review_status = 'approved' (PYQ_STUDENT_VISIBLE), and
-- would 400 on every student PYQ query if that column didn't exist -- so this runs BEFORE the
-- server change is deployed.
--
-- HOW TO RUN (Supabase dashboard -> SQL Editor):
--   1. Paste and run PART 1 on its own. It's one transaction: all of it applies or none of it does.
--   2. Paste and run PART 2 on its own (match_pyq). If it errors with "cannot change return type
--      of existing function", skip it and send the error over -- the server already drops
--      non-approved rows from search results itself, so students stay safe either way.
--   3. Run PART 3 (checks) and compare with the expected results written there.
--   4. Say it's done; only then is the server change pushed.

-- ============================== PART 1: columns ==============================
begin;

alter table public.pyq add column if not exists uploaded_by text;
alter table public.pyq add column if not exists uploaded_at timestamptz;
alter table public.pyq add column if not exists batch_id text;
-- Constant default: every existing row reads as 'approved' instantly (no table rewrite).
alter table public.pyq add column if not exists review_status text not null default 'approved';
alter table public.pyq add column if not exists review_note text;
alter table public.pyq add column if not exists reviewed_at timestamptz;
alter table public.pyq add column if not exists reviewed_by text;

update public.pyq set uploaded_at = coalesce(created_at, now()) where uploaded_at is null;

-- From here on, new rows start hidden unless the insert says otherwise.
alter table public.pyq alter column review_status set default 'pending';
alter table public.pyq alter column uploaded_at set default now();
alter table public.pyq alter column uploaded_at set not null;

alter table public.pyq drop constraint if exists pyq_review_status_check;
alter table public.pyq add constraint pyq_review_status_check
  check (review_status in ('pending', 'approved', 'needs_fix'));
alter table public.pyq drop constraint if exists pyq_uploaded_by_check;
alter table public.pyq add constraint pyq_uploaded_by_check
  check (uploaded_by is null or uploaded_by in ('admin', 'contractor'));

-- The review queue (small: only non-approved rows), today's counts, and the batch filter.
create index if not exists pyq_review_queue_idx on public.pyq (review_status, uploaded_at desc)
  where review_status <> 'approved';
create index if not exists pyq_uploaded_at_idx on public.pyq (uploaded_at desc);
create index if not exists pyq_reviewed_at_idx on public.pyq (reviewed_at) where reviewed_at is not null;
create index if not exists pyq_batch_id_idx on public.pyq (batch_id) where batch_id is not null;

commit;

-- ============================== PART 2: match_pyq ==============================
-- Same signature and columns as add_diagram_url_to_match_pyq.sql, plus two filters: approved
-- rows only, and active rows only (the chat search never checked is_active before; the server
-- now does too). CREATE OR REPLACE (no DROP): if the live function's return columns differ from
-- these, Postgres refuses and nothing changes.
create or replace function match_pyq(
  query_embedding vector(1536),
  match_threshold float,
  match_count int
)
returns table (
  id uuid,
  year int,
  subject text,
  question text,
  option_a text,
  option_b text,
  option_c text,
  option_d text,
  correct_answer text,
  diagram_url text,
  has_diagram boolean,
  similarity float
)
language sql stable
as $$
  select
    pyq.id,
    pyq.year,
    pyq.subject,
    pyq.question,
    pyq.option_a,
    pyq.option_b,
    pyq.option_c,
    pyq.option_d,
    pyq.correct_answer,
    pyq.diagram_url,
    pyq.has_diagram,
    1 - (pyq.embedding <=> query_embedding) as similarity
  from pyq
  where pyq.review_status = 'approved'
    and pyq.is_active
    and 1 - (pyq.embedding <=> query_embedding) > match_threshold
  order by pyq.embedding <=> query_embedding
  limit match_count;
$$;


-- ===== todo_tasks.sql =====
-- Study To-do list (Pro/Max feature). To apply: run this whole file once in the Supabase SQL
-- editor. Not run automatically -- nothing in server.py depends on it being applied yet; the
-- /todos endpoints will simply fail with a 502 ("Could not load/create/update/delete your task")
-- until it is.
--
-- RLS is enabled with NO policies, same lockdown as the other student tables (chats,
-- saved_questions, etc.): every real read/write goes through server.py using the service-role
-- key, which bypasses RLS entirely, so the student's own anon-key session can never read or
-- write this table directly.

create table if not exists todo_tasks (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null,
  title text not null check (char_length(title) <= 200),
  due_date date null,
  done boolean not null default false,
  created_at timestamptz not null default now(),
  done_at timestamptz null
);

create index if not exists todo_tasks_user_done_due_idx
  on todo_tasks (user_id, done, due_date);

alter table todo_tasks enable row level security;

-- ===== create_mock_test_question_reports_table.sql =====
-- Lets students flag a problem with a question inside an official mock test. Deliberately a
-- SEPARATE table from question_reports rather than reusing it: question_reports.pyq_id is a uuid
-- tied to the `pyq` table, while mock_test_questions.id is a bigint identity column from a
-- completely different table -- same reasoning as create_diagram_reports_table.sql, there's no
-- clean way to overload one column for both without a nullable-either-way redesign of an
-- already-working table. Unlike question_reports, there's no deactivate-on-report step for these:
-- official mock tests are fixed papers, not a pool /mock-test-questions filters live, so there's
-- nothing to pull out of circulation the way pyq.is_active does.
create table if not exists public.mock_test_question_reports (
  id uuid primary key default gen_random_uuid(),
  question_id bigint not null references public.mock_test_questions(id) on delete cascade,
  user_id uuid not null,
  reason text not null check (reason in ('wrong_answer', 'unclear', 'diagram_issue', 'duplicate', 'other', 'solution_wrong')),
  optional_note text,
  solution_open_at_report boolean not null default false,
  created_at timestamptz not null default now(),
  resolved boolean not null default false
);

create index if not exists idx_mock_test_question_reports_question_id on public.mock_test_question_reports (question_id);
create index if not exists idx_mock_test_question_reports_resolved on public.mock_test_question_reports (resolved);
create index if not exists mock_test_question_reports_created_at_idx on public.mock_test_question_reports (created_at);

-- Same lock-down as question_reports/diagram_reports -- all reads/writes go through server.py's
-- service-role key (ADMIN_HEADERS), never the anon key directly. No public-select policy: report
-- rows carry a student's user_id and freeform note text.
alter table public.mock_test_question_reports enable row level security;
-- ===== enable_rls_remaining_tables.sql =====
-- Enables RLS on the 4 tables found with no RLS at all during the RLS audit:
-- processed_pdfs, referrals, bonus_tokens, user_referral_codes. All reads/writes to these
-- tables go through server.py's service-role key, never the anon key directly, so no
-- policies are added -- the service role bypasses RLS entirely, and there is no
-- frontend/anon-key access path to preserve.
alter table processed_pdfs enable row level security;
alter table referrals enable row level security;
alter table bonus_tokens enable row level security;
alter table user_referral_codes enable row level security;

-- ===== alter_provider_usage_log_status.sql =====
-- Adds a status column to provider_usage_log so failed primary-provider attempts (before the
-- peak-hour fallback kicks in, see _stream_with_peak_fallback in server.py) can be logged
-- alongside successful calls, instead of only ever appearing in the "PROVIDER USAGE:" print line.
--
-- No check constraint/enum -- status is a free-form tag ('ok', 'failed', more may follow) and
-- existing rows all get 'ok' automatically via the default. Safe to run once in the Supabase SQL
-- editor; purely additive, touches no existing row's meaning.

alter table public.provider_usage_log add column if not exists status text not null default 'ok';

-- ===== uploader_name.sql =====
-- Adds a nullable "who uploaded this" name tag to pyq, separate from the existing uploaded_by
-- role column (which only ever holds "contractor" or "admin"). uploader_name holds one of two
-- actual people's names: "Mr. Md Moniruzzaman" or "Admin" (enforced server-side in server.py,
-- not by a DB constraint, so the allowed-names list can change without a migration).
--
-- Existing rows stay NULL -- that means "earlier upload", i.e. uploaded before this column
-- existed. Does not touch uploaded_by or any existing value on any row.
--
-- Apply manually (Supabase SQL editor or psql) against the real database. Not run automatically
-- and not required for the app to keep working -- every write that sets this column omits it
-- entirely when the column is missing, so nothing breaks before this is applied.

ALTER TABLE pyq ADD COLUMN IF NOT EXISTS uploader_name text;
CREATE INDEX IF NOT EXISTS idx_pyq_uploader_name ON pyq (uploader_name);

-- ===== pyq_delete_log.sql =====
-- pyq_delete_log: one row per PYQ question permanently deleted (see every pyq delete path in
-- server.py). pyq_id + uploader_name + when -- no question text, no student data. Safe to run
-- before or after deploying; until it exists the server's inserts just fail silently and the
-- delete still goes ahead. Safe to re-run.

create table if not exists public.pyq_delete_log (
  id uuid primary key default gen_random_uuid(),
  pyq_id uuid null,
  uploader_name text null,
  deleted_at timestamptz not null default now()
);
create index if not exists pyq_delete_log_uploader_deleted_idx
  on public.pyq_delete_log (uploader_name, deleted_at);

-- Internal telemetry: service-role only, same as ncert_retrieval_log -- no anon/authenticated policy.
alter table public.pyq_delete_log enable row level security;

-- Handy afterwards: all-time deletes per uploader.
-- select uploader_name, count(*) from public.pyq_delete_log group by 1 order by 2 desc;

-- ===== pyq_upload_log.sql =====
-- pyq_upload_log: one row per PYQ question ever uploaded by the contractor (uploader_name =
-- 'Mr. Md Moniruzzaman'), used for the Contractor Queue's permanent "Uploaded so far" totals.
-- Those totals only ever go up -- approving, deleting or editing a question later never removes
-- its log row. pyq_id + uploader_name + has_diagram + when -- no question text, no student data.
--
-- Safe to run before or after deploying the server change that writes to this table: until it
-- exists, those inserts just fail silently (logged server-side only) and the save still goes
-- ahead, same as pyq_delete_log. Safe to re-run -- `create table if not exists` and the indexes
-- below are no-ops the second time, and the backfill's ON CONFLICT DO NOTHING means re-running
-- it after the server has already started logging new uploads will not double count anything.

create table if not exists public.pyq_upload_log (
  id uuid primary key default gen_random_uuid(),
  pyq_id uuid null,
  uploader_name text null,
  has_diagram boolean not null default false,
  created_at timestamptz not null default now()
);

-- One question can never be counted twice.
create unique index if not exists pyq_upload_log_pyq_id_idx
  on public.pyq_upload_log (pyq_id);

create index if not exists pyq_upload_log_uploader_diagram_idx
  on public.pyq_upload_log (uploader_name, has_diagram);

-- Internal telemetry: service-role only, same as pyq_delete_log / ncert_retrieval_log -- no
-- anon/authenticated policy.
alter table public.pyq_upload_log enable row level security;

-- Backfill: one log row for every existing contractor-uploaded PYQ row, so the "Uploaded so far"
-- totals reflect history, not just uploads from today onward. Same "has an uploaded diagram"
-- definition as the existing With diagram / Without diagram counts in
-- /admin/pyq-contractor-queue-counts (any of the 5 diagram-url columns non-empty), and the row's
-- own created_at as the log's created_at. ON CONFLICT DO NOTHING on pyq_id means running this
-- backfill again later (e.g. after re-running this whole file) never creates a second row for a
-- question it already logged.
insert into public.pyq_upload_log (pyq_id, uploader_name, has_diagram, created_at)
select
  p.id,
  p.uploader_name,
  (coalesce(p.diagram_url, '') <> ''
    or coalesce(p.option_a_diagram_url, '') <> ''
    or coalesce(p.option_b_diagram_url, '') <> ''
    or coalesce(p.option_c_diagram_url, '') <> ''
    or coalesce(p.option_d_diagram_url, '') <> ''),
  p.created_at
from public.pyq p
where p.uploader_name = 'Mr. Md Moniruzzaman'
on conflict (pyq_id) do nothing;

-- Handy afterwards: all-time uploads per uploader/diagram split.
-- select uploader_name, has_diagram, count(*) from public.pyq_upload_log group by 1, 2 order by 1, 2;

-- How many contractor rows the backfill above did NOT cover (uploaded_by='contractor' but no
-- uploader_name -- an old cached contractor-portal page from before the uploader-name picker
-- existed, or any other pre-feature row):
-- select count(*) from public.pyq where uploaded_by = 'contractor' and uploader_name is null;

-- ===== admin_dashboard_stats.sql =====
-- Read-only aggregate functions for admin-dashboard.html's "Usage & Cost" tab. Every function here
-- only SELECTs (provider_usage_log, usage_log, user_plan, auth.users) -- none of them write, and
-- none of them change any existing table, rate constant, cap or cost-logging behavior. Cost/token
-- caps themselves stay Python-side constants (DAILY_TOKEN_BUDGET_FREE etc. in server.py);
-- admin_near_cap_counts takes them as parameters instead of duplicating them here, so this file
-- never goes stale if those constants change.
--
-- All functions: SECURITY DEFINER with a fixed search_path (so they can read auth.users like the
-- existing retention_cleanup.sql functions already do), EXECUTE revoked from public/anon/
-- authenticated and granted only to service_role -- the backend calls these via
-- /rest/v1/rpc/<name> using the service-role key (ADMIN_HEADERS in server.py), same pattern as
-- increment_guest_device_usage etc. No row of personal data leaves any of them except
-- admin_top_users_by_cost's masked phone + user_id.
--
-- Safe to run multiple times in the Supabase SQL editor (every CREATE is OR REPLACE / preceded by
-- a matching DROP IF EXISTS for the table-returning ones, whose column list could otherwise not be
-- changed in place by a future edit).


-- ---------- Spend summary: today / 7d / 30d / this month + a zero-filled 30-day daily series ----------
create or replace function public.admin_spend_summary()
returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  v_ist_today date := (now() at time zone 'Asia/Kolkata')::date;
  v_month_start date := date_trunc('month', v_ist_today)::date;
  v_daily jsonb;
  v_today jsonb;
  v_7d jsonb;
  v_30d jsonb;
  v_month jsonb;
begin
  with days as (
    select generate_series(v_ist_today - 29, v_ist_today, interval '1 day')::date as d
  ),
  agg as (
    select (created_at at time zone 'Asia/Kolkata')::date as d,
           sum(cost) as cost, sum(input_tokens) as input_tokens, sum(output_tokens) as output_tokens,
           sum(cache_hit_tokens) as cache_hit_tokens, count(*) as calls
    from public.provider_usage_log
    where (created_at at time zone 'Asia/Kolkata')::date >= v_ist_today - 29
    group by 1
  )
  select jsonb_agg(jsonb_build_object(
           'date', days.d, 'cost', coalesce(agg.cost, 0), 'input_tokens', coalesce(agg.input_tokens, 0),
           'output_tokens', coalesce(agg.output_tokens, 0), 'cache_hit_tokens', coalesce(agg.cache_hit_tokens, 0),
           'calls', coalesce(agg.calls, 0)
         ) order by days.d)
  into v_daily
  from days left join agg on agg.d = days.d;

  select jsonb_build_object('cost', coalesce(sum(cost), 0), 'input_tokens', coalesce(sum(input_tokens), 0),
           'output_tokens', coalesce(sum(output_tokens), 0), 'cache_hit_tokens', coalesce(sum(cache_hit_tokens), 0),
           'calls', coalesce(count(*), 0))
  into v_today from public.provider_usage_log where (created_at at time zone 'Asia/Kolkata')::date = v_ist_today;

  select jsonb_build_object('cost', coalesce(sum(cost), 0), 'input_tokens', coalesce(sum(input_tokens), 0),
           'output_tokens', coalesce(sum(output_tokens), 0), 'cache_hit_tokens', coalesce(sum(cache_hit_tokens), 0),
           'calls', coalesce(count(*), 0))
  into v_7d from public.provider_usage_log where (created_at at time zone 'Asia/Kolkata')::date >= v_ist_today - 6;

  select jsonb_build_object('cost', coalesce(sum(cost), 0), 'input_tokens', coalesce(sum(input_tokens), 0),
           'output_tokens', coalesce(sum(output_tokens), 0), 'cache_hit_tokens', coalesce(sum(cache_hit_tokens), 0),
           'calls', coalesce(count(*), 0))
  into v_30d from public.provider_usage_log where (created_at at time zone 'Asia/Kolkata')::date >= v_ist_today - 29;

  select jsonb_build_object('cost', coalesce(sum(cost), 0), 'input_tokens', coalesce(sum(input_tokens), 0),
           'output_tokens', coalesce(sum(output_tokens), 0), 'cache_hit_tokens', coalesce(sum(cache_hit_tokens), 0),
           'calls', coalesce(count(*), 0))
  into v_month from public.provider_usage_log where (created_at at time zone 'Asia/Kolkata')::date >= v_month_start;

  return jsonb_build_object('today', v_today, 'last_7d', v_7d, 'last_30d', v_30d, 'month', v_month, 'daily', coalesce(v_daily, '[]'::jsonb));
end $$;

revoke all on function public.admin_spend_summary() from public, anon, authenticated;
grant execute on function public.admin_spend_summary() to service_role;


-- ---------- Spend by provider (the provider column already encodes the model, e.g.
-- 'deepseek-flash', 'qwen-flash', 'gemini-3.5-flash-lite') since p_since, grouped ----------
drop function if exists public.admin_spend_by_provider(timestamptz);
create function public.admin_spend_by_provider(p_since timestamptz)
returns table(provider text, calls bigint, input_tokens bigint, output_tokens bigint, cache_hit_tokens bigint,
              cost numeric, peak_count bigint, output_capped_count bigint)
language sql security definer set search_path = public, pg_temp as $$
  select provider, count(*)::bigint, coalesce(sum(input_tokens), 0)::bigint, coalesce(sum(output_tokens), 0)::bigint,
         coalesce(sum(cache_hit_tokens), 0)::bigint, coalesce(sum(cost), 0)::numeric,
         coalesce(sum(peak_window::int), 0)::bigint, coalesce(sum(output_capped::int), 0)::bigint
  from public.provider_usage_log
  where created_at >= p_since
  group by provider
  order by sum(cost) desc;
$$;

revoke all on function public.admin_spend_by_provider(timestamptz) from public, anon, authenticated;
grant execute on function public.admin_spend_by_provider(timestamptz) to service_role;


-- ---------- Spend by endpoint (/chat, /solve, /title, ...) since p_since, grouped ----------
drop function if exists public.admin_spend_by_endpoint(timestamptz);
create function public.admin_spend_by_endpoint(p_since timestamptz)
returns table(endpoint text, calls bigint, input_tokens bigint, output_tokens bigint, cost numeric)
language sql security definer set search_path = public, pg_temp as $$
  select endpoint, count(*)::bigint, coalesce(sum(input_tokens), 0)::bigint, coalesce(sum(output_tokens), 0)::bigint,
         coalesce(sum(cost), 0)::numeric
  from public.provider_usage_log
  where created_at >= p_since
  group by endpoint
  order by sum(cost) desc;
$$;

revoke all on function public.admin_spend_by_endpoint(timestamptz) from public, anon, authenticated;
grant execute on function public.admin_spend_by_endpoint(timestamptz) to service_role;


-- ---------- User counts: total (auth.users), new per day (last 30 days), plan split ----------
-- No row in user_plan means Free (same fallback get_user_plan() uses), so free = total - pro - max.
create or replace function public.admin_user_stats()
returns jsonb
language plpgsql security definer set search_path = public, auth, pg_temp as $$
declare
  v_ist_today date := (now() at time zone 'Asia/Kolkata')::date;
  v_total bigint;
  v_pro bigint;
  v_max bigint;
  v_new_today bigint;
  v_new_7d bigint;
  v_new_per_day jsonb;
begin
  select count(*) into v_total from auth.users;
  select count(*) into v_pro from public.user_plan where plan = 'pro';
  select count(*) into v_max from public.user_plan where plan = 'max';
  select count(*) into v_new_today from auth.users where (created_at at time zone 'Asia/Kolkata')::date = v_ist_today;
  select count(*) into v_new_7d from auth.users where (created_at at time zone 'Asia/Kolkata')::date >= v_ist_today - 6;

  with days as (
    select generate_series(v_ist_today - 29, v_ist_today, interval '1 day')::date as d
  ),
  agg as (
    select (created_at at time zone 'Asia/Kolkata')::date as d, count(*) as c
    from auth.users
    where (created_at at time zone 'Asia/Kolkata')::date >= v_ist_today - 29
    group by 1
  )
  select jsonb_agg(jsonb_build_object('date', days.d, 'count', coalesce(agg.c, 0)) order by days.d)
  into v_new_per_day
  from days left join agg on agg.d = days.d;

  return jsonb_build_object(
    'total_users', v_total,
    'plan_free', greatest(v_total - v_pro - v_max, 0),
    'plan_pro', v_pro,
    'plan_max', v_max,
    'new_today', v_new_today,
    'new_7d', v_new_7d,
    'new_per_day', coalesce(v_new_per_day, '[]'::jsonb)
  );
end $$;

revoke all on function public.admin_user_stats() from public, anon, authenticated;
grant execute on function public.admin_user_stats() to service_role;


-- ---------- Active users: distinct user_id in provider_usage_log, last 24h / 7d ----------
create or replace function public.admin_active_user_counts()
returns jsonb
language sql security definer set search_path = public, pg_temp as $$
  select jsonb_build_object(
    'last_24h', (select count(distinct user_id) from public.provider_usage_log
                 where user_id is not null and created_at >= now() - interval '24 hours'),
    'last_7d', (select count(distinct user_id) from public.provider_usage_log
                where user_id is not null and created_at >= now() - interval '7 days')
  );
$$;

revoke all on function public.admin_active_user_counts() from public, anon, authenticated;
grant execute on function public.admin_active_user_counts() to service_role;


-- ---------- Near-cap users today (daily) and this IST week (weekly), against thresholds the
-- caller computes from its own cap constants (e.g. 0.8 * DAILY_TOKEN_BUDGET_FREE) -- this file
-- never hardcodes a cap number, so it can't drift from server.py's real ones. ----------
create or replace function public.admin_near_cap_counts(
  p_daily_free numeric, p_daily_pro numeric, p_daily_max numeric,
  p_weekly_free numeric, p_weekly_pro numeric, p_weekly_max numeric
)
returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  v_ist_today date := (now() at time zone 'Asia/Kolkata')::date;
  v_daily_free bigint; v_daily_pro bigint; v_daily_max bigint;
  v_weekly_free bigint; v_weekly_pro bigint; v_weekly_max bigint;
begin
  with today_usage as (
    select user_id, tokens_used from public.usage_log where usage_date = v_ist_today
  ),
  joined as (
    select tu.tokens_used, coalesce(up.plan, 'free') as plan
    from today_usage tu left join public.user_plan up on up.user_id = tu.user_id
  )
  select count(*) filter (where plan = 'free' and tokens_used >= p_daily_free),
         count(*) filter (where plan = 'pro' and tokens_used >= p_daily_pro),
         count(*) filter (where plan = 'max' and tokens_used >= p_daily_max)
  into v_daily_free, v_daily_pro, v_daily_max
  from joined;

  with week_usage as (
    select user_id, sum(tokens_used) as tok from public.usage_log
    where usage_date >= v_ist_today - 6 group by user_id
  ),
  joined as (
    select wu.tok, coalesce(up.plan, 'free') as plan
    from week_usage wu left join public.user_plan up on up.user_id = wu.user_id
  )
  select count(*) filter (where plan = 'free' and tok >= p_weekly_free),
         count(*) filter (where plan = 'pro' and tok >= p_weekly_pro),
         count(*) filter (where plan = 'max' and tok >= p_weekly_max)
  into v_weekly_free, v_weekly_pro, v_weekly_max
  from joined;

  return jsonb_build_object(
    'daily', jsonb_build_object('free', v_daily_free, 'pro', v_daily_pro, 'max', v_daily_max),
    'weekly', jsonb_build_object('free', v_weekly_free, 'pro', v_weekly_pro, 'max', v_weekly_max)
  );
end $$;

revoke all on function public.admin_near_cap_counts(numeric, numeric, numeric, numeric, numeric, numeric) from public, anon, authenticated;
grant execute on function public.admin_near_cap_counts(numeric, numeric, numeric, numeric, numeric, numeric) to service_role;


-- ---------- Top N users by cost since p_since -- user_id + plan + a MASKED phone only. Never the
-- full phone, never the email, never the name. India-shaped numbers (+91 and a 10-digit number)
-- mask to e.g. "+91 98xxxxxx79"; anything shorter is masked entirely. ----------
create or replace function public._admin_mask_phone(p_phone text)
returns text
language plpgsql immutable as $$
declare
  v_digits text;
  v_cc text;
  v_rest text;
begin
  if p_phone is null or length(trim(p_phone)) = 0 then
    return null;
  end if;
  v_digits := regexp_replace(p_phone, '\D', '', 'g');
  if length(v_digits) <= 6 then
    return repeat('x', length(v_digits));
  end if;
  -- Assume a 2-digit country code (India = 91) followed by the subscriber number, matching how
  -- Supabase phone auth stores it (digits only, no leading +). Falls back gracefully if that
  -- assumption is wrong -- still masks the middle, just without a clean country-code split.
  v_cc := left(v_digits, 2);
  v_rest := substring(v_digits from 3);
  if length(v_rest) <= 4 then
    return '+' || v_cc || ' ' || repeat('x', length(v_rest));
  end if;
  return '+' || v_cc || ' ' || left(v_rest, 2) || repeat('x', length(v_rest) - 4) || right(v_rest, 2);
end $$;

revoke all on function public._admin_mask_phone(text) from public, anon, authenticated;
grant execute on function public._admin_mask_phone(text) to service_role;

drop function if exists public.admin_top_users_by_cost(timestamptz, int);
create function public.admin_top_users_by_cost(p_since timestamptz, p_limit int default 10)
returns table(user_id uuid, plan text, masked_phone text, cost numeric, calls bigint)
language plpgsql security definer set search_path = public, auth, pg_temp as $$
begin
  return query
  with agg as (
    select pul.user_id as uid, sum(pul.cost) as total_cost, count(*) as total_calls
    from public.provider_usage_log pul
    where pul.created_at >= p_since and pul.user_id is not null
    group by pul.user_id
    order by sum(pul.cost) desc
    limit p_limit
  )
  select a.uid, coalesce(up.plan, 'free'), public._admin_mask_phone(u.phone), a.total_cost, a.total_calls
  from agg a
  left join public.user_plan up on up.user_id = a.uid
  left join auth.users u on u.id = a.uid
  order by a.total_cost desc;
end $$;

revoke all on function public.admin_top_users_by_cost(timestamptz, int) from public, anon, authenticated;
grant execute on function public.admin_top_users_by_cost(timestamptz, int) to service_role;

-- Make the new functions visible to the API straight away.
notify pgrst, 'reload schema';

-- ===== user_settings.sql =====
-- Cross-device copy of two Settings controls (Personalize my AI tutor, Answer Style). To apply:
-- run this whole file once in the Supabase SQL editor; safe to run twice (create table if not
-- exists). Not run automatically -- until then, server.py's /me/settings endpoints simply report
-- {"available": false} and the website falls back to browser-only behaviour (see settings.js/
-- chat.html's sync code), so nothing breaks before this is applied.
--
-- RLS is enabled with NO policies, same lockdown as todo_tasks/chats/saved_questions: every real
-- read/write goes through server.py using the service-role key, which bypasses RLS entirely, so a
-- student's own anon-key session can never read or write this table directly.

create table if not exists public.user_settings (
  user_id uuid primary key references auth.users(id) on delete cascade,
  personalize boolean null,
  answer_style text null check (answer_style is null or answer_style in ('concise', 'medium', 'detailed')),
  updated_at timestamptz not null default now()
);

alter table public.user_settings enable row level security;

-- ===== pdf_list_stats.sql =====
-- Processed PDFs popup speed-up (admin-pdf-review.html, contractor-pdf-review.html,
-- admin-pyq-preview.html's Contractor Queue "PDFs" button all share this list).
--
-- The old /admin/processed-pdfs implementation fired ~6 Supabase count queries PER PDF row
-- (total/approved/pending/needs_fix/with_diagram + a sampled uploader_name), fanned out with a
-- concurrency-15 semaphore. This function computes the same aggregate, for every
-- source_pdf_filename at once, in a single round trip. The backend calls it in parallel with its
-- one `processed_pdfs` list read (asyncio.gather) and falls back to the old per-PDF queries if
-- this function is missing or errors -- so it is always safe to defer running this migration.
--
-- Read-only (SELECT only, no writes), SECURITY DEFINER so a contractor key (which only ever has
-- the service-role key server-side, never direct DB access) can still get the aggregate without
-- needing broader table grants. search_path is fixed to avoid the usual SECURITY DEFINER
-- search_path hijack. Safe to run twice -- CREATE OR REPLACE + GRANT/REVOKE are all idempotent.

create or replace function public.pdf_list_stats()
returns table (
  source_pdf_filename text,
  uploader_name text,
  total bigint,
  approved bigint,
  pending bigint,
  needs_fix bigint,
  with_diagram bigint,
  without_diagram bigint
)
language sql
stable
security definer
set search_path = public
as $$
  with active as (
    select *
    from pyq
    where is_active = true
      and source_pdf_filename is not null
      and source_pdf_filename <> ''
  ),
  agg as (
    select
      a.source_pdf_filename,
      count(*) as total,
      count(*) filter (where a.review_status = 'approved') as approved,
      count(*) filter (where a.review_status = 'pending') as pending,
      count(*) filter (where a.review_status = 'needs_fix') as needs_fix,
      -- Same OR-group _PYQ_HAS_DIAGRAM_OR encodes as a PostgREST filter: "has at least one
      -- non-empty diagram url across the 5 diagram columns".
      count(*) filter (
        where coalesce(a.diagram_url, '') <> ''
           or coalesce(a.option_a_diagram_url, '') <> ''
           or coalesce(a.option_b_diagram_url, '') <> ''
           or coalesce(a.option_c_diagram_url, '') <> ''
           or coalesce(a.option_d_diagram_url, '') <> ''
      ) as with_diagram
    from active a
    group by a.source_pdf_filename
  ),
  -- Same "uploader_name" definition as the old _processed_pdf_counts.sampled_uploader(): the
  -- most-recently-created active row for that filename, whatever its uploader_name happens to be
  -- (including null) -- not a vote or a distinct list.
  latest_uploader as (
    select distinct on (a.source_pdf_filename)
      a.source_pdf_filename,
      a.uploader_name
    from active a
    order by a.source_pdf_filename, a.created_at desc
  )
  select
    agg.source_pdf_filename,
    latest_uploader.uploader_name,
    agg.total,
    agg.approved,
    agg.pending,
    agg.needs_fix,
    agg.with_diagram,
    (agg.total - agg.with_diagram) as without_diagram
  from agg
  left join latest_uploader using (source_pdf_filename);
$$;

revoke all on function public.pdf_list_stats() from public;
revoke all on function public.pdf_list_stats() from anon;
revoke all on function public.pdf_list_stats() from authenticated;
grant execute on function public.pdf_list_stats() to service_role;

-- ===== doubt_topics.sql =====
-- Chapter-level signal of where students raise doubts from the Question Bank, saved for later use
-- by the personalised test (nothing reads this table yet). To apply: run this whole file once in
-- the Supabase SQL editor. Not run automatically -- until then, POST /me/doubt-topic still returns
-- 204 but the insert inside it just fails silently, same convention as the other /me endpoints.
--
-- No doubt text or answer text is ever stored here, only subject/chapter/class. RLS is enabled with
-- NO policies, same lockdown as the other student tables (chats, saved_questions, todo_tasks,
-- etc.): every real read/write goes through server.py using the service-role key, which bypasses
-- RLS entirely, so the student's own anon-key session can never read or write this table directly.

create table if not exists doubt_topics (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null,
  subject text not null,
  chapter text not null,
  class text null,
  created_at timestamptz not null default now()
);

create index if not exists doubt_topics_user_created_idx
  on doubt_topics (user_id, created_at desc);

alter table doubt_topics enable row level security;

-- ===== user_settings_key_points.sql =====
-- Adds the "Show key points" setting (default ON) to the existing user_settings table (see
-- user_settings.sql). ADD COLUMN IF NOT EXISTS -- safe to run anytime, including more than once.
--
-- Not required before deploying: until this is run, server.py's GET /me/settings falls back to
-- a select without key_points (reporting it as null, same as an unset row) and PUT drops it from
-- the upsert and retries with whatever other fields were sent -- so personalize/answer_style sync
-- keeps working unaffected, and the student's key_points choice just stays local-only
-- (localStorage) on each device until this is applied.

alter table public.user_settings add column if not exists key_points boolean null;

-- ===== pyq_reject.sql =====
-- Reject (error) flow for PYQ admin review (2026-11-01). A rejected question stays in the table
-- as proof of what the contractor submitted -- never deleted -- but is hidden from every student
-- read the same way 'pending'/'needs_fix' already are (review_status <> 'approved'), and is
-- deducted from the contractor's payable total.
--
--   reject_reason   preset label (optionally ": <admin's note>"), e.g. "Garbled text: OCR ate half
--                   the options". NULL unless review_status = 'rejected'.
--   rejected_at     when the Reject action was taken. NULL unless review_status = 'rejected'.
--
-- server.py's PYQ_STUDENT_VISIBLE filter (review_status = 'approved') already excludes a rejected
-- row from every student-facing read without any further change -- 'rejected' is just a third
-- value alongside 'pending'/'needs_fix' that isn't 'approved'.
--
-- HOW TO RUN (Supabase dashboard -> SQL Editor):
--   1. Paste and run PART 1 on its own. It's one transaction: all of it applies or none of it does.
--   2. Run PART 2 (checks) and compare with the expected results written there.
--   3. Say it's done; only then are the admin/contractor pages' Reject buttons safe to click
--      (the server already returns a clear error instead of crashing if this hasn't run yet).

-- ============================== PART 1: columns + constraint ==============================
begin;

alter table public.pyq add column if not exists reject_reason text;
alter table public.pyq add column if not exists rejected_at timestamptz;

alter table public.pyq drop constraint if exists pyq_review_status_check;
alter table public.pyq add constraint pyq_review_status_check
  check (review_status in ('pending', 'approved', 'needs_fix', 'rejected'));

commit;


-- ===== pyq_auto_approve.sql =====
-- Auto-approve trial/real mode for PYQ contractor review (2026-11-02). Trial mode (the default --
-- AUTO_APPROVE_ENABLED unset/false in Railway) only ever flags a pending row with what
-- server.py's auto_check found; nothing leaves pending and students see no change at all.
-- Setting AUTO_APPROVE_ENABLED=true turns on the real switch: a row that passes at check time
-- approves itself, except a random 10% kept back (auto_sampled) for a human spot-check.
--
--   auto_pass        auto_check's verdict the last time this row was swept. NULL until the first
--                     sweep (/admin/pyq-auto-check) or contractor upload reaches it.
--   auto_reasons      comma-separated reason codes auto_check failed on (NULL when auto_pass is
--                     true). Codes: options, broken_text, latex, subject_chapter, duplicate,
--                     diagram, match_following, math_formula, chemical_formula, rejected.
--   auto_checked_at   when auto_check last ran on this row. NULL = never checked -- the sweep
--                     only ever picks up rows where this is still NULL.
--   auto_approved     true only for a row this feature itself approved (reviewed_by = 'auto' or
--                     'auto-bulk'), never set by a human Approve click.
--   auto_sampled      true for the random 10% that passed auto_check while AUTO_APPROVE_ENABLED
--                     was on, but were deliberately left pending for a human spot-check instead
--                     of being auto-approved.
--
-- HOW TO RUN (Supabase dashboard -> SQL Editor):
--   1. Paste and run PART 1 on its own. It's one transaction: all of it applies or none of it does.
--   2. Run PART 2 (checks) and compare with the expected results written there.
--   3. Say it's done; only then do /admin/pyq-auto-check, -auto-approve-all, -unapprove and
--      -auto-stats stop returning their "run pyq_auto_approve.sql first" error (upload and
--      review already work fine either way -- they never depended on this migration).

-- ============================== PART 1: columns + index ==============================
begin;

alter table public.pyq add column if not exists auto_pass boolean;
alter table public.pyq add column if not exists auto_reasons text;
alter table public.pyq add column if not exists auto_checked_at timestamptz;
alter table public.pyq add column if not exists auto_approved boolean default false;
alter table public.pyq add column if not exists auto_sampled boolean default false;

create index if not exists idx_pyq_review_status_auto_pass on public.pyq (review_status, auto_pass);

commit;


-- ===== pyq_language.sql =====
-- Adds Hindi scanned-PDF support to the PYQ pipeline (2026-11-02): a single `language` column,
-- same pattern as add_ncert_content_language_column.sql.
--
--   language   'en' (default, every existing row) or 'hi'. Student-facing reads, auto-approve,
--              and the duplicate-check corpus are all scoped to a single language by server.py --
--              see PYQ_STUDENT_VISIBLE, auto_check(), _pyq_dup_corpus()/_auto_dup_corpus() --
--              Hindi rows stay invisible to students and out of auto-approve until a human
--              reviews them, same as any other 'pending' row.
--
-- Purely additive: no existing column, constraint, or row is touched. Safe to run once in the
-- Supabase SQL editor.
--
-- HOW TO RUN (Supabase dashboard -> SQL Editor):
--   1. Paste and run PART 1 on its own. It's one transaction: all of it applies or none of it does.
--   2. Paste and run PART 2 on its own (match_pyq). If it errors with "cannot change return type
--      of existing function", skip it and send the error over -- server.py's PYQ_STUDENT_VISIBLE
--      filter already drops non-English rows from search results itself, so students stay safe
--      either way.
--   3. Run PART 3 (checks) and compare with the expected results written there.
--   4. Say it's done; only then is the server change (language-aware scan/save/review) safe to push.

-- ============================== PART 1: column + constraint + index ==============================
begin;

alter table public.pyq add column if not exists language text not null default 'en';

update public.pyq set language = 'en' where language is null;

alter table public.pyq drop constraint if exists pyq_language_check;
alter table public.pyq add constraint pyq_language_check check (language in ('en', 'hi'));

create index if not exists idx_pyq_language on public.pyq (language);
-- The duplicate-check corpus and the review queue are both read scoped by (subject, language) --
-- see _pyq_dup_corpus/_auto_dup_corpus in server.py.
create index if not exists idx_pyq_subject_language on public.pyq (subject, language);

commit;

-- ============================== PART 2: match_pyq ==============================
-- Same signature and columns as add_pyq_review_status.sql's own match_pyq (review_status =
-- 'approved' and is_active), plus one more filter: English only, for now -- see requirement 5
-- ("Student-facing practice, tests and search: show only language = 'en'"). CREATE OR REPLACE (no
-- DROP): if the live function's return columns differ from these, Postgres refuses and nothing
-- changes.
create or replace function match_pyq(
  query_embedding vector(1536),
  match_threshold float,
  match_count int
)
returns table (
  id uuid,
  year int,
  subject text,
  question text,
  option_a text,
  option_b text,
  option_c text,
  option_d text,
  correct_answer text,
  diagram_url text,
  has_diagram boolean,
  similarity float
)
language sql stable
as $$
  select
    pyq.id,
    pyq.year,
    pyq.subject,
    pyq.question,
    pyq.option_a,
    pyq.option_b,
    pyq.option_c,
    pyq.option_d,
    pyq.correct_answer,
    pyq.diagram_url,
    pyq.has_diagram,
    1 - (pyq.embedding <=> query_embedding) as similarity
  from pyq
  where pyq.review_status = 'approved'
    and pyq.is_active
    and pyq.language = 'en'
    and 1 - (pyq.embedding <=> query_embedding) > match_threshold
  order by pyq.embedding <=> query_embedding
  limit match_count;
$$;


-- ===== processed_pdfs_soft_delete.sql =====
-- Supports the Processed PDFs popup's Remove / Add file / Undo actions (admin-pyq-preview.html).
--
-- deleted_at: soft-delete marker set by "Remove" and cleared by "Undo". A non-null value means
-- the row never shows up in the list, never counts toward a PDF's counts, and never counts
-- toward the chapter Found/Missing gap summary again -- but the row itself, and every question
-- ever extracted from it, is left completely untouched. Run against the existing processed_pdfs
-- table (see create_processed_pdfs_table.sql).
alter table processed_pdfs add column if not exists deleted_at timestamptz;

-- chapter_number: set directly by the "Add file" form's optional chapter-number field, so a
-- manually-added entry can fill a chapter gap without needing a "Chapter N" pattern baked into
-- its filename. Falls back to the existing filename regex when null, so every pre-existing row
-- behaves exactly as before.
alter table processed_pdfs add column if not exists chapter_number integer;

create index if not exists idx_processed_pdfs_deleted_at on processed_pdfs (deleted_at);

-- ===== pyq_perf_index.sql =====
-- Speeds up the PYQ bank's "open a chapter" read (/pyq-browse, and the same PYQ_STUDENT_VISIBLE
-- shape used by /pyq-chapters, personalised tests, etc). That query filters on
-- subject + chapter + is_active + review_status + language (PYQ_STUDENT_VISIBLE in server.py),
-- but no existing index covers chapter at all -- idx_pyq_subject_language (pyq_language.sql)
-- only narrows by subject+language, leaving chapter and the review/active flags to be filtered
-- row-by-row. This partial index matches the exact student-visible predicate, so a chapter open
-- becomes an index lookup instead of a filtered scan over the subject's full row set.
--
-- Purely additive: no existing column, constraint, or row is touched. Safe to run once in the
-- Supabase SQL editor.
create index if not exists idx_pyq_student_browse
  on public.pyq (subject, chapter, language)
  where is_active and review_status = 'approved';

-- ===== ncert_chunks_v2.sql =====
-- Stage 1 of the English NCERT retrieval rework: a NEW table (ncert_content_v2) built beside the
-- existing ncert_content, with better chunk boundaries (heading/paragraph/sentence-aware instead
-- of the old fixed 500-word split -- see ncert_rechunk_v2.py) plus hybrid vector+keyword search.
--
-- Purely additive. Does NOT touch ncert_content, match_ncert, match_ncert_hi_gemini, or anything
-- the live /chat path reads. search_ncert() in server.py is unchanged; a new search_ncert_v2()
-- reads this table instead, gated behind NCERT_V2_ENABLED (default false, see server.py).
--
-- This repo has no DDL/DATABASE_URL access -- run this once in the Supabase SQL editor, in order,
-- one statement group at a time if the editor balks at running it all together. Requires the
-- pgvector extension, already enabled for the existing `embedding` column on ncert_content.
--
-- Run this file FIRST. Only after it succeeds, run:
--   python ncert_rechunk_v2.py --load
-- (the dry run -- no --load -- needs none of this; it writes nothing to Supabase.)

-- ---------- 1. Table ----------
-- embedding is vector(1536) to match the current English embedding model
-- (OpenAI text-embedding-3-small, same as the old `embedding` column on ncert_content and
-- get_embedding() in server.py). chapter_name_en mirrors ncert_content's own convention: null
-- for English rows (chapter_name IS the English name already), reserved for a future Hindi v2
-- pass the same way the old table uses it today.
create table if not exists public.ncert_content_v2 (
  id uuid primary key default gen_random_uuid(),
  subject text not null,
  class int not null,
  chapter_name text not null,
  chapter_name_en text,
  language text not null default 'en',
  heading text,
  page int,
  chunk_index int not null,
  content text not null,
  content_tsv tsvector generated always as (to_tsvector('english', content)) stored,
  embedding vector(1536),
  created_at timestamptz not null default now(),
  -- Lets ncert_rechunk_v2.py --load re-run safely (upsert on conflict) instead of duplicating
  -- rows if it's ever run twice against the same chapter.
  unique (subject, class, chapter_name, chunk_index)
);

comment on table public.ncert_content_v2 is
  'Stage 1 English NCERT rebuild (heading/paragraph/sentence-aware chunks). Parallel to '
  'ncert_content, not a replacement -- see ncert_chunks_v2.sql and ncert_rechunk_v2.py.';

-- ---------- 2. Keyword search index ----------
create index if not exists ncert_content_v2_tsv_idx
  on public.ncert_content_v2
  using gin (content_tsv);

-- ---------- 3. Vector search index ----------
-- vector(1536) fits pgvector's HNSW limit (2000 dims) directly -- no halfvec cast needed, unlike
-- the Hindi embedding_gemini column (3072 dims, see add_ncert_hi_gemini_hnsw_index.sql).
-- Safe to build now even though the table is empty right after step 1 (ncert_rechunk_v2.py
-- --load's inserts just grow the graph incrementally) -- matches the run order in the task:
-- this SQL first, the --load command after.
set statement_timeout = '15min';
set max_parallel_maintenance_workers = 0;
set maintenance_work_mem = '64MB';
create index if not exists ncert_content_v2_embedding_hnsw
  on public.ncert_content_v2
  using hnsw (embedding vector_cosine_ops);

-- ---------- 4. RPC: plain vector search ----------
-- Same shape as match_ncert, plus heading/page/chunk_index (new columns) and optional
-- filter_subject/filter_class/filter_chapter (match_diagrams' NULL-means-no-filter pattern).
create or replace function match_ncert_v2(
  query_embedding vector(1536),
  match_threshold float,
  match_count int,
  filter_subject text default null,
  filter_class int default null,
  filter_chapter text default null
)
returns table (
  id uuid,
  subject text,
  class int,
  chapter_name text,
  chapter_name_en text,
  language text,
  heading text,
  page int,
  chunk_index int,
  content text,
  similarity float
)
language sql stable
as $$
  select
    ncert_content_v2.id,
    ncert_content_v2.subject,
    ncert_content_v2.class,
    ncert_content_v2.chapter_name,
    ncert_content_v2.chapter_name_en,
    ncert_content_v2.language,
    ncert_content_v2.heading,
    ncert_content_v2.page,
    ncert_content_v2.chunk_index,
    ncert_content_v2.content,
    1 - (ncert_content_v2.embedding <=> query_embedding) as similarity
  from ncert_content_v2
  where ncert_content_v2.embedding is not null
    and 1 - (ncert_content_v2.embedding <=> query_embedding) > match_threshold
    and (filter_subject is null or ncert_content_v2.subject = filter_subject)
    and (filter_class is null or ncert_content_v2.class = filter_class)
    and (filter_chapter is null or ncert_content_v2.chapter_name = filter_chapter)
  order by ncert_content_v2.embedding <=> query_embedding
  limit match_count;
$$;

-- ---------- 5. RPC: hybrid vector + keyword search (reciprocal rank fusion) ----------
-- Standard RRF: each candidate set (vector-similarity order, keyword ts_rank order) contributes
-- 1/(rrf_k + rank) to a fused score; rows found by both lists score higher than a row found by
-- only one. rrf_k = 60 is the commonly-used RRF constant (flattens the gap between rank 1 and
-- rank 2 so one list doesn't dominate just because it ranks its top hit slightly higher).
-- websearch_to_tsquery tolerates arbitrary/garbage query_text (empty tsquery, matches nothing)
-- rather than raising, so a weird query never 500s this function.
create or replace function match_ncert_v2_hybrid(
  query_embedding vector(1536),
  query_text text,
  match_count int default 5,
  filter_subject text default null,
  filter_class int default null,
  filter_chapter text default null,
  rrf_k int default 60
)
returns table (
  id uuid,
  subject text,
  class int,
  chapter_name text,
  chapter_name_en text,
  language text,
  heading text,
  page int,
  chunk_index int,
  content text,
  similarity float,
  rrf_score float
)
language sql stable
as $$
  with vector_ranked as (
    select
      ncert_content_v2.id,
      row_number() over (order by ncert_content_v2.embedding <=> query_embedding) as rnk
    from ncert_content_v2
    where ncert_content_v2.embedding is not null
      and (filter_subject is null or ncert_content_v2.subject = filter_subject)
      and (filter_class is null or ncert_content_v2.class = filter_class)
      and (filter_chapter is null or ncert_content_v2.chapter_name = filter_chapter)
    order by ncert_content_v2.embedding <=> query_embedding
    limit greatest(match_count * 10, 50)
  ),
  keyword_ranked as (
    select
      ncert_content_v2.id,
      row_number() over (
        order by ts_rank(ncert_content_v2.content_tsv, websearch_to_tsquery('english', query_text)) desc
      ) as rnk
    from ncert_content_v2
    where query_text is not null
      and ncert_content_v2.content_tsv @@ websearch_to_tsquery('english', query_text)
      and (filter_subject is null or ncert_content_v2.subject = filter_subject)
      and (filter_class is null or ncert_content_v2.class = filter_class)
      and (filter_chapter is null or ncert_content_v2.chapter_name = filter_chapter)
    order by ts_rank(ncert_content_v2.content_tsv, websearch_to_tsquery('english', query_text)) desc
    limit greatest(match_count * 10, 50)
  ),
  fused as (
    select
      coalesce(v.id, k.id) as id,
      coalesce(1.0 / (rrf_k + v.rnk), 0) + coalesce(1.0 / (rrf_k + k.rnk), 0) as rrf_score
    from vector_ranked v
    full outer join keyword_ranked k on v.id = k.id
  )
  select
    nc.id,
    nc.subject,
    nc.class,
    nc.chapter_name,
    nc.chapter_name_en,
    nc.language,
    nc.heading,
    nc.page,
    nc.chunk_index,
    nc.content,
    coalesce(1 - (nc.embedding <=> query_embedding), 0) as similarity,
    f.rrf_score
  from fused f
  join ncert_content_v2 nc on nc.id = f.id
  order by f.rrf_score desc
  limit match_count;
$$;

-- ROLLBACK (instant, no data loss elsewhere): this table/these functions are purely additive --
--   drop function if exists match_ncert_v2_hybrid;
--   drop function if exists match_ncert_v2;
--   drop table if exists public.ncert_content_v2;
-- ncert_content, match_ncert and match_ncert_hi_gemini are completely untouched either way.

-- ===== ncert_sections.sql =====
-- Run manually in Supabase SQL editor.
-- Holds manually-cleaned NCERT chapter sections, keyed by heading.
-- No embeddings column: retrieval/search is a separate, later feature.

create table if not exists ncert_sections (
    id bigserial primary key,
    class text not null,
    subject text not null,
    chapter text not null,
    heading text not null,
    ordinal int not null,
    text text not null,
    word_count int not null,
    created_at timestamptz not null default now(),
    unique (class, subject, chapter, ordinal)
);

alter table ncert_sections enable row level security;
-- No policies: only the service role (which bypasses RLS) can read or write.

-- ===== alter_provider_usage_log_add_ncert_sections_picker_endpoint.sql =====
-- Widens provider_usage_log's endpoint CHECK constraint to also allow
-- '/chat-ncert-sections-picker' -- the "From NCERT" exact-quote test feature's cheap DeepSeek
-- picker call (see _pick_ncert_sections in server.py, NCERT_SECTIONS_ENABLED). Without this,
-- every log_provider_usage() call for that endpoint silently fails the insert (fails open --
-- the picker call itself still works fine, only its cost/analytics row is lost) -- confirmed
-- live during testing: the picker ran correctly end to end, but 0 of its rows ever reached this
-- table, all rejected by this exact constraint (23514/"violates check constraint
-- provider_usage_log_endpoint_check").
--
-- Based on the current list from alter_provider_usage_log_cache_hits_and_endpoints.sql (the
-- latest prior migration to touch this constraint) -- re-verify that list is still current
-- before running this if more endpoint tags have been added since.
--
-- Safe to run once in the Supabase SQL editor -- purely widens an existing constraint, touches
-- no existing rows.
alter table public.provider_usage_log drop constraint if exists provider_usage_log_endpoint_check;
alter table public.provider_usage_log add constraint provider_usage_log_endpoint_check
  check (endpoint in ('/chat', '/solve', '/classify-difficulty', '/ensure-correct-answer', '/chat-summary',
                      '/chat-summary-truncated', '/chat-verify', '/gemini-cache-storage', '/title',
                      '/summarize-answer', '/chat-alternate-method', '/solve-alternate-method',
                      '/chat-ncert-sections-picker'));

-- ===== ncert_sections_keywords.sql =====
-- Run manually in Supabase SQL editor.
-- Adds a nullable keywords column to ncert_sections so the picker can see
-- more than just the heading for sections that cover many topics under one
-- title (e.g. "1.1 Diversity in the Living World", 1,100+ words).
-- Populated later by a one-time script (load_ncert_section_keywords.py); NULL
-- until then, and the picker falls back to headings-only when it is NULL.

alter table ncert_sections add column if not exists keywords text;

-- ===== mock_exam_columns.sql =====
-- Adds Mock exam support to the pyq table (2026-11-11): lets the same table hold full NEET-pattern
-- mock tests (Physics 45 / Chemistry 45 / Biology 90, positions 1-180) alongside real PYQs,
-- without mock rows ever surfacing where only real PYQs are expected.
--
--   source         'pyq' (default, every existing row) or 'mock'. Same pattern as
--                  pyq_language.sql's `language` column -- purely additive, existing rows untouched.
--   mock_name      e.g. "Mock Test 1". NULL for source = 'pyq' rows.
--   mock_position  1-180, the question's position within that mock (Physics 1-45, Chemistry
--                  46-90, Biology 91-180). NULL for source = 'pyq' rows.
--
-- Every student-facing read, the duplicate-check corpus, and chat/search retrieval (match_pyq)
-- must stay scoped to source = 'pyq' unless the caller is explicitly mock-aware -- see
-- PYQ_STUDENT_VISIBLE and _pyq_dup_corpus()/_auto_dup_corpus() in server.py (updated separately,
-- after this migration runs). Mock rows are never auto-approved and always need manual review,
-- same gate as pyq_review_status.sql's review_status column.
--
-- Purely additive: no existing column, constraint, or row is touched. Safe to run once in the
-- Supabase SQL editor.
--
-- HOW TO RUN (Supabase dashboard -> SQL Editor):
--   1. Paste and run PART 1 on its own. It's one transaction: all of it applies or none of it does.
--   2. Paste and run PART 2 on its own (match_pyq). If it errors with "cannot change return type
--      of existing function", skip it and send the error over -- server.py's PYQ_STUDENT_VISIBLE
--      filter already drops mock rows from search results itself, so students stay safe either way.
--   3. Run PART 3 (checks) and compare with the expected results written there.
--   4. Say "sql done"; only then does the mock-exam review-page work continue.

-- ============================== PART 1: columns + constraints + index ==============================
begin;

alter table public.pyq add column if not exists source text not null default 'pyq';
alter table public.pyq add column if not exists mock_name text;
alter table public.pyq add column if not exists mock_position int;

update public.pyq set source = 'pyq' where source is null;

alter table public.pyq drop constraint if exists pyq_source_check;
alter table public.pyq add constraint pyq_source_check check (source in ('pyq', 'mock'));

alter table public.pyq drop constraint if exists pyq_mock_position_check;
alter table public.pyq add constraint pyq_mock_position_check
  check (mock_position is null or (mock_position between 1 and 180));

alter table public.pyq drop constraint if exists pyq_mock_name_check;
alter table public.pyq add constraint pyq_mock_name_check
  check ((source = 'mock') = (mock_name is not null));

create index if not exists idx_pyq_source on public.pyq (source);
create index if not exists idx_pyq_mock_name_position on public.pyq (mock_name, mock_position)
  where source = 'mock';

commit;

-- ============================== PART 2: match_pyq ==============================
-- Same signature and columns as pyq_language.sql's own match_pyq (review_status = 'approved',
-- is_active, language = 'en'), plus one more filter: real PYQs only. CREATE OR REPLACE (no DROP):
-- if the live function's return columns differ from these, Postgres refuses and nothing changes.
create or replace function match_pyq(
  query_embedding vector(1536),
  match_threshold float,
  match_count int
)
returns table (
  id uuid,
  year int,
  subject text,
  question text,
  option_a text,
  option_b text,
  option_c text,
  option_d text,
  correct_answer text,
  diagram_url text,
  has_diagram boolean,
  similarity float
)
language sql stable
as $$
  select
    pyq.id,
    pyq.year,
    pyq.subject,
    pyq.question,
    pyq.option_a,
    pyq.option_b,
    pyq.option_c,
    pyq.option_d,
    pyq.correct_answer,
    pyq.diagram_url,
    pyq.has_diagram,
    1 - (pyq.embedding <=> query_embedding) as similarity
  from pyq
  where pyq.review_status = 'approved'
    and pyq.is_active
    and pyq.language = 'en'
    and pyq.source = 'pyq'
    and 1 - (pyq.embedding <=> query_embedding) > match_threshold
  order by pyq.embedding <=> query_embedding
  limit match_count;
$$;


-- ===== mock_scan_stats.sql =====
-- Adds scan-cost tracking to processed_pdfs (2026-11-13), shown as a muted line per record in
-- the Processed PDFs popup (admin-pyq-preview.html): model cost, call count, model name(s),
-- pages scanned, and scan duration, for every scan mode. The three q_* columns are mock-exam-only
-- (process_mock_exam_text.scan_mock_exam_pdf + process_mock_exam_vision.apply_vision_to_flagged_questions):
-- questions found, still flagged, and fixed via the Gemini Vision re-read pass.
--
-- Purely additive, all nullable: no existing column, constraint, or row is touched. A scan mode
-- with no cost tracking of its own ("standard", "3col_book") or a mock scan with the vision
-- flag off simply leaves scan_cost_usd/model_calls/models null -- the popup shows that as
-- "no model calls" rather than guessing. Rows written before this migration stay entirely null
-- too, shown as "-". RLS is untouched (server.py only ever writes/reads this table with the
-- service-role key).
--
-- Safe to run once in the Supabase SQL editor.

alter table public.processed_pdfs add column if not exists scan_cost_usd numeric;
alter table public.processed_pdfs add column if not exists model_calls int;
alter table public.processed_pdfs add column if not exists models text;
alter table public.processed_pdfs add column if not exists pages int;
alter table public.processed_pdfs add column if not exists scan_seconds numeric;
alter table public.processed_pdfs add column if not exists q_found int;
alter table public.processed_pdfs add column if not exists q_flagged int;
alter table public.processed_pdfs add column if not exists q_model_read int;


-- ===== ncert_chapter_log.sql =====
-- Adds ncert_chapter_log (2026-11-13): one row per NCERT chapter apply/edit/keyword-regeneration,
-- so admin-ncert-content.html can show cost and load details per chapter without recomputing them
-- from ncert_sections (which has no cost/model/timing columns of its own).
--
--   class / subject / chapter   same identity triple as ncert_sections.
--   source                      'pdf' (chapter applied from the PDF route) or 'manual' (added/edited
--                                by hand via the manual section form, including keyword regeneration
--                                on an existing manual section).
--   keywords_cost_usd           DeepSeek spend for this apply/edit/regeneration event only (not a
--                                running chapter total -- the page sums the chapter's rows itself).
--   model_calls                 number of DeepSeek keyword calls made in this event.
--   model                       DeepSeek model name used for those calls (NULL if model_calls = 0).
--   pages                       PDF page count (NULL for manual rows -- there is no PDF).
--   extract_seconds             wall-clock seconds the PDF extract/clean/validate pipeline took
--                                (NULL for manual rows).
--   sections / words            counts written by this event.
--   deleted_at                  set (not row-deleted) when the chapter is deleted from
--                                ncert_sections, so the chapter's cost history survives the delete.
--
-- Deliberately has no foreign key into ncert_sections: a chapter's log rows must survive that
-- chapter being deleted and reloaded under the same (class, subject, chapter) identity.
--
-- RLS enabled, no policies at all -- service-role key only (ADMIN_HEADERS in server.py), same
-- lockdown as provider_usage_log (create_provider_usage_log_table.sql) and pyq_solution_cache.
-- This is internal cost telemetry, never returned to a contractor response.
--
-- Purely additive. Safe to run once in the Supabase SQL editor.
--
-- HOW TO RUN (Supabase dashboard -> SQL Editor):
--   1. Paste and run everything below. It's one transaction: all of it applies or none of it does.
--   2. Run the checks at the bottom and compare with the expected results written there.
--   3. Say "sql done"; only then does the cost/load-details feature continue.

begin;

create table if not exists public.ncert_chapter_log (
  id bigserial primary key,
  class text not null,
  subject text not null,
  chapter text not null,
  source text not null check (source in ('pdf', 'manual')),
  keywords_cost_usd numeric not null default 0,
  model_calls int not null default 0,
  model text,
  pages int,
  extract_seconds numeric,
  sections int,
  words int,
  created_at timestamptz not null default now(),
  deleted_at timestamptz
);

create index if not exists idx_ncert_chapter_log_class_subject_chapter
  on public.ncert_chapter_log (class, subject, chapter);

alter table public.ncert_chapter_log enable row level security;

commit;


-- ===== mock_exams.sql =====
-- Fixed, saved mock exams for the student mock test page (2026-11-13): lets an admin publish one
-- mock_name (pyq.source = 'mock', see mock_exam_columns.sql) as a real test students can take,
-- graded through the EXISTING server-side mock-tests pipeline (POST /mock-tests/attempts +
-- /submit) instead of a parallel one.
--
--   mock_exams          one row per mock_name, exactly as specified: the publish switch. false
--                       until an admin flips it on from admin-pyq-preview.html's new Mocks panel,
--                       which only allows that once the mock is "ready" (exactly 180 approved
--                       questions, positions 1-180, no gaps/duplicates, every one has an answer --
--                       checked server-side at publish time, not just in the UI). RLS enabled, no
--                       policies: service-role (server.py/ADMIN_HEADERS) only, same convention as
--                       mock_test_attempts below.
--
-- The two ALTERs below are the minimal additive wiring needed to serve a fixed mock through the
-- existing grading code without copying it (mock_test_submit's _grade_attempt etc. stay
-- untouched):
--   mock_test_attempts  gets a new allowed `kind` value, 'fixed_mock' (widening the existing CHECK,
--                       nothing removed), and a nullable `mock_name` column (FK to mock_exams) so
--                       a fixed-mock attempt can be told apart from a random/official/personalised
--                       one and matched back to its mock.
--   mock_results        gets the same nullable `mock_name` column, written at grading time, so
--                       GET /mock-exams can list a student's past attempts per mock the same way
--                       /mock-tests/available already does via mock_test_id. Unpublishing a mock
--                       later never touches these rows (ON DELETE SET NULL, and nothing here ever
--                       deletes a mock_exams row anyway) -- a student's existing attempts/results
--                       stay exactly as they were.
--
-- Purely additive: no existing column, constraint, or row is touched other than widening the
-- `kind` check on mock_test_attempts. Safe to run once in the Supabase SQL editor.
--
-- HOW TO RUN (Supabase dashboard -> SQL Editor):
--   1. Paste and run PART 1 on its own. It's one transaction: all of it applies or none of it does.
--   2. Run PART 2 (checks) and compare with the expected results written there.
--   3. Say "sql done"; only then does the rest of this feature continue.

-- ============================== PART 1: table + columns + constraints ==============================
begin;

create table if not exists public.mock_exams (
  mock_name text primary key,
  title text,
  published boolean not null default false,
  published_at timestamptz,
  created_at timestamptz default now()
);

alter table public.mock_exams enable row level security;
-- No policies at all, for either role -- this is a global admin-config table, not a per-user one,
-- so there's no "read your own row" case the way mock_test_attempts has.
revoke all on public.mock_exams from anon, authenticated;

alter table public.mock_test_attempts drop constraint if exists mock_test_attempts_kind_check;
alter table public.mock_test_attempts add constraint mock_test_attempts_kind_check
  check (kind in ('random', 'official', 'personalised', 'personalised_catalog', 'fixed_mock'));

alter table public.mock_test_attempts add column if not exists mock_name text
  references public.mock_exams(mock_name) on delete set null;

alter table public.mock_results add column if not exists mock_name text
  references public.mock_exams(mock_name) on delete set null;

create index if not exists idx_mock_test_attempts_mock_name on public.mock_test_attempts (mock_name) where mock_name is not null;
create index if not exists idx_mock_results_user_mock_name on public.mock_results (user_id, mock_name) where mock_name is not null;

commit;


-- ===== ncert_chapter_verify.sql =====
-- Adds text cross-check columns to ncert_chapter_log (2026-11-13), for the upload-time PDF-vs-
-- cleaned-sections comparison (admin-ncert-content.html's Preview/Apply) and the "Verify against
-- PDF" action for chapters already loaded. See ncert_chapter_log.sql for the table itself.
--
--   source_words         total word count of the PDF's text layer (all pages, before cleaning).
--   kept_words           word count actually stored across the chapter's ncert_sections rows.
--   coverage_pct         kept_words / source_words * 100, written by the PDF-route Apply only --
--                         NOT touched by "Verify against PDF" (that action re-checks whatever is
--                         currently stored against a PDF; it doesn't redo the original load).
--   dropped_lines_count  how many PDF lines were classified as dropped (running header, page
--                         number, figure caption/label, box/sidebar, unit intro, repeated
--                         contents, other) during that same Apply.
--   verified_at          when a cross-check last ran for this chapter -- either the Apply that
--                         loaded it, or a later "Verify against PDF" run.
--   verify_status        'PASS' or 'FAIL' (null = never checked, shown as "never" on the page).
--   verify_summary        short plain-text summary (e.g. "FAIL - 94.1% coverage, 2 sentence
--                         mismatch(es), 1 missing paragraph(s)"); if an admin applied anyway on a
--                         FAIL, that is appended here (there is no separate override column).
--
-- source_words/kept_words/coverage_pct/dropped_lines_count are only ever written by the PDF-route
-- Apply (ncert_ingest.py's --apply does the same, see write_chapter_log). verified_at/verify_status/
-- verify_summary are written by that SAME Apply, and are later overwritten in place -- on every
-- non-deleted log row for the chapter -- by "Verify against PDF", so the page always reads the
-- chapter's current verify state off whichever row it looks at.
--
-- The dropped lines themselves and the mismatch/missing-paragraph excerpts are NEVER stored here
-- (or anywhere) -- only the counts and the short summary string. Nullable, additive, no backfill:
-- every chapter loaded before this migration simply has nulls here, same as it already does for
-- source/cost/model/pages (see ncert_chapter_log.sql's own note on that).
--
-- Purely additive. Safe to run once in the Supabase SQL editor.
--
-- HOW TO RUN (Supabase dashboard -> SQL Editor):
--   1. Paste and run everything below. It's one transaction: all of it applies or none of it does.
--   2. Run the checks at the bottom and compare with the expected results written there.
--   3. Say "sql done"; only then does the text cross-check feature continue.

begin;

alter table public.ncert_chapter_log
  add column if not exists source_words int,
  add column if not exists kept_words int,
  add column if not exists coverage_pct numeric,
  add column if not exists dropped_lines_count int,
  add column if not exists verified_at timestamptz,
  add column if not exists verify_status text,
  add column if not exists verify_summary text;

alter table public.ncert_chapter_log drop constraint if exists ncert_chapter_log_verify_status_check;
alter table public.ncert_chapter_log
  add constraint ncert_chapter_log_verify_status_check
  check (verify_status is null or verify_status in ('PASS', 'FAIL'));

commit;


-- ===== ncert_verify_decisions.sql =====
-- Adds ncert_verify_decisions (2026-11-14): one row per difference an admin has marked "OK" on
-- the redesigned "Verify against PDF" result (admin-ncert-content.html). A "real" difference the
-- admin has decided is fine no longer counts against the PASS/FAIL verdict the next time the same
-- chapter is checked -- until the underlying text changes, which changes diff_key and makes the
-- decision stop matching (it is never auto-cleaned; a stale decision for a difference that no
-- longer occurs is simply never looked up again).
--
--   class/subject/chapter   which chapter this decision is scoped to.
--   diff_key                sha256(type + "|" + normalized pdf excerpt + "|" + normalized stored
--                            excerpt)[:24], computed in ncert_verify.py -- a hash, never the
--                            chapter's actual text. See ncert_verify._diff_key.
--   decided_at              when the admin marked this one "OK".
--
-- unique(class, subject, chapter, diff_key) -- marking the same difference "OK" twice is a no-op
-- (upsert on that key), not a second row.
--
-- RLS enabled, no policies at all -- same pattern as provider_usage_log/media_doubt_log: only the
-- service-role key (server.py's own Supabase client) can ever read or write this table, no anon/
-- authenticated access, nothing served to a client directly.
--
-- Purely additive, no backfill. Safe to run once in the Supabase SQL editor.
--
-- HOW TO RUN (Supabase dashboard -> SQL Editor):
--   1. Paste and run everything below. It's one transaction: all of it applies or none of it does.
--   2. Run the checks at the bottom and compare with the expected results written there.
--   3. Say "sql done"; only then does the redesigned verify-result feature continue.

begin;

create table if not exists public.ncert_verify_decisions (
  id bigserial primary key,
  class text not null,
  subject text not null,
  chapter text not null,
  diff_key text not null,
  decided_at timestamptz not null default now(),
  unique (class, subject, chapter, diff_key)
);

create index if not exists ncert_verify_decisions_chapter_idx
  on public.ncert_verify_decisions (class, subject, chapter);

alter table public.ncert_verify_decisions enable row level security;
-- No policies -- locked to the service-role key only, same as provider_usage_log/media_doubt_log.
-- This table never needs to be read by anon/authenticated clients.

commit;


-- ===== embedding_cache_dedupe.sql =====
-- SKIPPED: embedding_cache_dedupe.sql -- one-off dedup maintenance (diagnostic counts + a conditional DELETE + VACUUM FULL) for a production data-quality incident; a no-op on a fresh empty table, and VACUUM FULL cannot run inside a scripted migration transaction anyway

-- ===== ncert_rename_chapter.sql =====
-- Adds ncert_rename_chapter() (2026-11-16): renames a chapter across every table keyed by
-- (class, subject, chapter) -- ncert_sections, ncert_chapter_log (including soft-deleted rows, so
-- a chapter's cost/load history still matches after it's renamed) and ncert_verify_decisions (so
-- an already-approved verify difference keeps matching too) -- in one transaction, for
-- admin-ncert-content.html's chapter rename feature.
--
-- The caller (server.py's /admin/ncert-content/chapter/rename) checks the new name isn't already
-- used by another chapter of the same class/subject before calling this function; this function
-- itself only performs the renames and reports how many rows it touched in each table.
--
-- Safe to deploy the server/frontend change before running this -- the endpoint already handles
-- a missing function with a plain error message instead of a crash.
--
-- HOW TO RUN (Supabase dashboard -> SQL Editor):
--   1. Paste and run everything below.
--   2. Run the checks at the bottom and compare with the expected results written there.
--   3. Say "sql done"; only then does chapter rename work end to end.

create or replace function public.ncert_rename_chapter(
  p_class text, p_subject text, p_old_chapter text, p_new_chapter text
)
returns table (sections_updated bigint, log_updated bigint, decisions_updated bigint)
language plpgsql
as $$
declare
  v_sections bigint;
  v_log bigint;
  v_decisions bigint;
begin
  update public.ncert_sections set chapter = p_new_chapter
    where class = p_class and subject = p_subject and chapter = p_old_chapter;
  get diagnostics v_sections = row_count;

  update public.ncert_chapter_log set chapter = p_new_chapter
    where class = p_class and subject = p_subject and chapter = p_old_chapter;
  get diagnostics v_log = row_count;

  update public.ncert_verify_decisions set chapter = p_new_chapter
    where class = p_class and subject = p_subject and chapter = p_old_chapter;
  get diagnostics v_decisions = row_count;

  return query select v_sections, v_log, v_decisions;
end;
$$;


-- ===== add_pyq_embedding_hnsw_index.sql =====
set statement_timeout = '15min';
set max_parallel_maintenance_workers = 0;
set maintenance_work_mem = '64MB';
create index if not exists pyq_embedding_hnsw
  on public.pyq
  using hnsw (embedding vector_cosine_ops)
  where embedding is not null;


-- ===== mock_delete_log.sql =====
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

-- ===== client_errors.sql =====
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

-- ===== create_chat_shares_table.sql =====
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

-- ===== add_chat_share_visibility_and_invites.sql =====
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

-- ===== pyq_fix_cycle.sql =====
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

-- ===== create_admin_jobs_and_locks.sql =====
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


-- ===== chat_safety_flags.sql =====
-- Visibility net for server.py's _classify_safety_risk (see its block comment, right above
-- /chat in server.py): a best-effort keyword/pattern check on incoming /chat messages for
-- self-harm, jailbreak, romantic-roleplay, and illegal/dangerous-request categories. Never
-- blocks or changes the student's answer -- this table only exists so the team has an audit
-- trail, since until now nothing logged these at all and the only thing catching them was
-- DeepSeek/Qwen's own baseline alignment. To apply: run this whole file once in the Supabase
-- SQL editor. Not run automatically -- until it is, _log_safety_flag's INSERT will just fail
-- silently (it's wrapped in a bare try/except, same fire-and-forget pattern as
-- _log_answer_cache_event) and nothing is flagged.
--
-- RLS is enabled with NO policies, same lockdown as answer_cache_log/todo_tasks/etc.: every
-- real read/write goes through server.py using the service-role key (ADMIN_HEADERS), which
-- bypasses RLS entirely, so a student's own anon-key session can never read or write this
-- table directly. message_preview deliberately caps at 200 chars server-side (see
-- _log_safety_flag) -- enough to review context without this table hoarding the full text of
-- what may be a sensitive disclosure.

create table if not exists chat_safety_flags (
  id bigint generated by default as identity primary key,
  created_at timestamptz not null default now(),
  category text not null,
  user_id uuid null,
  is_guest boolean not null default false,
  ip text null,
  device_id text null,
  message_preview text null,
  endpoint text not null default '/chat'
);

create index if not exists chat_safety_flags_created_at_idx
  on chat_safety_flags (created_at desc);

create index if not exists chat_safety_flags_category_idx
  on chat_safety_flags (category, created_at desc);

alter table chat_safety_flags enable row level security;

-- ============================================================================================
-- HAND-WRITTEN: ncert-daigrams storage bucket (public, diagram images)
-- ============================================================================================
-- Confidence: medium. No SQL file in this repo creates this bucket (server.py's own comment at
-- DIAGRAMS_BUCKET = "ncert-daigrams" calls it "the bucket name as actually created in Supabase",
-- i.e. created by hand in the dashboard, same as create_chat_uploads_bucket.sql had to do
-- explicitly for chat-uploads). file_size_limit is NOT confirmed against a live constant in this
-- repo (no MAX_DIAGRAM_* byte cap was found in server.py) -- 10 MB is a reasonable default for a
-- reference diagram image, not a verified production value. Adjust if diagram uploads on staging
-- ever get rejected for size.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('ncert-daigrams', 'ncert-daigrams', true, 10485760,
        array['image/jpeg', 'image/png', 'image/webp'])
on conflict (id) do update
  set public = true,
      file_size_limit = excluded.file_size_limit,
      allowed_mime_types = excluded.allowed_mime_types;

-- Make every table/function/bucket above visible to PostgREST immediately.
notify pgrst, 'reload schema';
