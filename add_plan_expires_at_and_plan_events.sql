alter table public.user_plan add column if not exists plan_expires_at timestamptz null;
create index if not exists user_plan_expires_idx on public.user_plan (plan_expires_at) where plan_expires_at is not null;
create table if not exists public.plan_events (id bigint generated always as identity primary key, user_id uuid not null, changed_at timestamptz not null default now(), changed_by text not null default 'admin', action text not null, old_plan text, new_plan text, old_expires_at timestamptz, new_expires_at timestamptz, note text);
create index if not exists plan_events_user_idx on public.plan_events (user_id, changed_at desc);
alter table public.plan_events enable row level security;
