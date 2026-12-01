#!/usr/bin/env bash
# prop-edge daily ritual — runs every morning via cron (see scripts/install_cron.sh)
# Self-healing: re-fetches yesterday + today, auto-resolves placeholder game_ids,
# rebuilds rolling features after new box scores land, settles before AND after
# logging new picks so anything for already-final games settles in the same run.
#
# Resilience (E3): we deliberately do NOT use `set -e`. A single failed ingest or
# feature step (a transient DB blip, an API timeout) must not abort the whole run
# before pick generation — that's how entire days of picks were lost. Each failure
# is logged via the ERR trap and the run continues; a final check reports whether
# picks actually landed.
set -uo pipefail
FAILURES=0
trap 'rc=$?; FAILURES=$((FAILURES+1)); echo "⚠️  daily.sh: step failed (rc=$rc) near line $LINENO — continuing"' ERR

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR/.."

# Load .env so cron (which has no environment) picks up RAILWAY_DATABASE_URL
if [ -f ".env" ]; then
    set -a
    source .env
    set +a
fi

# Activate venv if present (local cron). On CI (GitHub Actions) there's no venv;
# deps are installed into the system Python instead.
[ -d .venv ] && source .venv/bin/activate || true

# Log everything to a dated file
LOG_DIR="logs"
mkdir -p "$LOG_DIR"
LOGFILE="$LOG_DIR/daily_$(date +%Y-%m-%d).log"

exec > >(tee -a "$LOGFILE") 2>&1

# Dates are PT-anchored, matching every PT-date query in the pipeline (pick
# dedup, health check, dashboard). The runner clock is UTC and GitHub's cron
# has drifted up to 14h late — on 2026-11-30 it fired at 04:17 UTC Dec 1, so a
# UTC-dated TODAY targeted Dec 1 and the ENTIRE Nov 30 slate was skipped. PT
# dates only roll at 08:00 UTC, so a drifted run keeps the intended slate.
YESTERDAY=$(TZ=America/Los_Angeles date -v-1d +%Y-%m-%d 2>/dev/null || TZ=America/Los_Angeles date -d "yesterday" +%Y-%m-%d)
TODAY=$(TZ=America/Los_Angeles date +%Y-%m-%d)
TOMORROW=$(TZ=America/Los_Angeles date -v+1d +%Y-%m-%d 2>/dev/null || TZ=America/Los_Angeles date -d "tomorrow" +%Y-%m-%d)

# Use Railway DB for daily operations if configured
if [ -n "${RAILWAY_DATABASE_URL:-}" ]; then
    export DATABASE_URL="$RAILWAY_DATABASE_URL"
    echo "Using Railway DB for daily operations"
fi

echo ""
echo "======================================================"
echo "  prop-edge daily ritual: $TODAY"
echo "  Log: $LOGFILE"
echo "======================================================"

# ── 0. Canonical team rosters ────────────────────────────────────────────────
# Seed/refresh each league's FULL team list with correct abbreviations, so the
# UI shows all teams (MLB 30 / NHL 32) and not just the ones with recent games.
# The schedule ingest otherwise only creates a team the first time it plays, and
# mangles MLB abbreviations (name[:3] → LOS/SAN collisions). Cheap + idempotent.
echo "--- Team rosters (MLB + NHL) ---"
python -m props.ingest.mlb_teams || echo "WARN: mlb_teams sync failed"
python -m props.ingest.nhl_teams || echo "WARN: nhl_teams sync failed"
# Player → current team from official rosters (fixes trades; MLB/NHL by id,
# NBA/WNBA by name). Update-only, never clears — safe + idempotent.
echo "--- Roster sync (current_team_id) ---"
python -m props.ingest.rosters || echo "WARN: roster sync failed"

# ── 1. Schedules (yesterday + today + tomorrow for early-morning runs) ──────
# Schedule window: yesterday (self-heal for games that moved or finished late)
# through SCHED_DAYS_AHEAD days out.
#
# WHY A FORWARD WINDOW, NOT JUST TOMORROW: a line can only resolve to a pick if
# its game is already in `games`. Books post lines days ahead — Sleeper carries
# NFL a week out and MLB playoff dates as soon as the bracket sets — so a ±1-day
# window silently dropped every one of them. Measured 2026-10-06, that was
# 220 mlb + 89 nfl + 68 wnba lines in a single run, all as `unresolved_game`.
# NFL is the clearest case: it plays weekly, so on most weekdays a ±1-day window
# contains no NFL game at all.
#
# Cost: this multiplies schedule calls by ~3. They are small date-scoped
# requests and most return zero events, but SCHED_DAYS_AHEAD is tunable if a
# run gets tight.
SCHED_DAYS_AHEAD=${SCHED_DAYS_AHEAD:-8}

# _sched <ingest_module> [warn_reason]
# With a warn reason, failures are reported but not counted as step failures —
# for sports whose endpoints time out on empty off-season dates. Without one,
# failures are hard (MLB/WNBA: in-season, the spine of the daily slate).
_sched() {
    local mod="$1" warn="${2:-}" i off d
    for i in $(seq -1 "$SCHED_DAYS_AHEAD"); do
        if [ "$i" -lt 0 ]; then off="-$(( -i ))d"; else off="+${i}d"; fi
        d=$(date -v${off} +%Y-%m-%d 2>/dev/null || date -d "${i} days" +%Y-%m-%d)
        if [ -n "$warn" ]; then
            python -m "props.ingest.${mod}" "$d" || echo "WARN: ${mod} failed for ${d} (${warn})"
        else
            python -m "props.ingest.${mod}" "$d"
        fi
    done
}

echo "--- MLB schedule ---"
_sched mlb_schedule

# NBA/NHL go quiet in summer; their schedule endpoints then time out on empty
# future dates. A transient timeout there must not inflate step_failures — a
# real in-season gap still surfaces via ingest_monitor's slate_volume check.
# WARN, don't count. (NBA is ESPN-primary since 2026-11-09 — stats.nba.com
# hard-blocks the runner; nba_api is the fallback.)
echo "--- NBA schedule ---"
_sched nba_schedule "espn / offseason"

echo "--- WNBA schedule ---"
_sched wnba_schedule

echo "--- NHL schedule ---"
_sched nhl_schedule "api-web.nhle.com / offseason"

echo "--- NFL schedule ---"
_sched nfl_schedule "espn / offseason"

# CFB: Aug–Jan, ~60 games a Saturday. Ingested so the sport's data keeps pace
# with the lines Sleeper already posts for it (~800/day in season); the models
# are not registered yet, so this accrues data rather than producing picks.
echo "--- CFB schedule ---"
_sched cfb_schedule "espn / offseason"

# Soccer: 6 club leagues (EPL/La Liga/Bundesliga/Serie A/Ligue 1/MLS) under one
# sport_code — activated 2026-11-09 (saves/fouls/shots models registered). Goes
# quiet during international breaks; empty days are harmless upserts.
echo "--- Soccer schedule ---"
_sched soccer_schedule "espn / int'l break"

# ── 2. Box scores ────────────────────────────────────────────────────────────
# When writing to Railway (remote DB), cap the batch to avoid backfilling years
# of history. The universe is already bounded to the last 5 days
# (get_unprocessed_games since_days=5 ≈ 75 MLB games), so the cap only needs to
# clear a full 5-day window — 30 was too low and left recent finals un-boxscored,
# which made settle void real picks as phantom DNPs. 90 covers the window.
echo "--- Box scores ---"
if [ -n "${RAILWAY_DATABASE_URL:-}" ] && [ "$DATABASE_URL" = "$RAILWAY_DATABASE_URL" ]; then
    python -m props.ingest.mlb_boxscores --limit 90
else
    python -m props.ingest.mlb_boxscores
fi
python -m props.ingest.nba_boxscores
python -m props.ingest.wnba_boxscores
python -m props.ingest.nhl_boxscores
python -m props.ingest.nfl_boxscores
# CFB volume is ~10x NFL's, so cap each run and commit in batches: a backlog
# that outruns the step's time budget keeps whatever it already fetched and the
# next run resumes, instead of rolling the whole thing back.
python -m props.ingest.cfb_boxscores --limit 120 --batch 40 || echo "WARN: cfb_boxscores failed (espn / offseason)"
python -m props.ingest.soccer_boxscores --limit 120 --batch 40 || echo "WARN: soccer_boxscores failed (espn / int'l break)"

# ── 2b. MLB ballpark weather (Open-Meteo, free) ──────────────────────────────
# Wind blowing out drives offense (validated: 65% over-rate vs 43% calm/in).
# Fetches today's games + backfills a few recent days for settled-pick coverage.
echo "--- MLB weather ---"
python -m props.ingest.mlb_weather --since-days 3 || echo "WARN: mlb_weather failed"
python -m props.features.mlb_weather_features --since-days 5 || echo "WARN: mlb_weather_features failed"

# ── 3. Rolling features ──────────────────────────────────────────────────────
# Skip a sport's (expensive) rolling-feature derivation when it's out of season.
# No games in the last 10 days = nothing new to derive, and recomputing a static
# off-season dataset was ~11 min of pure waste (NBA rolling in July). Auto-resumes
# when the sport returns. In-season sports (MLB/WNBA) always run.
has_recent_games() {
    python - "$1" <<'PY'
import sys
from sqlalchemy import text
from props.utils.db import session_scope
with session_scope() as s:
    n = s.execute(text("SELECT COUNT(*) FROM games WHERE sport_code=:s "
                       "AND game_date >= CURRENT_DATE - 10"), {"s": sys.argv[1]}).scalar()
print(1 if n else 0)
PY
}

if [ "$(has_recent_games nba)" = "1" ]; then
    echo "--- NBA rolling features ---"
    python -m props.features.nba_rolling
    python -m props.features.nba_opposing_team
    python -m props.features.nba_home_away
    python -m props.features.nba_back_to_back
    python -m props.features.nba_streak
    python -m props.features.nba_teammate_absence
    python -m props.features.nba_basketball_iq
    python -m props.features.nba_play_types
else
    echo "--- NBA rolling features: skipped (off-season, no games in 10d) ---"
fi

echo "--- WNBA rolling features ---"
python -m props.features.wnba_rolling
python -m props.features.wnba_basketball_iq

if [ "$(has_recent_games nhl)" = "1" ]; then
    echo "--- NHL rolling features ---"
    python -m props.features.nhl_rolling
    python -m props.features.nhl_advanced_stats
else
    echo "--- NHL rolling features: skipped (off-season, no games in 10d) ---"
fi

if [ "$(has_recent_games cfb)" = "1" ]; then
    echo "--- CFB rolling features ---"
    python -m props.features.cfb_rolling || echo "WARN: cfb_rolling failed"
else
    echo "--- CFB rolling features: skipped (off-season, no games in 10d) ---"
fi

if [ "$(has_recent_games nfl)" = "1" ]; then
    echo "--- NFL rolling features ---"
    python -m props.features.nfl_rolling
else
    echo "--- NFL rolling features: skipped (off-season, no games in 10d) ---"
fi

if [ "$(has_recent_games soccer)" = "1" ]; then
    echo "--- Soccer rolling features ---"
    python -m props.features.soccer_rolling || echo "WARN: soccer_rolling failed"
else
    echo "--- Soccer rolling features: skipped (break/off-season, no games in 10d) ---"
fi

echo "--- MLB rolling features ---"
python -m props.features.mlb_rolling
python -m props.features.mlb_opposing_pitcher
python -m props.features.mlb_batter_sos     # opponent-adjusted (needs opposing_pitcher first)
python -m props.features.mlb_opposing_lineup
python -m props.features.mlb_batter_vs_pitcher
python -m props.features.mlb_advanced_stats

# ── 3d. WNBA game-winner predictions (dashboard "Game Predictions" tab) ───────
# NBA persists its own game context inside log_picks/predict_today; WNBA uses the
# same basketball winner model but had no caller, so its games showed "no games".
# Cheap (a few games); no-ops off-season when there are no WNBA games.
echo "--- WNBA game predictions ---"
python -m props.picks.predict_game --sport wnba --date "$TODAY" || echo "WARN: wnba game predictions failed"

# ── 4. Live data refreshes ───────────────────────────────────────────────────
# PrizePicks blocks datacenter IPs, so the scrape only runs here when a
# residential proxy is configured (PRIZEPICKS_PROXY) — then the pipeline is
# fully self-contained on GitHub Actions. Without a proxy this is skipped and
# the Mac cron (scripts/scrape_lines.sh) owns scraping; ingest_monitor flags
# stale lines if the Mac is asleep. Injuries use ESPN (datacenter-friendly).
# Line ingest for the ACTIVE book (LINE_FEED: sleeper by default now / prizepicks).
# The dispatcher runs the right feed — Sleeper is an open API (no proxy); the PP
# path uses PRIZEPICKS_PROXY internally when set. log_picks' freshness guard skips
# pick-gen if this leaves lines stale, so a failed ingest can't pollute the ledger.
echo "--- Line ingest (active book) ---"
python -m props.ingest.line_feed || echo "WARN: line ingest failed"
echo "--- Injuries ---"
python -m props.ingest.injuries

# Kalshi reference snapshot — sharp, executable per-prop market probabilities.
# Measurement feed ONLY (no picks come from it; see props.ingest.kalshi_lines).
# Kalshi books populate on game day, so weekday runs mostly capture NBA/NHL and
# the Sunday run catches whatever NFL hasn't kicked off yet. Consumers gate on
# snapshot_at < games.game_datetime (the market_odds 22:00-UTC leak lesson).
echo "--- Kalshi reference snapshot ---"
python -m props.ingest.kalshi_lines

# ── 5. Settle previous picks ─────────────────────────────────────────────────
echo "--- Settle yesterday's picks ---"
python -m props.picks.settle_picks

# ── 6. Generate + log today's picks ─────────────────────────────────────────
# log_picks runs predict internally (which also persists game predictions to
# games.context) and retries on transient connection drops, so we DON'T run a
# separate predict_today pass — that just doubled the load on the small Railway
# instance and the drop risk (E10).
echo "--- Generate and log today's picks ---"
# Retry once on a transient failure (the small Railway instance occasionally drops
# the connection mid-write under load). Picks + predictions are idempotent
# (ON CONFLICT), so a clean re-run reliably completes (E10) without duplicating.
python -m props.picks.log_picks --date "$TODAY" || {
    echo "log_picks failed — retrying once in 20s (transient DB drop?)"
    sleep 20
    # A genuine double-failure is a REAL failure (pick-gen produced nothing) — the
    # ERR trap can't see it because `||` handles it here, so count it explicitly.
    # Otherwise the heartbeat reports "picks=0, step_failures=0", which reads as an
    # empty slate rather than the crash it is (07-19: transient Railway DB window).
    python -m props.picks.log_picks --date "$TODAY" || {
        echo "WARN: log_picks failed twice"
        FAILURES=$((FAILURES + 1))
    }
}

echo "--- Confirm MLB starters (morning check) ---"
python -m props.picks.confirm_starters --date "$TODAY" || true

# ── 6b. Score the FULL prop universe ─────────────────────────────────────────
# log_picks above only persists the high-edge subset, so the dashboard's "Build
# your own parlay" can only offer those ~28 picks. This scores EVERY player with
# a fresh PrizePicks standard line on a modeled stat (recommended or not) and
# upserts the full set into scored_props, giving the dashboard a model EV for any
# player. Reuses predict_today's scoring/calibration; runs after the lines scrape
# (§4) and after picks are generated (§6) so it sees the same fresh-line board.
# score_universe (the full-universe model EV powering the dashboard's "build your
# own parlay") is the ~28-min hog — I/O-bound per-player queries to the remote DB.
# Run it EVERY OTHER DAY (even day-of-year) to stay under the GitHub Actions
# minutes budget. Only this secondary full-universe view goes ≤1 day stale on skip
# days; the recommended picks (log_picks above) are generated daily regardless.
# 10# forces base-10 so a zero-padded day-of-year (e.g. 007) isn't read as octal.
case "$(printf '%s' "${LINES_PAUSED:-}" | tr '[:upper:]' '[:lower:]')" in
  1|true|yes)
    echo "--- Score full prop universe: skipped (lines paused — no fresh lines, saves the ~28min hog) ---" ;;
  *)
    if [ $(( 10#$(date +%j) % 2 )) -eq 0 ]; then
        echo "--- Score full prop universe ---"
        python -m props.picks.score_universe --date "$TODAY" || echo "WARN: score_universe failed"
    else
        echo "--- Score full prop universe: skipped (every-other-day; scored_props kept from last run) ---"
    fi ;;
esac

# ── 7. Second settle pass ────────────────────────────────────────────────────
echo "--- Second settle pass ---"
python -m props.picks.settle_picks

# ── 7a. Self-heal: auto-clear any stuck picks (cloud, no human needed) ───────
# If a transient step failure stranded picks on already-final/past games, this
# re-attempts box scores + settle so the system fixes itself unattended.
echo "--- Self-heal ---"
python -m props.maintenance.self_heal || true

# ── 7b. Closing line value (capture the close for started games) ─────────────
echo "--- Compute CLV ---"
python -m props.picks.compute_clv || true

# ── 7c. Nightly scorecard to Discord (last night's results) ──────────────────
echo "--- Discord scorecard ---"
python -m props.picks.scorecard || true

# ── 7d. Daily feature-ideas digest (something to build today) ────────────────
echo "--- Feature ideas ---"
python -m props.maintenance.feature_ideas || true

# ── 7e2. Soft-line finder (PrizePicks vs sharp market) ───────────────────────
# Surfaces PrizePicks lines the sharp market prices as +EV, independent of the
# model. Needs the odds key (live sharp odds, ~20 credits). Posts a Discord
# digest + persists to soft_lines for the dashboard.
if [ -n "${ODDS_API_KEY:-}" ]; then
    echo "--- Soft-line finder ---"
    python -m props.picks.soft_lines || true
fi

# ── 7e2b. Market-arbitrage finder (Sleeper vs sharp market) ──────────────────
# Sleeper hits/TB lines where the sharp market's true prob × Sleeper's posted
# payout > 1 — a model-INDEPENDENT +EV edge. Sharp prob is the LIVE (pre-game)
# DK/FD consensus, so it's leak-free; the finder self-guards to upcoming games only.
# DEMOTED (2026-07): the lane is confirmed LOSING (−15.5%, CI fully below 0 at n=89),
# so it no longer posts "take these" picks to Discord (--no-post) — advertising picks
# from a proven-losing lane would be dishonest. It still runs + persists silently so
# the forward ROI stays visible on the dashboard arb panel AND the SHARP_FEED A/B
# baseline keeps accruing (a paid feed can be compared against it later).
if [ -n "${ODDS_API_KEY:-}" ]; then
    echo "--- Sleeper arbitrage finder (silent · A/B baseline) ---"
    python -m props.picks.sleeper_arb --no-post || true
fi

# ── 7e2c. NFL correlated-parlay probe (weekly, in-season) ────────────────────
# QB+own-WR passing/receiving stacks are MECHANICALLY correlated; if the lift
# clears Sleeper's 2-pick vig, the stack is +EV without beating any single price
# (the one honest profitability shot left — MLB same-team corr was too small).
# Self-gates on sample size; runs Mondays during NFL season and posts when real.
if [ "$(has_recent_games nfl)" = "1" ] && [ "$(date +%u)" = "1" ]; then
    echo "--- NFL QB+WR correlation probe ---"
    python -m props.models.nfl_corr_probe --post || true
fi

# ── 7e2d. NFL QB+own-WR stack logger — CLOSED 2026-11-20, step removed ──────
# The in-app check settled it: Sleeper REPRICES the correlated combo (observed
# 2.57x vs the 3.19x leg product), implying a joint of 38.9% vs our measured
# 38.1% — the book prices the correlation to within ~2% vig of our own number.
# EV at the real offer: 0.381 × 2.57 − 1 ≈ −2%. The +14.4% existed only at a
# payout nobody is offered. Logger kept for the record (props.picks.nfl_stacks
# --roi); the 101 logged stacks stay graded at their (overstated) stored payouts.

# ── 7e2d. Promo / odds-boost digest + reminder ───────────────────────────────
# Odds boosts are the one STRUCTURAL +EV lane (the book deliberately overpays to
# acquire/retain). Boosts are entered by hand (props.picks.boost_ev --add-many);
# this posts today's +EV ones priced vs the sharp market + the accruing realized
# ROI. On days with NO boosts entered it posts a gentle reminder instead (the user
# asked to be nudged — the tracker's only failure mode is forgetting to feed it);
# silence with BOOST_NUDGE=0. No sharp fetch / quota burn on the empty-day path.
if [ -n "${ODDS_API_KEY:-}" ]; then
    python -m props.picks.boost_ev --digest || true
fi

# ── 7e. Daily walk-forward backtest (PrizePicks — FROZEN baseline) ───────────
# The PP recommended-tier walk-forward. PP's scrape is Cloudflare-blocked so this
# is a frozen historical baseline now (no new PP picks); the LIVE number is the
# Sleeper ROI below.
echo "--- Daily backtest (PP frozen baseline) ---"
python -m props.picks.daily_backtest --window 45 || true

# ── 7f. Sleeper ROI digest (the LIVE track record on the active odds book) ────
# Realized ROI of the +EV tier (model_prob*payout>1) on Sleeper — the number that
# actually moves now. Honest per-pick-odds measure, not win-rate vs a flat breakeven.
echo "--- Sleeper ROI digest ---"
python -m props.models.odds_track --digest || true

# ── 8. Weekly model-vs-market backtest (Mondays) ─────────────────────────────
# This one needs the paid odds feed (market_odds); it only has signal while that
# feed is live. Kept weekly + Monday-gated so it doesn't slow the daily run.
if [ "$(date +%u)" = "1" ]; then
    # First top up market_odds for recently-final games (newest first), on a
    # strict per-run BILLED-credit budget (historical endpoints bill ~20×/call,
    # so the cap is measured in real credits, not HTTP calls). Only the handful
    # of new games each week need filling, so 800 credits/sport is ample headroom
    # yet can't dent the 100k plan (worst case 2×800/wk ≈ 6.4k/mo). Keeps the
    # weekly model-vs-market backtest current. Only runs when a key is configured.
    if [ -n "${ODDS_API_KEY:-}" ]; then
        echo "--- Weekly market_odds refresh (budgeted) ---"
        SINCE_21=$(date -v-21d +%Y-%m-%d 2>/dev/null || date -d '21 days ago' +%Y-%m-%d)
        python -m props.ingest.historical_odds --sport nba --since "$SINCE_21" \
               --recent-first --max-requests 800 || true
        python -m props.ingest.historical_odds --sport mlb --since "$SINCE_21" \
               --recent-first --max-requests 800 || true
    fi

    echo "--- Weekly model-vs-market backtest (Monday) ---"
    SINCE_90=$(date -v-90d +%Y-%m-%d 2>/dev/null || date -d '90 days ago' +%Y-%m-%d)
    python -m props.picks.backtest --sport nba --since "$SINCE_90" || true
    python -m props.picks.backtest --sport mlb --since "$SINCE_90" || true
fi

# ── 8a. Retention prune (E2) — keep the volume from refilling ────────────────
echo "--- Retention prune (snapshots > 45d) ---"
python -m props.maintenance.prune --days 45

# ── 8b. Health check + alert (E11) ───────────────────────────────────────────
# Report whether picks actually landed and ping Discord on trouble, so a silent
# outage (DB down, 0 picks, failed steps) surfaces immediately instead of hours
# later.
PICKS_TODAY=$(python - <<'PY'
from props.utils.db import session_scope
from sqlalchemy import text
try:
    with session_scope() as s:
        n = s.execute(text(
            "SELECT COUNT(*) FROM picks pk "
            "WHERE (pk.picked_at AT TIME ZONE 'America/Los_Angeles')::date "
            "      = (NOW() AT TIME ZONE 'America/Los_Angeles')::date")).scalar()
    print(int(n))
except Exception:
    print(-1)
PY
)
# LINES_PAUSED: the scrape source is intentionally off, so 0 picks is EXPECTED —
# a clean 0-pick run is healthy. Only a step FAILURE is worth alerting/lapsing on.
PAUSED=0
case "$(printf '%s' "${LINES_PAUSED:-}" | tr '[:upper:]' '[:lower:]')" in 1|true|yes) PAUSED=1;; esac
echo "Health: picks_today=$PICKS_TODAY  step_failures=$FAILURES  lines_paused=$PAUSED"
# Alert on real trouble only: a step failure always; 0 picks only when NOT paused.
if [ -n "${DISCORD_WEBHOOK_URL:-}" ] && { [ "$FAILURES" -gt 0 ] || { [ "$PAUSED" -eq 0 ] && [ "${PICKS_TODAY:-0}" -le 0 ]; }; }; then
    MSG="⚠️ prop-edge daily $TODAY — picks=$PICKS_TODAY, step_failures=$FAILURES. Check logs/daily_$TODAY.log"
    curl -s -m 10 -H "Content-Type: application/json" \
         -d "{\"content\": \"$MSG\"}" "$DISCORD_WEBHOOK_URL" >/dev/null 2>&1 || true
fi

# ── 8c. Cost / usage snapshot ────────────────────────────────────────────────
# Odds API credits, scrape volume, pipeline freshness, DB growth — logged so a
# blow-up (quota draining, DB ballooning) is visible in the run log.
echo "--- Usage snapshot ---"
python -m props.ops.usage || true

# ── 8d. Consolidated health digest ───────────────────────────────────────────
# Runs ALL the monitors (ingest health, data-accuracy audit, feature drift,
# dashboard perf/uptime) and sends ONE grouped Discord digest instead of four
# separate pings — the alert-fatigue lesson (the outage alerts fired but went
# unseen amid the noise). Each monitor stays runnable standalone on demand.
echo "--- Daily digest (ingest + data + features + dashboard) ---"
python -m props.ops.digest || true

# ── 9. Rotate old logs (keep 30 days) ────────────────────────────────────────
find "$LOG_DIR" -name "daily_*.log" -mtime +30 -delete 2>/dev/null || true

# ── 10. Dead-man's-switch heartbeat (P1.9) ───────────────────────────────────
# Ping a healthchecks.io-style URL ONLY on a genuinely clean run — no failed
# steps AND picks actually landed (same "healthy" definition as the Discord
# alert above, inverted). If a run silently stops firing (cron/Actions broke, DB
# down, host asleep), the ping stops and the monitor pages us. Opt-in: skipped
# unless HEALTHCHECK_PING_URL is set. Never fails the run (|| true).
# Healthy = no failed steps AND (picks landed OR lines are intentionally paused).
# Without the paused clause a paused run would ping 0 picks -> lapse -> false page.
if [ -n "${HEALTHCHECK_PING_URL:-}" ]; then
    if [ "$FAILURES" -eq 0 ] && { [ "${PICKS_TODAY:-0}" -gt 0 ] || [ "$PAUSED" -eq 1 ]; }; then
        echo "Heartbeat: pinging dead-man's-switch (healthy run)"
        curl -fsS -m 10 "$HEALTHCHECK_PING_URL" >/dev/null 2>&1 || true
    else
        echo "Heartbeat: skipped (step_failures=$FAILURES, picks_today=${PICKS_TODAY:-0}, paused=$PAUSED) — letting the switch lapse to alert"
    fi
fi

echo ""
echo "======================================================"
echo "  Done: $(date)"
echo "  Dashboard: streamlit run ui/dashboard.py"
echo "======================================================"
