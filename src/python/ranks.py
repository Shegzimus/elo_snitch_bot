"""Current ranks as points, by Riot ID ("name#tag" in lower case)."""

from datetime import datetime, timedelta
from typing import Dict, List, Optional

import requests
from sqlalchemy import text

import config
from elo_check import create_session_with_retries, fetch_entries
from elo_tracker import ladder_points
from logger_config import setup_logger

logger = setup_logger(__name__, 'ranks.log')

# Guests are looked up again after this long.
GUEST_DAYS: int = 7


def riot_id(name: str, tag: str) -> str:
    return f"{name.strip()}#{tag.strip().lstrip('#')}".lower()


def fetch_ranks(db_connection: object) -> Dict[str, int]:
    """Everyone with a known rank: solo/duo if they have one, otherwise flex."""
    with db_connection.connect() as connection:
        rows = connection.execute(text("""
            SELECT DISTINCT ON (p.id) p.summ_id, p.player_tag, h.tier, h.rank, h.league_points
            FROM public.players p
            JOIN public.elo_history h ON h.player_key = p.id
            -- Newest scan, solo first. A queue they dropped out of is history.
            WHERE h.timestamp > now()::timestamp - INTERVAL '30 days'
            ORDER BY p.id, h.queue_type = 'RANKED_SOLO_5x5' DESC, h.timestamp DESC
        """)).all()
        guests = connection.execute(text(
            "SELECT riot_id, tier, rank, league_points FROM public.guest_ranks WHERE tier IS NOT NULL")).all()
    ranks = {guest.riot_id: ladder_points(guest.tier, guest.rank, guest.league_points) for guest in guests}
    ranks.update({riot_id(row.summ_id, row.player_tag): ladder_points(row.tier, row.rank, row.league_points)
                  for row in rows})
    return ranks


def scrim_ranks(scrims: List[dict], ranks: Dict[str, int]) -> Dict[str, int]:
    """The same ranks by the player's id in replays. `scrims` is newest first."""
    found: Dict[str, int] = {}
    for scrim in scrims:
        for player in scrim["players"]:
            key = riot_id(player["riot_name"], player["riot_tag"])
            if key in ranks:
                found.setdefault(player["puuid"], ranks[key])
    return found


def ask_riot(session: requests.Session, key: str) -> Optional[dict]:
    """Tier, rank and LP, all None for someone without a rank or account. None if Riot did not answer."""
    name, _, tag = key.rpartition("#")
    quote = requests.utils.quote
    try:
        response = session.get(
            f"{config.RIOT_ACCOUNT_BASE_URL}/riot/account/v1/accounts/by-riot-id/"
            f"{quote(name, safe='')}/{quote(tag, safe='')}", headers=config.riot_headers(), timeout=10)
        if response.status_code == 404:
            return {"tier": None, "rank": None, "league_points": None}
        if response.status_code != 200:
            logger.error(f"Riot API returned {response.status_code} for an account")
            return None
        entries = fetch_entries(session, response.json()["puuid"])
    except requests.RequestException as e:
        logger.error(f"Rank lookup failed: {e}")
        return None
    if entries is None:
        return None
    by_queue = {entry.get("queueType"): entry for entry in entries}
    entry = by_queue.get("RANKED_SOLO_5x5") or by_queue.get("RANKED_FLEX_SR") or {}
    return {"tier": entry.get("tier"), "rank": entry.get("rank"), "league_points": entry.get("leaguePoints")}


def refresh_guests(db_connection: object, keys: List[str]) -> None:
    """Look up the given Riot IDs unless that was done recently. Failures are left for next time."""
    with db_connection.connect() as connection:
        known = set(connection.execute(text("SELECT riot_id FROM public.guest_ranks WHERE checked_at > :since"),
                                       {"since": datetime.now() - timedelta(days=GUEST_DAYS)}).scalars())
    missing = [key for key in keys if key not in known]
    if not missing:
        return
    session = create_session_with_retries()
    for key in missing:
        found = ask_riot(session, key)
        if found is None:
            return  # Usually an expired key, so the others would fail too.
        with db_connection.begin() as connection:
            connection.execute(text("""
                INSERT INTO public.guest_ranks (riot_id, tier, rank, league_points, checked_at)
                VALUES (:riot_id, :tier, :rank, :league_points, :checked_at)
                ON CONFLICT (riot_id) DO UPDATE SET tier = :tier, rank = :rank,
                    league_points = :league_points, checked_at = :checked_at
            """), {**found, "riot_id": key, "checked_at": datetime.now()})
