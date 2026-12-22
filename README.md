# prop-edge

A self-running ML pipeline that predicts player-prop outcomes across major US sports, prices them against PrizePicks lines, and **runs, settles, monitors, and self-corrects entirely on its own**.

An **actively-developed** research project — the model has no standalone edge, so the current focus is **model-independent** profitability lanes (correlated parlays — the correlation is real but Sleeper reprices it, closed there 2026-11-20, exchange variant under assessment; odds-boost EV — awaiting first entries; market-arbitrage — closed after losing forward), each graded forward and reported straight whether it wins or loses. Paper-tracking only. Not financial advice, not a betting product — it never places a bet or touches an account.

📊 Live board: **[prop-edge-board.up.railway.app](https://prop-edge-board.up.railway.app)**

---

## What it does

Every morning, for MLB, NBA, WNBA, NHL, NFL, CFB, and club soccer (6 leagues), the cloud pipeline:

1. **Ingests** fresh prop lines through a pluggable [`LineFeed`](props/ingest/line_feed.py) seam (currently Sleeper's open API; PrizePicks via residential proxy when reachable), plus schedules, box scores, injuries, and probable starters
2. **Builds** 110–137 lookahead-safe features per player-game (rolling form, matchup quality, platoon splits, basketball IQ, opponent defense, rest, park factors, …)
3. **Predicts** expected outcomes with LightGBM Poisson models (binary classifiers for sparse targets like home runs) and converts to over/under probabilities via the Poisson CDF
4. **Logs picks** with model edge, suppressing injured/out players, bench/DNP risks, and stale games at the source
5. **Settles** the prior night against final box scores (NBA box scores come via ESPN so they settle on cloud IPs where `nba_api` is blocked)
6. **Self-heals** anything stranded, **auto-tunes** its own confidence cutoffs from the latest results, and **reports** to Discord — a scorecard, cold-streak alerts, and a daily feature-ideas digest

No laptop required. It runs on GitHub Actions 24/7 and reaches out only when it genuinely needs a human (a paid API to top up, an upstream API that broke) — never as a silent failure.

---

## Results

**Live source: Sleeper (odds book).** PrizePicks Cloudflare-walled its public endpoint (2026-07), so the pipeline switched to Sleeper's open API via the [`LineFeed`](props/ingest/line_feed.py) seam. Sleeper posts real **per-pick odds**, so the model is now tracked by **realized ROI** — a pick is +EV iff `calibrated_prob × payout > 1`. The probability is Platt-calibrated before the EV test (raw model confidence runs ~12pts over-confident, which otherwise manufactures phantom edges that lose money), and the metric is money made per unit at the price the book actually offered (leak-free — the odds define the bar, no confidence cutoff to fit). That track record is now in — and it's negative. As of **2026-11-09** the calibrated +EV tier has settled **n = 8,099** at **−8.5% realized ROI** [−10.5%, −6.5%] (hit 50.2% @ avg 1.83×): the CI is entirely below zero, so the model lane is a measured loser, not a pending question. See [`props/models/odds_track.py`](props/models/odds_track.py).

**Why "accuracy" is the wrong scoreboard here** — all settled Sleeper picks (forward-only, valid-line, played; prod, 2026-11-09):

| | n | win rate | avg payout | ROI at stored payout |
|---|---|---|---|---|
| **All sports** | 31,416 | 59.9% | 1.56× | **−8.7%** |
| MLB | 21,844 | 61.8% | 1.51× | −9.1% |
| NBA | 3,612 | 53.4% | 1.77× | −6.1% |
| WNBA | 2,724 | 52.3% | 1.77× | −8.0% |
| NHL | 1,662 | 68.5% | 1.35× | −9.0% |
| CFB | 793 | 49.2% | 1.76× | −13.5% |
| NFL | 781 | 53.0% | 1.77× | −6.9% |

NHL is the cleanest illustration: a 68.5% win rate *sounds* elite, but those picks pay 1.35× on average, where breakeven is 74% — so it loses 9%. Every sport clusters at −6% to −13%, roughly the book's vig, exactly what the [resolution audit](props/models/resolution_audit.py)'s within-market AUC ≈ 0.50 predicts: the model "wins" high-base-rate outcomes the book has already priced. Win rate is a mirage; ROI at the offered price is the metric.

**Active focus: model-independent profitability lanes.** The model itself has no discriminative edge (Brier resolution ≈ 0), so the edge research is model-*independent* — and every lane is graded forward with the same honesty gate, reported straight whether it wins or loses:

- **Odds boosts** — [`boost_ev`](props/picks/boost_ev.py). The one *structural* +EV lane: a sportsbook "boost" is **deliberately** priced +EV (the book eats margin to acquire/retain you), so a boost is worth taking iff `sharp_prob × boosted_payout > 1`. Each entered boost is priced against the same sharp reference and graded forward against results — so the tool earns a realized track record instead of asserting an edge. (Ledger empty as of 2026-11-09 — no boosts entered yet, so this lane has no record either way.)
- **Market arbitrage** — [`sleeper_arb`](props/picks/sleeper_arb.py) flags Sleeper lines the **sharp** market (DK/FD no-vig consensus) prices as +EV, with the sharp read captured **pre-game** so it's leak-free. A clean backtest (odds re-snapshotted at each game's start−2h, after catching a day-game leak that inflated a naive first pass) showed +6.9% — but the **live forward LOST and the lane was closed at n = 81 (−17.8%)**, reported honestly. Silent tracking has continued since: as of 2026-11-09 it stands at **n = 721, −9.6% ROI [−14.8%, −4.5%], hit 62.0%** — a high win rate at payouts too small to carry it, verdict unchanged. A pluggable [`SHARP_FEED`](props/ingest/sharp_feed.py) seam can A/B a *paid* sharp reference (OddsJam/Unabated/Pinnacle) against the free default — the one experiment that targets *why* it lost.
- **Correlated parlays** — pick'em books price legs independently, so positively-correlated legs are +EV without beating any single price. MLB same-team lift (~3–4%) is too small vs the ~9% two-pick vig. **NFL QB+own-WR correlation is real and big**: the [probe](props/models/nfl_corr_probe.py) (n = 312 settled stacks) measures joint over·over at **0.381 vs 0.297 if independent** (lift 1.29×) — worth +14.4% at a 3.0× payout. A stack logger ([`nfl_stacks`](props/picks/nfl_stacks.py)) logged every available pair pre-game at the product of Sleeper's posted per-leg multipliers (3.10–3.24×) across six slates — then the in-app check (2026-11-20) settled the one flagged assumption, against the lane: **Sleeper reprices the combo** — an observed 2-pick offered **2.57×** against a 3.19× leg product, implying a joint of 38.9%, within ~2% vig of our measured 38.1%. The book already prices this exact correlation; EV at the real offer is ≈ −2%. **Closed on Sleeper**, logger retired, the 101 logged stacks kept as the record. The last thread — **Kalshi** (an exchange) spot-checked at ~3.13×, seemingly the full product — died on inspection (2026-11-23, via their API + a live quote): executed Kalshi parlays do trade at ≈ the product of leg prices *for uncorrelated legs* (median 1.01–1.03× product, n = 50 real fills), but a same-team QB+WR combo was quoted at **1.655× payout vs a 1.889× leg product** — their market maker prices the stack at our measured correlation (ρ ≈ 0.50 fits the probe's n = 312 joint exactly) **plus ~3% vig** — offered 0.604 vs fair-correlated 0.588 vs independent 0.529; EV ≈ **−3%**. The earlier "full product" read was a cross-book artifact (Kalshi's combo compared against *Sleeper's* leg prices). **Verdict, final: the QB+WR correlation is real, we measured it correctly, and every venue we can reach prices it more accurately than its headline parlay odds suggest. Lane closed everywhere; the edge never existed at an offered price.**

The through-line: no *modeling* edge survives contact with a forward test — the numbers only shrink, never grow. The structural lanes fare differently by venue: the QB+WR correlation is real, but Sleeper prices it away almost exactly, so the open questions are boosts (the book's deliberate margin give-back, still unfed) and whether an exchange that prices parlays as leg products actually exists at size.

### NFL — first live season (2026)

NFL went live on **2026-09-09**, the first new sport to reach production since the Sleeper switch.

| | Sample | Record |
|---|--------|--------|
| NFL picks, all markets (as of 2026-11-09) | n = 781 settled | **414–367 · 53.0%** · −6.9% ROI @ avg 1.77× |

Markets modeled: `receptions`, `receiving_yards`, `rushing_yards` (`passing_yards` was dropped at −6.23% OOS;
its *lines* are ingested again since 2026-11-09 — model-less by design — as the QB leg of the stack lane above).
Read this as **confirmation the harness is honest, not as a result**: 53.0% at 1.77× (breakeven ≈ 56.5%) is exactly what the
[resolution audit](props/models/resolution_audit.py) predicts for a model with no within-market discrimination, and it landed there on a sport
whose models were trained and shipped *after* that audit — i.e. the no-edge finding generalizes out of sample.
These models run on raw Poisson (no calibrator yet; the tail is still too sparse to fit one).

### PrizePicks — frozen history (audited)

The source below is Cloudflare-blocked, so this is a frozen baseline, not a live metric.

| | Sample | Win rate |
|---|--------|----------|
| **Recommended tier** (forward-only, valid-line, played) | n = 167 | **47.3%** · 95% CI [39.9%, 54.9%] |
| All logged picks (same gates) | 1,165W – 1,229L | 48.7% |

The **recommended tier** is the slate the system actually surfaces — picks clearing a per-category confidence cutoff auto-derived from settled history. It's measured **forward-only** (picks logged after game start are excluded), **valid-line-only** (picks with no prop line — nothing to be right or wrong about — are dropped), and **played-only** (a player who didn't suit up is a void PrizePicks refunds, not a win/loss), with each cutoff selected **point-in-time** (it sees only picks that settled *before* the pick it judges) — so it's the honest, rigorously-measured number, not an inflated one. This PrizePicks tier is a **frozen baseline** (its source is Cloudflare-blocked); the live edge research has since moved to per-pick odds and the **market-arbitrage layer** above.

An earlier "72.1%" headline was an in-sample measurement artifact: the cutoff had been selected on the same outcomes it was then scored against. The full trail — 72.0% → 56.4% → 50.3% → ~47%, as lookahead, no-line, and DNP picks were removed — is reproduced in [`props/models/mirage_analysis_mlb_hits_under.py`](props/models/mirage_analysis_mlb_hits_under.py).

---

## Autonomous operations

The thing that makes prop-edge unusual isn't the models — it's that the whole system **operates itself**:

- **Cloud-native** — the full pipeline runs on **GitHub Actions** against a Railway Postgres DB. An external pinger triggers the runs at exact UTC times, with gated in-repo crons as backstop — GitHub's own scheduler drifts hours and once skipped a full day (`docs/SCHEDULING.md`); the line scrape runs through a residential proxy because PrizePicks blocks datacenter IPs.
- **Self-healing** — if a transient failure strands picks on already-final games, an end-of-run step re-attempts box scores + settlement until they clear, and the settle path auto-voids truly-unrecoverable orphans. It pings Discord only when it actually fixes something.
- **Self-tuning** — per-category cutoffs (per sport, and per sport×stat where there's data) are recomputed from the live DB as picks settle: a stat that drifts below breakeven is **auto-suppressed**, and lifts itself once it proves out again. No manual retuning.
- **Self-monitoring** — an ingest monitor checks line freshness, slate volume, box-score coverage, and the injury feed, and alerts on anomalies before they zero out a slate.
- **Self-reporting** — a nightly **scorecard** (recommended-tier W/L vs breakeven, by sport, 7-day rolling, **top-5-picks daily accuracy**, cold-streak alert), a **closing-line-value** tracker, a **daily walk-forward backtest** (replays the recommended-tier strategy over a rolling window of settled picks — win rate vs breakeven + trend, model calibration/Brier + drift, and a counterfactual cutoff sweep that audits the auto-tuner), and a **daily feature-ideas digest** that surfaces data-driven opportunities to build next.

---

## Models (37 active)

Poisson regression per stat (binary classifier for home runs). Combo stats (NBA/WNBA PRA·P+R·P+A·R+A, MLB hits+runs+RBIs) are **direct summed-target models** — they beat summing component lambdas. Isotonic calibration on top, recalibrated on full regular-season data and excluding playoffs (a different distribution).

| Sport | Models |
|-------|--------|
| **MLB** | pitcher strikeouts, **batter strikeouts**, hits, RBIs, total bases, home runs, **hits+runs+RBIs**, **earned runs allowed**, **hits allowed** |
| **NBA** | points, rebounds, assists, threes, **+ 4 combos (PRA, P+R, P+A, R+A)**, winner model |
| **WNBA** | points, rebounds, assists, **+ 4 combos** |
| **NHL** | goals, assists, saves |
| **NFL** | receptions, receiving yards, rushing yards |
| **CFB** | receptions, receiving yards, rushing yards, passing yards |
| **Soccer** | keeper saves, fouls, shots — across EPL · La Liga · Bundesliga · Serie A · Ligue 1 · MLS (Sleeper only posts a `shots` market; picked via a dedicated morning-UTC window since 2026-11-30 — see ROADMAP §4) |

New markets earn their slot only if they beat a season-average baseline out-of-sample — pitcher ER/hits-allowed (+8% / +18% MAE) and the combos shipped; low-frequency batter events (runs, walks, doubles, steals, singles) were assessed and **dropped** as un-modelable noise. NBA/MLB also have game-winner models; NHL/WNBA winner models become trainable as history accrues.

---

## Data

| Sport | Player-games | Derived features |
|-------|-------------|------------------|
| MLB   | 228,000+ | 137 |
| NBA   | 36,000+  | 120 |
| WNBA  | 9,700+   | 135 |
| NHL   | 58,000+  | 114 |
| Soccer | 127,000+ | 26 |

The PrizePicks scraper covers 40+ stat types across all four sports.

---

## Feature engineering

**MLB (137)** — rolling form (5/10/20/season) for all batting & pitching stats · opposing-pitcher quality (ERA, K/9, H/9, BB/9, HR/9) · batter-vs-pitcher history · platoon splits · opposing-lineup quality · park factors · **ballpark weather** (temp/wind, with a park-orientation wind-out component — wind blowing out hit 65% overs vs 43% calm/in) · advanced metrics (BABIP, ISO, K%, BB%, hard-contact) · rest.

**NBA (120)** — rolling box-score form · basketball IQ (usage, spacing, foul-drawing, paint scoring, AST/PTS, pts/FGA) · play-type distribution (iso/PnR/spot-up) · opponent positional defense (pace-adjusted) · teammate-absence usage bump · home/away & back-to-back splits · playoff/series context · market over-prob.

**WNBA (135)** — the NBA feature set adapted: rolling stats, basketball IQ, opponent positional defense, career-vs-opponent, close-game rate.

**NHL (114)** — rolling form for goals/assists/points/shots/hits/blocks/PP stats · goalie features (save% trends, shots against, workload, GAA) · special teams · faceoffs · rest.

---

## Quality controls

- **Lookahead discipline** — every rolling feature uses `shift(1)` before aggregating; a regression test fails if a `shift(1)` is ever dropped. Time-based train/test splits, never random.
- **Per-category cutoffs** — recommended picks must clear a cutoff auto-derived (Wilson lower bound vs breakeven) per sport/stat; confidently-losing buckets are auto-suppressed.
- **Injury suppression** — picks aren't logged for players currently Out / Doubtful / IL.
- **Availability / projected minutes** — a recency-weighted minutes projection (last-5 > last-10 > last-20) drops likely-DNP basketball picks and minutes that are collapsing out of the rotation, without over-suppressing returnees (a teammate-out bump keeps bench players who'll absorb minutes). Plus scratched-pitcher voids. All suppression rules live in one documented module.
- **Stale-game & orphan handling** — never logs picks for already-played games; settlement auto-voids picks whose line was pruned or whose game never went final.
- **Correlation-aware parlays** — the suggested slate never stacks two legs from the same game in the same direction (the cluster that busts together).
- **Model/market blend** — the stored probability is a per-sport blend of the model and the no-vig market (`w·model + (1−w)·market`), with weights self-tuned from settled results: **NBA leans on the market** (deep, efficient) and **MLB leans on the model** (softer market). The market line is a **median no-vig consensus across 6 books** (DK, FD, BetMGM, Caesars, BetRivers, BetOnline) — robust to any one book shading, and ~70% more props get a true line than DK+FD alone. It only blends against a real line — never a neutral prior. Cut the daily Brier 0.245→0.235.
- **Calibration** — isotonic per model, refit on regular-season data, plus a self-tuning **Platt recalibration** learned from settled paper results that corrects residual over-confidence; it sizes Kelly and the shown confidence on the corrected probability. Closing-line-value tracked as the long-run edge signal.

---

## Architecture

```
Data sources:  PrizePicks (via residential proxy) · MLB Stats API · ESPN · nba_api
        │
   Ingest:  schedules · box scores (NBA→ESPN on cloud) · injuries · prop lines
        │
  Features:  rolling form · matchup quality · advanced IQ  (110–137 / player-game)
        │
   Models:  37 LightGBM (Poisson + binary) + isotonic calibration + winner models
        │
    Picks:  per-category edge cutoffs · injury/bench/stale filters · dedup · logging
        │
  Operate:  settle · self-heal · auto-tune cutoffs · monitor · scorecard · alerts
        │
   Output:  PostgreSQL · Streamlit dashboard · Discord
```

### Deployment
- **GitHub Actions** runs the full pipeline (`scripts/daily.sh`) + intraday refreshes against the Railway DB — DST-safe, retry-resilient, self-healing.
- **Railway** hosts PostgreSQL + the Streamlit dashboard (Docker build, auto-deploys on push to `main`).
- The PrizePicks scrape routes through a residential proxy (`PRIZEPICKS_PROXY`); a local Mac cron is an optional backup, not a dependency.
- Schema changes go through a tracked migration runner (`props/maintenance/migrate.py`).
- **Q&A agent** (`props/agent/`, deps in `requirements-agent.txt`): a LangGraph ReAct agent over three read-only DB tools (player stats, pick ledger, model accuracy) on Claude Opus 5.5, every run traced to Langfuse with a 20-question LLM-judged eval (`python -m props.agent.eval`). First baseline 2026-12-22: quality 0.75 mean (14/20 ≥ 0.7), latency median 6.5s / p90 12.9s.

---

## Dashboard

PrizePicks-style cards: player photo + team logo, line/direction/confidence, **per-pick "why"** (form + market edge + line movement), form dots, Kelly sizing, injury-status badge, line-movement signal, live in-game tracker, combo cards. Every pick is shown, with the **recommended** ones (clearing their category cutoff) **⭐ starred** and sorted first. A **🔄 Refresh picks** button re-reads the DB on demand so a slate logged after you opened the page (NBA/WNBA picks often land after MLB) shows up without waiting on the cache.

Performance tab: win rate vs the 57.7% breakeven, recommended-tier proof, **active confidence cutoffs**, **closing line value** (incl. **sharp-market CLV** vs the multi-book no-vig close), **ROI by parlay size**, paper P&L, **daily walk-forward backtest** (rec-tier win-rate trend, Brier, and cutoff-fit findings), calibration, win rate by stat × direction.

A **💰 Soft Lines** tab ranks tonight's PrizePicks props the sharp market prices as +EV — independent of the model. It recovers the sharp book's implied projection (Poisson mean from its no-vig prob) and re-prices it at the PrizePicks line; a side clearing the 57.7% breakeven is a soft line. A **📋 Tail this slate** box exports the recommended picks as copyable text, and the morning slate can also be **emailed** (free SMTP push) alongside the Discord digest.

---

## Quickstart

Prerequisites: Python 3.13+, PostgreSQL 16.

```bash
git clone https://github.com/aayushdave1003/prop-edge.git
cd prop-edge
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
createdb props && psql props < sql/schema.sql
python -m props.maintenance.migrate     # apply schema migrations
```

Run the daily pipeline (everything: ingest → predict → log → settle → self-heal → report):

```bash
bash scripts/daily.sh
```

Run the test suite:

```bash
pytest tests/ -q
```

Key env vars (`.env`): `DATABASE_URL`, `RAILWAY_DATABASE_URL`, `DISCORD_WEBHOOK_URL`, `ODDS_API_KEY`, `PRIZEPICKS_PROXY`.

---

## Roadmap

See **[ROADMAP.md](ROADMAP.md)** for the full, continuously-updated list. The build of the autonomous system is done, and the high-value model work is largely exhausted — new signal features (team defense, times-through-order, pitcher velo, …) have been assessed and shown neutral on the now-saturated models, and the prop-market lane is built out. What's left is data-gated (NHL/WNBA market blend as sharp coverage accrues) or seasonal. The college-basketball lane was revisited at the November 2026 tip-off and **dropped**: even bettable (high-minute / Sleeper-posted) players don't beat their season averages — see [`props/models/cbb_bettable_eval.py`](props/models/cbb_bettable_eval.py).

---

## Tech stack

Python 3.13 · PostgreSQL 16 · LightGBM · scikit-learn · pandas · scipy · SQLAlchemy 2 · Streamlit · structlog · tenacity · nba_api · curl_cffi · pydantic · GitHub Actions · Railway.

---

## A note on intent

prop-edge paper-tracks picks against publicly visible PrizePicks lines. It places no bets, touches no accounts, and offers no advice. It's a research artifact demonstrating end-to-end, self-operating ML on sports data.
