import time
from collections import Counter
from datetime import datetime
from typing import List, Optional

import requests
from requests.adapters import HTTPAdapter
from sqlalchemy import text
from urllib3.util.retry import Retry

import config
from logger_config import setup_logger

logger = setup_logger(__name__, 'elo_check.log')

engine = config.get_engine()

QUEUE_TYPES = ("RANKED_SOLO_5x5", "RANKED_FLEX_SR")


def create_session_with_retries() -> requests.Session:
    """Create a requests session with retry strategy"""
    session = requests.Session()
    retry_strategy = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"]
    )
    adapter = HTTPAdapter(max_retries=retry_strategy)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def fetch_players(db_connection=engine) -> List[dict]:
    """Players that have a resolved puuid. Anyone without one is skipped --
    generate_puuid.py is responsible for filling those in."""
    logger.info("Fetching players from database")
    with db_connection.connect() as connection:
        rows = connection.execute(text("""
            SELECT id, summ_id, puuid
            FROM public.players
            WHERE puuid IS NOT NULL
            ORDER BY id
        """)).mappings()
        players = [dict(row) for row in rows]
    if not players:
        logger.warning("No players with a puuid found")
    else:
        logger.info(f"Fetched {len(players)} players with puuids")
    return players


def fetch_entries(session: requests.Session, puuid: str) -> Optional[list]:
    """Return the raw league entries for a puuid, or None if the call failed."""
    url = f"{config.RIOT_PLATFORM_BASE_URL}/lol/league/v4/entries/by-puuid/{puuid}"
    headers = config.riot_headers()

    response = session.get(url, headers=headers, timeout=30)

    if response.status_code == 200:
        return response.json()

    if response.status_code == 429:
        retry_after = int(response.headers.get("Retry-After", 60))
        logger.warning(f"Rate limited. Waiting {retry_after}s before retry...")
        time.sleep(retry_after)
        response = session.get(url, headers=headers, timeout=30)
        if response.status_code == 200:
            return response.json()

    logger.error(f"Riot API returned {response.status_code}: {response.text[:200]}")
    return None


def elo_check() -> List[dict]:
    """Fetch current ranked standings for every player with a puuid.

    Returns one row per player per queue they are ranked in. Players who are
    unranked in a queue simply produce no row for it. Raises if no player could
    be fetched at all.
    """
    players = fetch_players()
    if not players:
        return []

    session = create_session_with_retries()
    scanned_at = datetime.now()
    rows: List[dict] = []
    failed = 0

    total = len(players)
    for position, player in enumerate(players, start=1):
        logger.info(f"Processing {player['summ_id']} ({position}/{total})")

        try:
            entries = fetch_entries(session, player['puuid'])
        except requests.exceptions.Timeout:
            logger.error(f"Timeout for {player['summ_id']}")
            entries = None
        except requests.exceptions.RequestException as e:
            logger.error(f"Request error for {player['summ_id']}: {e}")
            entries = None

        if entries is None:
            failed += 1
            continue

        for queue_type in QUEUE_TYPES:
            entry = next((item for item in entries if item.get("queueType") == queue_type), None)
            if entry is None:
                continue
            rows.append({
                "timestamp": scanned_at,
                "player_key": player["id"],
                "queue_type": queue_type,
                "tier": entry["tier"],
                "rank": entry.get("rank"),
                "league_points": entry["leaguePoints"],
                "wins": entry["wins"],
                "losses": entry["losses"],
            })

        # Riot allows 20 req/s on a dev key; 0.1s keeps us well inside that.
        time.sleep(0.1)

    # Usually an expired key. Failing here stops the pipeline before elo_tracker
    # can stamp old ranks with the current time and report them as fresh.
    if failed == total:
        raise RuntimeError(f"All {total} Riot requests failed; check RIOT_API_KEY")

    return rows


def save_scan(rows: List[dict], db_connection=engine) -> None:
    """Append one scan to elo_history, all rows or none."""
    statement = text("""
        INSERT INTO public.elo_history
            (timestamp, player_key, queue_type, tier, rank, league_points, wins, losses)
        VALUES
            (:timestamp, :player_key, :queue_type, :tier, :rank, :league_points, :wins, :losses)
    """)
    with db_connection.begin() as connection:
        connection.execute(statement, rows)


def main():
    logger.info("Starting ELO check process")
    rows = elo_check()

    if not rows:
        logger.warning("No ranked data to load.")
        return

    logger.info(f"Loading {len(rows)} scan rows to database")
    save_scan(rows)

    for queue_type, count in Counter(row['queue_type'] for row in rows).most_common():
        logger.info(f"  {queue_type}: {count} players")
    logger.info("Scan data loaded successfully into the database.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        logger.error(f"Unhandled exception in main: {e}", exc_info=True)
        raise
