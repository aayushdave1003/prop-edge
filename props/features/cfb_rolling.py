"""Rolling features for CFB player-games (sport_code='cfb'). Identical to
nfl_rolling — college football has the same passing/rushing/receiving stats."""
import os
from datetime import datetime
import pandas as pd
from sqlalchemy import text
from props.utils.db import engine, session_scope
from props.utils.logging import log, configure_logging
from props.features.derived_writer import (write_derived, feat_dict,
                                           DEFAULT_RECENT_DAYS)
from props.features.nfl_rolling import ROLL_STATS, compute_rolling_for_player


def load_player_games(active_days: int | None = None) -> pd.DataFrame:
    """Load CFB player-games for the rolling compute.

    With ``active_days``, load only players who have a game inside the write
    window — but each such player's FULL history, since a window row's rolling
    and expanding features need every prior game. Output for written rows is
    identical to the full load; players who would have nothing written are
    never computed (the old shape recomputed all ~32k rows to write a 21-day
    window, and grew with every season).
    """
    log.info("loading_cfb_player_games", active_days=active_days)
    active_filter = ""
    params: dict = {}
    if active_days is not None:
        active_filter = """
          AND pg.player_id IN (
              SELECT DISTINCT pg2.player_id
              FROM player_games pg2 JOIN games g2 USING (game_id)
              WHERE g2.sport_code = 'cfb'
                AND g2.game_date >= CURRENT_DATE - :active_days
          )"""
        params["active_days"] = active_days
    df = pd.read_sql(text(f"""
        SELECT pg.player_game_id, pg.player_id, pg.game_id, g.game_date, g.season, pg.stats
        FROM player_games pg JOIN games g USING (game_id)
        WHERE g.sport_code = 'cfb'{active_filter}
        ORDER BY pg.player_id, g.game_date, pg.player_game_id
    """), engine, params=params or None)
    df["game_date"] = pd.to_datetime(df["game_date"])
    log.info("loaded", n=len(df))
    return df


def explode_stats(df: pd.DataFrame) -> pd.DataFrame:
    stats = pd.json_normalize(df["stats"])
    out = df.drop(columns=["stats"]).reset_index(drop=True)
    for col in ROLL_STATS:
        out[col] = pd.to_numeric(stats.get(col, 0), errors="coerce").fillna(0)
    return out


def run(recent_days: int | None = None):
    """Compute CFB rolling features.

    `recent_days` bounds what is WRITTEN (the compute always covers all history,
    since a rolling window needs it). The default mirrors every other sport:
    only the last few weeks are rewritten, because settled rolling features are
    stable once computed.

    A sport joining mid-season needs more than that — CFB's 2026 season was
    never ingested, so its whole year needed deriving at once. Passing
    `--days 70` writes exactly that span, which is the honest alternative to
    DERIVED_BACKFILL_ALL: that flag rewrites all 32k rows including three
    already-derived seasons, and the prod guard refuses it for good reason (a
    full rewrite floods WAL and once filled the Railway volume).
    """
    configure_logging()
    started = datetime.now()
    with session_scope() as session:
        run_id = session.execute(text("""
            INSERT INTO ingestion_runs (source, started_at, status)
            VALUES ('cfb_rolling', :s, 'running') RETURNING run_id
        """), {"s": started}).scalar()
    # Compute scope mirrors the write scope: the writer keeps rows from the
    # last `recent_days` (DEFAULT_RECENT_DAYS when unset), so only players
    # active in that window need computing. DERIVED_BACKFILL_ALL forces the
    # writer to a full rewrite, so it forces a full compute here too.
    active_days = None if os.getenv("DERIVED_BACKFILL_ALL") else \
        (recent_days if recent_days is not None else DEFAULT_RECENT_DAYS)
    df = load_player_games(active_days=active_days)
    if df.empty:
        log.info("no_cfb_games_yet")
        return
    df = explode_stats(df)
    out = pd.concat([compute_rolling_for_player(grp) for _, grp in df.groupby("player_id", group_keys=False)],
                    ignore_index=True)
    log.info("rolling_features_computed", rows=len(out), features=len(out.columns) - 1)
    cols = [c for c in out.columns if c != "player_game_id"]
    write_kwargs = {} if recent_days is None else {"recent_days": recent_days}
    write_derived([(int(r["player_game_id"]), feat_dict(r, cols)) for _, r in out.iterrows()],
                  mode="replace", label="cfb_rolling", **write_kwargs)
    with session_scope() as session:
        session.execute(text("UPDATE ingestion_runs SET completed_at=NOW(), rows_inserted=:n, status='success' WHERE run_id=:rid"),
                        {"n": len(out), "rid": run_id})
    log.info("cfb_rolling_complete", updated=len(out))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--days", type=int, default=None,
                    help="write rows from the last N days (default: the shared 21d window)")
    run(recent_days=ap.parse_args().days)
