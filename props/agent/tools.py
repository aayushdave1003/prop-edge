"""Read-only DB tools for the prop-edge Q&A agent.

Each tool returns compact JSON. All SQL is parameterized SELECTs — the agent
never writes, and never composes raw SQL from model output.
"""
import json
import unicodedata

from langchain_core.tools import tool
from sqlalchemy import text

from props.utils.db import engine

SPORTS = ("nba", "mlb", "wnba", "nhl", "nfl", "cfb", "soccer")
_MAX_LAST_N = 20
_MAX_PICK_ROWS = 50


def _norm(s: str) -> str:
    """Accent-fold + lowercase + alpha-only, same convention as the ingests
    (so 'Jokic' finds 'Jokić')."""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return "".join(c for c in s.lower() if c.isalpha())


def _jd(obj) -> str:
    return json.dumps(obj, default=str, separators=(",", ":"))


def _find_players(conn, player_name: str, sport: str | None) -> list[dict]:
    """Exact-insensitive match first; fall back to an accent-folded scan."""
    sport_clause = "AND p.sport_code = :sport" if sport else ""
    base = f"""
        SELECT p.player_id, p.full_name, p.sport_code, p.position, p.active,
               t.abbreviation AS team
        FROM players p LEFT JOIN teams t ON t.team_id = p.current_team_id
        WHERE {{match}} {sport_clause}
        ORDER BY p.active DESC, p.player_id
    """
    params: dict = {"name": player_name}
    if sport:
        params["sport"] = sport
    rows = conn.execute(
        text(base.format(match="p.full_name ILIKE :name")), params
    ).mappings().all()
    if not rows:
        rows = conn.execute(
            text(base.format(match="p.full_name ILIKE :pat")),
            {**params, "pat": f"%{player_name}%"},
        ).mappings().all()
    if not rows:  # accent-folded scan (e.g. 'Jokic' vs 'Jokić')
        want = _norm(player_name)
        cand = conn.execute(text(f"""
            SELECT p.player_id, p.full_name, p.sport_code, p.position, p.active,
                   t.abbreviation AS team
            FROM players p LEFT JOIN teams t ON t.team_id = p.current_team_id
            WHERE p.active {sport_clause}
        """), params).mappings().all()
        rows = [r for r in cand if want in _norm(r["full_name"])]
    return [dict(r) for r in rows[:6]]


@tool
def player_stats(player_name: str, sport: str | None = None, last_n: int = 10) -> str:
    """Look up a player's recent box-score stats plus their current-season per-game
    averages. Use for any question about how a player has performed.

    Args:
        player_name: Full or partial name; accents are handled ('Jokic' works).
        sport: Optional filter, one of nba, mlb, wnba, nhl, nfl, cfb, soccer —
            use it when the name is ambiguous or the sport is known.
        last_n: How many most-recent games to return (max 20).
    """
    last_n = max(1, min(int(last_n), _MAX_LAST_N))
    if sport is not None:
        sport = sport.lower().strip()
        if sport not in SPORTS:
            return _jd({"error": f"unknown sport '{sport}'", "valid_sports": SPORTS})
    with engine.connect() as conn:
        matches = _find_players(conn, player_name, sport)
        if not matches:
            return _jd({"error": f"no player matching '{player_name}'"
                                 + (f" in {sport}" if sport else "")})
        out = {"matches": len(matches), "players": []}
        for m in matches:
            games = conn.execute(text("""
                SELECT g.game_date, g.season, pg.stats
                FROM player_games pg JOIN games g USING (game_id)
                WHERE pg.player_id = :pid
                ORDER BY g.game_date DESC, pg.player_game_id DESC
                LIMIT :n
            """), {"pid": m["player_id"], "n": last_n}).mappings().all()
            season_avg = {}
            games_played = 0
            if games:
                season = games[0]["season"]
                avg_rows = conn.execute(text("""
                    SELECT kv.key, ROUND(AVG(kv.value::numeric), 2) AS avg,
                           COUNT(DISTINCT pg.player_game_id) AS n
                    FROM player_games pg
                    JOIN games g USING (game_id),
                    LATERAL jsonb_each_text(pg.stats) kv
                    WHERE pg.player_id = :pid AND g.season = :season
                      AND kv.value ~ '^-?[0-9]+\\.?[0-9]*$'
                    GROUP BY kv.key
                """), {"pid": m["player_id"], "season": season}).mappings().all()
                season_avg = {r["key"]: float(r["avg"]) for r in avg_rows}
                games_played = max((r["n"] for r in avg_rows), default=0)
                m["current_season"] = season
            m["season_games_played"] = games_played
            m["season_per_game_avg"] = season_avg
            m["recent_games"] = [
                {"date": str(g["game_date"]), "stats": g["stats"]} for g in games
            ]
            out["players"].append(m)
        if len(matches) > 1:
            out["note"] = ("multiple players matched (namesakes exist in this DB); "
                           "disambiguate by sport/team")
        return _jd(out)


@tool
def recent_picks(sport: str | None = None, days: int = 7,
                 player_name: str | None = None, limit: int = 25) -> str:
    """Pull recent prop picks from the paper-tracking ledger: the model's logged
    predictions with their line, direction, confidence, edge and settled result.
    Use for questions about what was picked and how those picks turned out.

    Args:
        sport: Optional filter (nba, mlb, wnba, nhl, nfl, cfb, soccer).
        days: Look-back window in days from now (default 7; use a large value
            like 365 to find a sport's most recent activity).
        player_name: Optional player-name filter (partial match OK).
        limit: Max rows returned, newest first (max 50). A `summary` with
            totals over the FULL window is always included.
    """
    limit = max(1, min(int(limit), _MAX_PICK_ROWS))
    days = max(1, int(days))
    clauses, params = ["pk.picked_at >= NOW() - make_interval(days => :days)"], {"days": days}
    if sport:
        sport = sport.lower().strip()
        if sport not in SPORTS:
            return _jd({"error": f"unknown sport '{sport}'", "valid_sports": SPORTS})
        clauses.append("pk.sport_code = :sport")
        params["sport"] = sport
    if player_name:
        clauses.append("p.full_name ILIKE :pname")
        params["pname"] = f"%{player_name}%"
    where = " AND ".join(clauses)
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT pk.picked_at::date AS date, pk.sport_code, p.full_name AS player,
                   pk.stat_type, pl.line_value, pk.direction,
                   ROUND(pk.model_prob, 3) AS model_prob, ROUND(pk.edge, 3) AS edge,
                   pk.leg_result, pk.actual_value
            FROM picks pk
            JOIN players p USING (player_id)
            LEFT JOIN prop_lines pl USING (line_id)
            WHERE {where}
            ORDER BY pk.picked_at DESC, pk.pick_id DESC
            LIMIT :limit
        """), {**params, "limit": limit}).mappings().all()
        summary = conn.execute(text(f"""
            SELECT COUNT(*) AS n_picks,
                   COUNT(*) FILTER (WHERE pk.leg_result = 'win')  AS wins,
                   COUNT(*) FILTER (WHERE pk.leg_result = 'loss') AS losses,
                   COUNT(*) FILTER (WHERE pk.leg_result IN ('void','push')) AS void_or_push,
                   COUNT(*) FILTER (WHERE pk.leg_result IS NULL) AS unsettled
            FROM picks pk JOIN players p USING (player_id)
            WHERE {where}
        """), params).mappings().one()
    s = dict(summary)
    settled = s["wins"] + s["losses"]
    s["win_rate"] = round(s["wins"] / settled, 3) if settled else None
    return _jd({"window_days": days, "summary": s,
                "rows_shown": len(rows), "picks": [dict(r) for r in rows]})


@tool
def model_accuracy(sport: str | None = None, stat_type: str | None = None,
                   since_days: int | None = None) -> str:
    """Check how accurate the models' picks have been: settled win rates from the
    paper-tracking ledger, grouped by sport and stat market. Use for questions
    about model performance, accuracy, win rate, or which markets work.
    Note: 2-pick-parlay breakeven is 57.7% per leg; treat small n as unproven.

    Args:
        sport: Optional filter (nba, mlb, wnba, nhl, nfl, cfb, soccer).
        stat_type: Optional stat market filter, e.g. 'points', 'total_bases'.
        since_days: Optional look-back window in days (default: all time).
    """
    clauses, params = ["pk.leg_result IN ('win','loss')"], {}
    if sport:
        sport = sport.lower().strip()
        if sport not in SPORTS:
            return _jd({"error": f"unknown sport '{sport}'", "valid_sports": SPORTS})
        clauses.append("pk.sport_code = :sport")
        params["sport"] = sport
    if stat_type:
        clauses.append("pk.stat_type ILIKE :stat")
        params["stat"] = stat_type.strip()
    if since_days:
        clauses.append("pk.picked_at >= NOW() - make_interval(days => :days)")
        params["days"] = max(1, int(since_days))
    where = " AND ".join(clauses)
    with engine.connect() as conn:
        groups = conn.execute(text(f"""
            SELECT pk.sport_code, pk.stat_type,
                   COUNT(*) AS n_settled,
                   COUNT(*) FILTER (WHERE pk.leg_result = 'win') AS wins,
                   ROUND(AVG((pk.leg_result = 'win')::int), 3) AS win_rate,
                   ROUND(AVG(pk.model_prob), 3) AS avg_model_prob
            FROM picks pk
            WHERE {where}
            GROUP BY pk.sport_code, pk.stat_type
            ORDER BY n_settled DESC
            LIMIT 40
        """), params).mappings().all()
        overall = conn.execute(text(f"""
            SELECT COUNT(*) AS n_settled,
                   COUNT(*) FILTER (WHERE pk.leg_result = 'win') AS wins,
                   ROUND(AVG((pk.leg_result = 'win')::int), 3) AS win_rate
            FROM picks pk WHERE {where}
        """), params).mappings().one()
    return _jd({
        "filters": {"sport": sport, "stat_type": stat_type, "since_days": since_days},
        "breakeven_2pick": 0.577,
        "overall": dict(overall),
        "by_market": [dict(g) for g in groups],
    })


TOOLS = [player_stats, recent_picks, model_accuracy]
