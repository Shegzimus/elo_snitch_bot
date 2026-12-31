"""Stores recent ranked games and picks the worst ones for !feeders.

Only players whose win/loss count moved in elo_history are looked up, which keeps
this to a handful of Riot requests in a normal hour. It writes data/feeders/latest.json.
"""

import json
import os
import re
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set

import requests
from sqlalchemy import text

import config
from elo_check import create_session_with_retries
from elo_tracker import QUEUE_TYPES, get_current_date_time
from grades import riot_stats
from logger_config import setup_logger

logger = setup_logger(__name__, 'match_history.log')

WINDOW_HOURS: int = 24
# Riot allows 100 requests per 2 minutes and the earlier stages use about 70.
# Games that do not fit are picked up by the next run.
MAX_REQUESTS: int = 25

# Kept low on purpose: something like 4/5/2 can just be a lost game with bad
# teammates. A bad KDA with few deaths is a quiet game, not feeding.
MAX_KDA: float = 0.8
MIN_DEATHS: int = 5
TOP_N: int = 5

QUEUE_IDS = {420: "RANKED_SOLO_5x5", 440: "RANKED_FLEX_SR"}
CHAMPION_NAMES = {"MonkeyKing": "Wukong", "FiddleSticks": "Fiddlesticks"}


def fetch_due_players(db_connection: object, since: datetime) -> List[dict]:
    """Players with a game we have not stored yet, longest waiting first.

    A changed win/loss count means a game ended after the scan before it. Until a
    game that recent is stored the player stays due, so anything missed through
    the request cap, an error or Riot publishing late is tried again.
    """
    query = text("""
        WITH steps AS (
            SELECT player_key, timestamp, wins + losses AS games,
                   LAG(wins + losses) OVER scans AS previous_games,
                   LAG(timestamp) OVER scans AS previous_scan
            FROM public.elo_history
            WINDOW scans AS (PARTITION BY player_key, queue_type ORDER BY timestamp)
        ),
        changes AS (
            SELECT player_key, MAX(previous_scan) AS played_after
            FROM steps
            WHERE games <> previous_games AND timestamp >= :since
            GROUP BY player_key
        )
        SELECT p.id, p.summ_id, p.puuid
        FROM changes c
        JOIN public.players p ON p.id = c.player_key
        WHERE p.puuid IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM public.matches m
              WHERE m.player_key = c.player_key AND m.ended_at > c.played_after
          )
        ORDER BY c.played_after, p.id
    """)
    with db_connection.connect() as connection:
        return [dict(row) for row in connection.execute(query, {"since": since}).mappings()]


def fetch_games(db_connection: object, since: datetime) -> List[dict]:
    """Every stored game that ended after `since`."""
    query = text("""
        SELECT m.*, p.summ_id
        FROM public.matches m
        JOIN public.players p ON p.id = m.player_key
        WHERE m.ended_at >= :since
    """)
    with db_connection.connect() as connection:
        return [dict(row) for row in connection.execute(query, {"since": since}).mappings()]


def save_games(db_connection: object, games: List[dict]) -> None:
    if not games:
        return
    with db_connection.begin() as connection:
        connection.execute(text("""
            INSERT INTO public.matches
                (match_id, player_key, queue_type, champion, kills, deaths, assists,
                 won, duration_seconds, ended_at, role, stats)
            VALUES
                (:match_id, :player_key, :queue_type, :champion, :kills, :deaths, :assists,
                 :won, :duration_seconds, :ended_at, :role, CAST(:stats AS JSONB))
            ON CONFLICT DO NOTHING
        """), [{**game, "stats": json.dumps(game["stats"]) if game["stats"] else None} for game in games])


def riot_get(session: requests.Session, path: str, params: Optional[dict] = None) -> Optional[object]:
    """Parsed response of a match-v5 call, or None if it failed."""
    # Riot allows 20 requests per second on a dev key.
    time.sleep(0.1)
    try:
        response = session.get(
            f"{config.RIOT_ACCOUNT_BASE_URL}/lol/match/v5/matches/{path}",
            headers=config.riot_headers(), params=params, timeout=30)
    except requests.exceptions.RequestException as e:
        logger.error(f"Match request failed: {e}")
        return None
    if response.status_code != 200:
        logger.error(f"Riot API returned {response.status_code}: {response.text[:200]}")
        return None
    return response.json()


def parse_game(match_id: str, match: dict, player: dict) -> Optional[dict]:
    """The player's row for the matches table, or None for remakes and other queues."""
    info = match["info"]
    queue_type = QUEUE_IDS.get(info["queueId"])
    stats = next((p for p in info["participants"] if p["puuid"] == player["puuid"]), None)
    if queue_type is None or stats is None or stats["gameEndedInEarlySurrender"]:
        return None
    # Kept for the lobby balancer; a game without them still counts for !feeders.
    graded = riot_stats(info, stats)
    return {
        "match_id": match_id,
        "player_key": player["id"],
        "queue_type": queue_type,
        "champion": stats["championName"],
        "kills": stats["kills"],
        "deaths": stats["deaths"],
        "assists": stats["assists"],
        "won": stats["win"],
        "duration_seconds": info["gameDuration"],
        "ended_at": datetime.fromtimestamp(info["gameEndTimestamp"] / 1000),
        "role": graded["role"] if graded else None,
        "stats": graded,
    }


def collect_games(players: List[dict], stored: Dict[int, Set[str]], since: datetime, get) -> List[dict]:
    """New games of the given players, using at most MAX_REQUESTS calls to `get`.

    Raises if every request failed, so old games are not reported as fresh.
    """
    games: List[dict] = []
    matches: Dict[str, dict] = {}  # Two tracked players are often in the same game.
    used = failed = 0

    for player in players:
        if used >= MAX_REQUESTS:
            logger.warning("Request cap reached; the remaining players wait for the next run")
            break
        used += 1
        match_ids = get(f"by-puuid/{player['puuid']}/ids",
                        {"startTime": int(since.timestamp()), "type": "ranked", "count": 100})
        if match_ids is None:
            failed += 1
            continue

        # Oldest first: fetch_due_players takes a stored newest game to mean the
        # player is up to date, so that one must come last.
        for match_id in reversed(match_ids):
            if match_id in stored.get(player["id"], set()):
                continue
            if match_id not in matches:
                if used >= MAX_REQUESTS:
                    break
                used += 1
                match = get(match_id)
                if match is None:
                    failed += 1
                    break
                matches[match_id] = match
            game = parse_game(match_id, matches[match_id], player)
            if game:
                games.append(game)

    if used and failed == used:
        raise RuntimeError(f"All {used} Riot match requests failed; check RIOT_API_KEY")
    logger.info(f"Found {len(games)} new games with {used} requests ({failed} failed)")
    return games


def champion_name(riot_name: str) -> str:
    """"MissFortune" -> "Miss Fortune"."""
    return CHAMPION_NAMES.get(riot_name) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", riot_name)


def worst_games(games: List[dict]) -> List[dict]:
    """The TOP_N worst KDAs, with only the worst game of each player."""
    def kda(game: dict) -> float:
        return (game["kills"] + game["assists"]) / game["deaths"]

    fed = [game for game in games if game["deaths"] >= MIN_DEATHS and kda(game) < MAX_KDA]
    # At equal KDA more deaths is worse. Name and id keep the order stable.
    fed.sort(key=lambda game: (kda(game), -game["deaths"], game["summ_id"].lower(), game["match_id"]))

    worst: Dict[int, dict] = {}
    for game in fed:
        worst.setdefault(game["player_key"], game)
    return [{
        "summ_id": game["summ_id"],
        "champion": champion_name(game["champion"]),
        "queue": QUEUE_TYPES[game["queue_type"]],
        "kills": game["kills"],
        "deaths": game["deaths"],
        "assists": game["assists"],
        "kda": round(kda(game), 2),
        "won": game["won"],
        "minutes": game["duration_seconds"] // 60,
    } for game in list(worst.values())[:TOP_N]]


def main() -> None:
    engine = config.get_engine()
    since = datetime.now() - timedelta(hours=WINDOW_HOURS)

    stored: Dict[int, Set[str]] = {}
    for game in fetch_games(engine, since):
        stored.setdefault(game["player_key"], set()).add(game["match_id"])

    session = create_session_with_retries()
    new_games = collect_games(
        fetch_due_players(engine, since), stored, since,
        lambda path, params=None: riot_get(session, path, params))
    save_games(engine, new_games)

    _, timestamp = get_current_date_time()
    snapshot = {"timestamp": timestamp, "feeders": worst_games(fetch_games(engine, since))}

    # Only latest.json, for the same reason as weekly_stats.py.
    path = os.path.join(config.DATA_DIR, "feeders", "latest.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(snapshot, f, indent=2)
    logger.info(f"{len(snapshot['feeders'])} feeders saved to {path}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        logger.error(f"Unhandled exception in main: {e}", exc_info=True)
        raise
