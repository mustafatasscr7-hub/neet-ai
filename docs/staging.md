# Staging environment

How to stand up and deploy the `staging` branch. Never copy production's actual secret
values into staging — give staging its own keys/projects throughout.

## Env vars (names only — values live in each platform's own secret store)

Required (same names as production, staging's own values):

- `APP_ENV` — set to `staging` (turns on the `X-Robots-Tag: noindex` header and the
  `"env"` field on `/health/ready`)
- `SUPABASE_URL`, `SUPABASE_KEY`, `SUPABASE_SERVICE_KEY` — point at a separate, empty
  Supabase project, never the production one
- `DEEPSEEK_KEY`, `QWEN_API_KEY`, `GEMINI_API_KEY`, `OPENAI_KEY`
- `ADMIN_PASSWORD`
- `CONTRACTOR_PDF_KEY`

Optional (feature flags / integrations, all have working defaults):

- `SENTRY_DSN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `REDIS_URL`, `ENABLE_DOCS`
- `HINDI_UPLOADS_ENABLED`, `AUTO_APPROVE_ENABLED`
- `NCERT_V2_ENABLED`, `NCERT_SECTIONS_ENABLED`, `NCERT_SHORTLIST_ENABLED`,
  `NCERT_PICKER_SKIP_ENABLED`, `NCERT_SHORTLIST_SIZE`, `NCERT_SHORTLIST_MIN_SECTIONS`,
  `NCERT_OLD_CHAPTER_MIN_SCORE`, `NCERT_PICKER_SKIP_MIN_SCORE`, `NCERT_QUOTE_MAX`,
  `NCERT_CONTENT_REV`
- `TRUSTED_PROXY_COUNT`, `DEVICE_SESSION_GRACE_PERIOD_MINUTES_OVERRIDE`, `GEOIP_DB_DIR`,
  `REPLY_AVAILABILITY_TIMING_LOG`, `UVICORN_WORKERS`

Set automatically by the host, no action needed: `PORT`, `RAILWAY_ENVIRONMENT`,
`RAILWAY_GIT_COMMIT_SHA`.

## Database

Create a separate, empty Supabase project for staging. Run
`supabase/staging_schema.sql` once, top to bottom, in that project's SQL editor — see the
file's own header comment for the script order and what it intentionally skips. If the
retention-cleanup cron jobs should also run on staging, enable the `pg_cron`/`pg_net`
extensions and add the two Vault secrets by hand afterward, same manual step production
needed (noted in the schema file).

## Deploying

- **Backend (Railway):** point a separate Railway service at this repo's `staging`
  branch. Set `APP_ENV=staging` plus the env vars above, using the staging Supabase
  project's own values. Railway redeploys automatically on every push to `staging`.
- **Frontend (Vercel):** point a Vercel project (or a second domain on the same project)
  at the `staging` branch, served from `dev.neet-ai.com`. Vercel redeploys automatically
  on push, the same way production does from `main`.
- Only ever push the `staging` branch for this environment — `main` stays production.

## Frontend host switch

Every page loads `env-config.js` first and reads `window.NEET_ENV.{API_BASE,SUPABASE_URL,
SUPABASE_KEY}` instead of hardcoding them. On any hostname starting with `dev.` or
containing `staging`, it points at the staging backend and the staging Supabase project;
every other hostname (including local dev) keeps the exact production values. No code
change is needed to add a second staging-like preview host — just give it a hostname that
matches one of those two rules.
