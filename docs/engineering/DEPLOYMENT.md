# Deployment

MentorOS runs as **one Vercel project** backed by **Supabase provisioned through Vercel Storage**.

| Piece | Where | Notes |
| --- | --- | --- |
| SPA (React/Vite) | Vercel static output `frontend/dist` | SPA fallback rewrite to `index.html` |
| API (FastAPI) | Vercel Python function `api/index.py` → `/api/*` | region `bom1` (Mumbai), next to the database; 60 s max duration |
| Database | Supabase Postgres (`ap-south-1`) | pooled `POSTGRES_URL` for requests, `POSTGRES_URL_NON_POOLING` for migrations |
| Auth | Supabase Auth | email/password; Google optional |
| Storage | Supabase Storage | `avatars` (public, 3 MB images) · `resumes` (private, 5 MB PDF, signed URLs) |
| Scheduler | Vercel Cron | `GET /api/v1/ops/cron/nightly` at 20:30 UTC (02:00 IST), `Authorization: Bearer $CRON_SECRET` |

Celery/Redis are **not required** in the hosted deployment: recomputation is fast enough (≈1–2 s for 150 students) to run synchronously, after every import and nightly via Vercel Cron. A Celery broker can be configured for self-hosting (`CELERY_BROKER_URL`).

## Current production

- Vercel account: `penguinnsid` (Hobby) · project `mentorostest`
- Production URL: https://mentorostest.vercel.app <!-- confirm under Vercel → mentorostest → Domains -->
- Supabase store: `supabase-cyclamen-coin` (Free plan, `ap-south-1`, managed through Vercel → Storage)
- Health: `/api/v1/health` (includes the deployed commit), readiness: `/api/v1/health/ready` (DB round-trip + migration revision)
- Deployed with the Vercel CLI (the project is **not** linked to the GitHub repository, because the repository
  is on a personal account; see *Deploying a new version*).
- Previous deployment (`ainesh1` / `mentoros-murex.vercel.app`, demo data only) is to be turned off once the team has moved to this one; README and MASTER_PROGRESS still link to it as the demo.

## Environment variables

Injected by the Supabase integration: `POSTGRES_URL`, `POSTGRES_URL_NON_POOLING`, `SUPABASE_URL`,
`SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`
(and on older Supabase projects `SUPABASE_JWT_SECRET`; newer projects sign tokens with keys the API fetches
itself, so it is not needed). The SPA reads `NEXT_PUBLIC_*` via Vite `envPrefix`.

When connecting the integration: leave **Custom Prefix empty** (a prefix renames the variables, e.g.
`STORAGE_POSTGRES_URL`, and the app then silently falls back to a local SQLite file and has no sign-in),
keep the public prefix `NEXT_PUBLIC_`, leave *Supabase Preview Branch* unticked, and connect Production and Preview.

Set on the project (Production and Preview):

| Variable | Type | Value |
| --- | --- | --- |
| `ENVIRONMENT` | Config | `production` |
| `APP_BASE_URL` | Config | the production URL, no trailing `/` |
| `SCORING_PERIOD` | Config | current term, e.g. `2026-ODD` |
| `ALLOWED_EMAIL_DOMAINS` | Config | `mitwpu.edu.in` |
| `OPS_TOKEN` | Secret | random string; enables the bootstrap endpoints (unset it to disable them) |
| `CRON_SECRET` | Secret | random string; Vercel Cron sends it to the nightly job |
| `DEFAULT_PASSWORD_STUDENT`, `DEFAULT_PASSWORD_MENTOR`, `DEFAULT_PASSWORD_ADMIN` | Secret | role default passwords. Any active profile with an email (imported or added in People) signs in the first time with its role's default, then must choose its own; admins can reset a login back to it (People → *Reset password to default*). Leave one empty and that role cannot sign in with a password |
| `DEMO_ACCOUNT_PASSWORD` | Secret | random string; required by `bootstrap/provision` even when there is no demo data |

Optional: `LLM_PROVIDER` + its API key (assistant); Google sign-in needs the Google provider enabled in
Supabase **and** `GOOGLE_OAUTH_ENABLED=true` **and** `VITE_ENABLE_GOOGLE_AUTH=true` (the last one is read at
build time, so redeploy). Email, webhook and connectors: see `.env.example`.
A changed variable only takes effect on the next deploy.

## Setting up a new deployment from scratch

1. `npm install -g vercel`, `vercel login`, then `vercel link` in the repository root and create a new project
   (keep the default settings; `vercel.json` defines the build, routes, region and cron).
2. Vercel → project → Storage → create **Supabase**, region **Mumbai (ap-south-1)**, settings as above.
3. Add the environment variables above **before the first deploy** (the SPA reads the Supabase keys at build time).
4. `vercel deploy --prod`. Deploy to production directly: preview URLs are behind Vercel's login by
   default, which blocks the bootstrap calls. Note the stable *Aliased* URL it prints and set `APP_BASE_URL` to it.
5. Supabase → Authentication → URL Configuration: Site URL = the production URL; Redirect URLs: add
   `<production URL>/**`. Redeploy so `APP_BASE_URL` takes effect.
6. Create the schema and storage buckets (see *Bootstrap endpoints*): `migrate`, then `provision`.
   Do **not** run `seed` for a real deployment. Check `/api/v1/health/ready` shows the latest revision.
7. First admin: the database has no users and sign-in only admits existing `users` rows, so create one by hand.
   Supabase → Authentication → Users → *Add user* (institutional email, password, *Auto Confirm User*), then in the
   SQL Editor:
   ```sql
   insert into public.users (email, full_name, role, is_active, is_synthetic, created_at)
   values ('admin.name@mitwpu.edu.in', 'Admin Name', 'admin', true, false, now());
   ```
   Use the same email in lower case. The first sign-in links the two. Further people are added in the app
   (People → Add person).
8. Import data: Data & reports → *Mentor allocation sheets* (see `docs/data-import.md`).

## Bootstrap endpoints

All require `X-Ops-Token: $OPS_TOKEN` and are disabled when `OPS_TOKEN` is unset. Each is idempotent.

```bash
curl -X POST "$URL/api/v1/ops/bootstrap/migrate"   -H "X-Ops-Token: $OPS_TOKEN"  # alembic upgrade head + RLS hardening
curl -X POST "$URL/api/v1/ops/bootstrap/provision" -H "X-Ops-Token: $OPS_TOKEN"  # storage buckets (+ Supabase logins for demo users, if any)
curl -X POST "$URL/api/v1/ops/bootstrap/seed"      -H "X-Ops-Token: $OPS_TOKEN"  # DEMO ONLY: knowledge base + synthetic institution
```

On Windows use `curl.exe` (in PowerShell `curl` is an alias for something else).
Migrations run under a Postgres advisory lock, so concurrent deploys cannot race. They can also be run from a
terminal: set `ALEMBIC_DATABASE_URL` to the Supabase **session pooler** or direct connection string (never the
transaction pooler, port 6543) and run `python -m alembic -c backend/alembic.ini upgrade head`. Check
`alembic ... current` first: it must show the previous revision, and there must be a single head.

## Deploying a new version

Deploy from an up-to-date `main`, never from a working folder with uncommitted changes. `.vercelignore` keeps
`data/` (institutional spreadsheets with personal data), virtual environments and tests out of the upload;
check the upload size the CLI prints (a few MB) and cancel if it is far larger.

```bash
git checkout main && git pull
vercel deploy --prod --build-env BUILD_COMMIT_SHA=$(git rev-parse HEAD) --env BUILD_COMMIT_SHA=$(git rev-parse HEAD)
curl -X POST "$URL/api/v1/ops/bootstrap/migrate" -H "X-Ops-Token: $OPS_TOKEN"   # only when a migration was added
```

In PowerShell, set `$sha = git rev-parse HEAD` first and use `$sha` in place of `$(git rev-parse HEAD)`.

When a release adds a migration, run `migrate` immediately after the deploy: new code on the old schema (or the
reverse) breaks pages until both match.

Once the repository can be linked (Vercel → Project → Settings → Git; needs the repository owner to install the
Vercel GitHub app, or the repository moved to an organisation), every merge to `main` deploys automatically and
the manual `vercel deploy` step goes away.

## Going live with real data

1. Set up as in *Setting up a new deployment from scratch* (no demo data). If a deployment does contain demo data,
   remove it first: Data & reports → *Remove demo data…* (institutional admin only), before the first real import.
2. Import the mentor allocation sheets, then attendance, results, LMS and placement CSVs (or configure connectors).
3. Unset `OPS_TOKEN` (disables the bootstrap endpoints) and redeploy; set it again only for a release with a migration.
4. Move Supabase to a plan with daily backups before people depend on it (the Free plan has none and pauses
   after a week of inactivity), and turn on two-factor sign-in for the Vercel and Supabase accounts.
