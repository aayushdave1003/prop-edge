# Scheduling: external pinger + gated GitHub-cron backstop

## Why GitHub cron alone doesn't work

GitHub Actions `schedule:` triggers are best-effort, and for this repo the
degradation was measured, not hypothetical:

- **Nov 24–30, 2026** — the 14:00 UTC daily cron fired 7–14h late every day
  (21:26 UTC → 04:17 UTC-next-day starts). On Nov 30 the drift crossed
  midnight UTC and the then-UTC-dated `TODAY` skipped the whole slate.
  Fixed with PT-anchored dates in `daily.sh` + relocating the cron to 11:37.
- **Dec 2, 2026** — the scheduler fired **neither** the 11:37 daily cron nor
  the 05:20 soccer cron *all day*. Repo-wide drought, not a config problem:
  both workflows were `state=active` with valid crons, and every other cron
  here lagged 1–21h that day (db-backup's 10:00 trigger arrived at 07:33 the
  next morning). Cost: zero picks on a 9-NBA + 3-NHL + 13-soccer day.

Lateness is survivable (PT-anchored dates + the ≥30min-to-kickoff guard make a
late run safe); **"never fires" is not**, and no in-repo change fixes it.

## Architecture

- **Primary**: an external pinger (cron-job.org) POSTs a `workflow_dispatch`
  at the exact intended times — `daily.yml` at **11:37 UTC**,
  `soccer_picks.yml` at **05:20 UTC**.
- **Backstop**: each workflow keeps a `schedule:` cron ~90min after its pinger
  slot (`daily.yml` 13:07 UTC, `soccer_picks.yml` 06:50 UTC). A `gate` job
  (cron fires only; ~10s) checks for a run of the same workflow in the last
  20h that succeeded or is still queued/running, and skips the real job if so.
  The gate **fails open** — if its API call errors, the pipeline runs. So if
  the pinger run failed or never arrived, the backstop runs for real, and the
  backstop also acts as a one-shot retry after a failed morning run.
- Double-run safety regardless: pick dedup by (player, stat, direction, line,
  PT-date) + the kickoff guard make an occasional duplicate run a no-op.

## Mac-side pinger (installed 2026-12-22 — partial coverage)

Until the cron-job.org setup below exists, two launchd agents on the owner's
Mac (`scripts/launchd/*.plist`, copied to `~/Library/LaunchAgents`) run
`scripts/dispatch_workflow.sh` via the authenticated `gh` CLI:

- `com.prop-edge.dispatch-daily` — 3:37 AM local → `daily.yml`
- `com.prop-edge.dispatch-soccer` — 9:40 PM local → `soccer_picks.yml`

If the Mac is asleep at fire time, launchd runs the job on next wake (late but
far better than GitHub's 4–21h drift, which gave 8 zero-pick days out of 18 in
Dec 2026); if the Mac is off, the day falls back to the gated GitHub cron.
Logs: `~/Library/Logs/prop-edge-dispatch.log`. The cron-job.org pinger below
is still the complete, laptop-independent fix — both can coexist safely (the
workflows dedup).

## One-time setup (owner actions — ~10 minutes)

### 1. Mint the PAT

GitHub → Settings → Developer settings → **Fine-grained personal access
tokens** → Generate new token:

- Name: `cron-dispatch-prop-edge`
- Expiration: 1 year (set a renewal reminder)
- Repository access: **Only select repositories** → `aayushdave1003/prop-edge`
- Repository permissions: **Actions → Read and write** (nothing else)

Blast radius if it ever leaks: trigger/cancel Actions runs on this one public
repo. It cannot read secrets or push code.

### 2. Verify the token works

```bash
curl -i -X POST \
  -H "Authorization: Bearer $PAT" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  https://api.github.com/repos/aayushdave1003/prop-edge/actions/workflows/soccer_picks.yml/dispatches \
  -d '{"ref":"main"}'
```

Expect `HTTP/2 204` and a new soccer-picks run in the Actions tab within
seconds. (Optional: keep the token in `.env` as `GH_DISPATCH_PAT` — `.env` is
gitignored — for future re-tests.)

### 3. Create the two pinger jobs (cron-job.org, free tier)

For each job — **daily** (`daily.yml`, schedule 11:37 UTC) and **soccer**
(`soccer_picks.yml`, schedule 05:20 UTC):

- URL: `https://api.github.com/repos/aayushdave1003/prop-edge/actions/workflows/<file>/dispatches`
- Method: POST, request body: `{"ref":"main"}`
- Headers:
  - `Authorization: Bearer <PAT>`
  - `Accept: application/vnd.github+json`
  - `X-GitHub-Api-Version: 2022-11-28`
  - `Content-Type: application/json`
- Schedule: set the job's timezone to **UTC**, then 05:20 / 11:37 daily
- Enable the job's **failure notification** email — that alarm means "GitHub
  refused the dispatch" (expired PAT is the likely cause); the backstop cron
  still covers the day

A successful dispatch returns 204 (counts as success — 2xx — on cron-job.org).

## Operational notes

- **PAT expiry** is the designed failure: the pinger starts getting 401s
  (failure emails), the backstop crons keep the pipeline alive at GitHub's
  mercy until the token is re-minted and pasted into both pinger jobs.
- If cron-job.org itself degrades, any scheduler that can POST with custom
  headers works (Railway cron service on the existing project, Cloudflare
  Workers cron, GCP Cloud Scheduler). The repo side needs no change.
- Manual kick, any time: `gh workflow run daily.yml` (or the Actions tab).
