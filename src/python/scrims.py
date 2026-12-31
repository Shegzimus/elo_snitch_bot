"""Scrims: custom lobbies, which Riot's API does not return, read from replays.

    python scrims.py <replay> <original file name>   store one replay (called by the bot)
    python scrims.py                                 only rewrite data/scrims/latest.json

With a replay, stdout is exactly one JSON object saying what happened to it. Logs
go to stderr.
"""

import hashlib
import json
import os
import re
import struct
import sys
from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional, Set

import requests
from sqlalchemy import text

import config
from elo_tracker import get_current_date_time
from grades import ROLES, grade_score, letter
from logger_config import setup_logger
from match_history import MAX_KDA, MIN_DEATHS, champion_name

logger = setup_logger(__name__, 'scrims.log')

# Riot names (lower case, without the #tag) of people who do not want their scrim
# results shown. They are not stored either; the team totals still count them.
OPTED_OUT: Set[str] = set()

RECENT_GAMES: int = 5
# A remake is not a result.
MIN_SECONDS: int = 5 * 60
# Real files have about 100 KB of stats.
MAX_STATS_BYTES: int = 2 * 1024 * 1024
SIDES = {"100": "blue", "200": "red"}

# Fewer games than this in a role say more about the matchup than the player.
MIN_ROLE_GAMES: int = 3
# What each role is judged by: label, the value for one game, and how to show it.
# The replay's Missions_ fields are left out, some hold impossible values.
ROLE_STATS = {
    "top": [
        ("Turret damage", lambda g: g["turret_damage"], "thousands"),
        ("CS/min", lambda g: g["cs"] / g["minutes"], "decimal"),
        ("Damage/min", lambda g: g["damage"] / g["minutes"], "whole"),
    ],
    "jungle": [
        ("Dragon and baron damage", lambda g: g["epic_damage"], "thousands"),
        ("Kill participation", lambda g: (g["kills"] + g["assists"]) / max(g["team_kills"], 1), "percent"),
        ("Enemy jungle monsters", lambda g: g["enemy_jungle"], "decimal"),
    ],
    "mid": [
        ("Damage/min", lambda g: g["damage"] / g["minutes"], "whole"),
        ("Damage per gold", lambda g: g["damage"] / max(g["gold"], 1), "decimal"),
        ("Kill participation", lambda g: (g["kills"] + g["assists"]) / max(g["team_kills"], 1), "percent"),
    ],
    "adc": [
        ("Damage/min", lambda g: g["damage"] / g["minutes"], "whole"),
        ("Damage share", lambda g: g["damage_share"], "percent"),
        ("CS/min", lambda g: g["cs"] / g["minutes"], "decimal"),
    ],
    "support": [
        ("Vision/min", lambda g: g["vision"] / g["minutes"], "decimal"),
        ("Wards cleared", lambda g: g["wards_cleared"], "decimal"),
        ("Control wards", lambda g: g["control_wards"], "decimal"),
        ("Crowd control", lambda g: g["crowd_control"], "seconds"),
    ],
}
SHOW = {
    "thousands": lambda value: f"{value / 1000:.1f}k",
    "whole": lambda value: f"{value:,.0f}",
    "decimal": lambda value: f"{value:.1f}",
    "percent": lambda value: f"{100 * value:.0f}%",
    "seconds": lambda value: f"{value:.0f} s",
}


class RejectedReplay(Exception):
    """The replay cannot be used. The message is shown in the group."""


# --- Reading a replay ----------------------------------------------------------

def match_id_from(file_name: str) -> str:
    """"EUW1-8089499538 (1).rofl" -> "EUW1_8089499538". The id is not in the file itself."""
    found = re.match(r"([A-Za-z]{2,4}\d?)[-_](\d{6,15})(?!\d)", os.path.basename(file_name))
    if not found:
        raise RejectedReplay("Send the replay with its original name, like EUW1-8089499538.rofl.")
    return f"{found[1].upper()}_{found[2]}"


def read_stats(path: str) -> List[dict]:
    """The end-of-game stats of every player.

    Riot does not document the format. The file ends with a JSON object followed
    by its length as four little-endian bytes; the rest is the recording.
    """
    try:
        with open(path, 'rb') as f:
            if f.read(4) != b'RIOT':
                raise ValueError("not a replay")
            size = f.seek(0, os.SEEK_END)
            f.seek(-4, os.SEEK_END)
            length = struct.unpack('<I', f.read(4))[0]
            if not 0 < length <= min(MAX_STATS_BYTES, size - 8):
                raise ValueError(f"implausible stats length {length}")
            f.seek(-4 - length, os.SEEK_END)
            stats = json.loads(json.loads(f.read(length))["statsJson"])
        if not (isinstance(stats, list) and all(isinstance(player, dict) for player in stats)):
            raise ValueError("unexpected stats layout")
        return stats
    except (OSError, ValueError, KeyError, TypeError) as e:
        logger.error(f"Could not read the replay: {e}")
        raise RejectedReplay("Could not read this replay. A League patch may have changed the format.")


def clean_name(name: str) -> str:
    """Names come from a file anyone can edit: no WhatsApp formatting or line breaks."""
    return re.sub(r"[*_~`\x00-\x1f\u200b-\u200f\u202a-\u202e\u2060-\u2069]", "", name).strip()[:30]


def parse_scrim(match_id: str, stats: List[dict]) -> dict:
    """Turn the replay's stats into rows for the scrims and scrim_players tables."""
    try:
        sides = {side: [p for p in stats if p["TEAM"] == team] for team, side in SIDES.items()}
        if len(stats) != 10 or any(len(players) != 5 for players in sides.values()):
            raise RejectedReplay("Only 5v5 games count as scrims.")
        # The replay does not name its map, but only Summoner's Rift has a jungle.
        if sum(int(p["NEUTRAL_MINIONS_KILLED"]) for p in stats) == 0:
            raise RejectedReplay("This looks like ARAM. Only Summoner's Rift games count as scrims, "
                                 "so it was not saved.")
        # Bots have no account of their own.
        if len({p["PUUID"] for p in stats if str(p["PUUID"]).strip("0-")}) != 10:
            raise RejectedReplay("This game has bots in it, so it does not count as a scrim.")
        winners = [side for side, players in sides.items() if all(p["WIN"] == "Win" for p in players)]
        duration = int(stats[0]["TIME_PLAYED"])
        if duration < MIN_SECONDS or len(winners) != 1:
            raise RejectedReplay("This game was a remake or has no winner, so it does not count.")

        teams, players = {}, []
        for side, members in sides.items():
            def total(field: str) -> int:
                return sum(int(p[field]) for p in members)

            enemies = sides["red" if side == "blue" else "blue"]
            teams[side] = {
                "kills": total("CHAMPIONS_KILLED"),
                "gold": total("GOLD_EARNED"),
                # Players' own TURRETS_KILLED misses towers that minions finished.
                "towers": int(enemies[0]["FRIENDLY_TURRET_LOST"]),
                "dragons": total("DRAGON_KILLS"),
                "barons": total("BARON_KILLS"),
            }
            team_damage = total("TOTAL_DAMAGE_DEALT_TO_CHAMPIONS")
            for p in members:
                damage = int(p["TOTAL_DAMAGE_DEALT_TO_CHAMPIONS"])
                players.append({
                    "match_id": match_id,
                    "puuid": str(p["PUUID"]),
                    "riot_name": clean_name(p["RIOT_ID_GAME_NAME"]) or "Unknown",
                    "riot_tag": clean_name(p["RIOT_ID_TAG_LINE"]),
                    "team": side,
                    "won": side == winners[0],
                    "champion": clean_name(p["SKIN"]),
                    "kills": int(p["CHAMPIONS_KILLED"]),
                    "deaths": int(p["NUM_DEATHS"]),
                    "assists": int(p["ASSISTS"]),
                    "cs": int(p["MINIONS_KILLED"]) + int(p["NEUTRAL_MINIONS_KILLED"]),
                    "damage": damage,
                    "damage_share": damage / team_damage if team_damage else 0.0,
                    "seconds_dead": int(p["TOTAL_TIME_SPENT_DEAD"]),
                    "raw_stats": json.dumps(p),
                })
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        logger.error(f"Replay is missing expected stats: {e!r}")
        raise RejectedReplay("Could not read this replay. A League patch may have changed the format.")

    result = sorted([p["PUUID"], p["SKIN"], p["CHAMPIONS_KILLED"], p["NUM_DEATHS"], p["ASSISTS"],
                     p["GOLD_EARNED"], p["TOTAL_DAMAGE_DEALT_TO_CHAMPIONS"]] for p in stats)
    return {
        "match_id": match_id,
        "fingerprint": hashlib.sha256(json.dumps([duration, result]).encode()).hexdigest(),
        "duration_seconds": duration,
        "winner": winners[0],
        "teams": teams,
        "players": players,
    }


def check_is_custom(match_id: str) -> None:
    """Reject matchmade games. Riot has no record of a custom lobby and answers 404."""
    try:
        response = requests.get(f"{config.RIOT_ACCOUNT_BASE_URL}/lol/match/v5/matches/{match_id}",
                                headers=config.riot_headers(), timeout=15)
        status = response.status_code
    except requests.RequestException as e:
        logger.error(f"Could not look up {match_id}: {e}")
        status = None
    if status == 404:
        return
    if status == 200:
        # Lobbies made with a tournament code are the one kind of custom Riot returns.
        if response.json()["info"].get("tournamentCode"):
            return
        raise RejectedReplay("This is a normal or ranked game, not a custom lobby, so it was not saved as a scrim.")
    # Saving it anyway could put ranked games in the scrim history.
    logger.error(f"Riot API returned {status} for {match_id}")
    raise RejectedReplay("Could not check with Riot that this was a custom lobby, so it was not saved. "
                         "The Riot key may have expired. Send it again later.")


# --- Database --------------------------------------------------------------------

def find_scrim(db_connection: object, scrim: dict) -> Optional[str]:
    """The id this game is already stored under, if any."""
    with db_connection.connect() as connection:
        return connection.execute(text("""
            SELECT match_id FROM public.scrims
            WHERE match_id = :match_id OR fingerprint = :fingerprint
        """), {"match_id": scrim["match_id"], "fingerprint": scrim["fingerprint"]}).scalar()


def save_scrim(db_connection: object, scrim: dict) -> bool:
    """Store a scrim with its players. False if it was already there."""
    with db_connection.begin() as connection:
        inserted = connection.execute(text("""
            INSERT INTO public.scrims (match_id, fingerprint, duration_seconds, winner, teams, uploaded_at)
            VALUES (:match_id, :fingerprint, :duration_seconds, :winner, CAST(:teams AS JSONB), :uploaded_at)
            ON CONFLICT DO NOTHING
            RETURNING match_id
        """), {**{k: scrim[k] for k in ("match_id", "fingerprint", "duration_seconds", "winner")},
               "teams": json.dumps(scrim["teams"]),
               # Local time like every other table; the database's own clock is UTC.
               "uploaded_at": datetime.now()}).scalar()
        players = [p for p in scrim["players"] if is_visible(p)]
        if inserted and players:
            connection.execute(text("""
                INSERT INTO public.scrim_players
                    (match_id, puuid, riot_name, riot_tag, team, won, champion, kills, deaths,
                     assists, cs, damage, damage_share, seconds_dead, raw_stats)
                VALUES
                    (:match_id, :puuid, :riot_name, :riot_tag, :team, :won, :champion, :kills, :deaths,
                     :assists, :cs, :damage, :damage_share, :seconds_dead, CAST(:raw_stats AS JSONB))
            """), players)
    return inserted is not None


def fetch_scrims(db_connection: object) -> List[dict]:
    """Every stored scrim with its visible players, newest first."""
    with db_connection.connect() as connection:
        scrims = [dict(row) for row in connection.execute(text(
            "SELECT match_id, duration_seconds, winner, teams, uploaded_at FROM public.scrims")).mappings()]
        players = [dict(row) for row in connection.execute(text("""
            SELECT match_id, puuid, riot_name, riot_tag, team, won, champion, kills, deaths, assists,
                   cs, damage, damage_share, seconds_dead,
                   raw_stats->>'TEAM_POSITION' AS position,
                   (raw_stats->>'GOLD_EARNED')::int AS gold,
                   (raw_stats->>'TOTAL_DAMAGE_DEALT_TO_TURRETS')::int AS turret_damage,
                   (raw_stats->>'TOTAL_DAMAGE_DEALT_TO_EPIC_MONSTERS')::int AS epic_damage,
                   (raw_stats->>'NEUTRAL_MINIONS_KILLED_ENEMY_JUNGLE')::int AS enemy_jungle,
                   (raw_stats->>'VISION_SCORE')::int AS vision,
                   (raw_stats->>'WARD_KILLED')::int AS wards_cleared,
                   (raw_stats->>'VISION_WARDS_BOUGHT_IN_GAME')::int AS control_wards,
                   (raw_stats->>'TIME_CCING_OTHERS')::int AS crowd_control
            FROM public.scrim_players
        """)).mappings()]
    by_match: Dict[str, List[dict]] = {}
    for player in players:
        by_match.setdefault(player["match_id"], []).append(player)
    for scrim in scrims:
        scrim["players"] = by_match.get(scrim["match_id"], [])
        for player in scrim["players"]:
            player["minutes"] = scrim["duration_seconds"] / 60
            player["team_kills"] = scrim["teams"][player["team"]]["kills"]
            # Worked out on every read, so new weights apply to old scrims too.
            role = ROLES.get(player["position"])
            player["grade_score"] = grade_score(role, player) if role else None
    # Replays carry no date, but Riot numbers games in the order they are created.
    return sorted(scrims, key=lambda scrim: int(scrim["match_id"].split("_")[1]), reverse=True)


def fetch_links(db_connection: object) -> Dict[str, dict]:
    """The League account of every linked WhatsApp id, and their id in scrims if they have any."""
    with db_connection.begin() as connection:
        # Someone may link before their first scrim. Remembering the id once it is
        # known keeps the link working after a name change.
        connection.execute(text("""
            UPDATE public.links l SET scrim_puuid = (
                SELECT p.puuid FROM public.scrim_players p
                WHERE lower(p.riot_name) = lower(l.riot_name) AND lower(p.riot_tag) = lower(l.riot_tag)
                ORDER BY split_part(p.match_id, '_', 2)::bigint DESC
                LIMIT 1
            )
            WHERE l.scrim_puuid IS NULL
        """))
        rows = connection.execute(text(
            "SELECT whatsapp_id, riot_name, scrim_puuid FROM public.links")).mappings()
        return {row["whatsapp_id"]: {"name": row["riot_name"], "puuid": row["scrim_puuid"]} for row in rows}


# --- Reports ---------------------------------------------------------------------

def is_visible(player: dict) -> bool:
    return player["riot_name"].lower() not in OPTED_OUT


def kda(kills: int, deaths: int, assists: int) -> float:
    return (kills + assists) / max(deaths, 1)


def player_kda(player: dict) -> float:
    return kda(player["kills"], player["deaths"], player["assists"])


def average_grade(played: List[dict]) -> Optional[str]:
    """The grade of the average score, or None if no game could be graded."""
    scores = [game["grade_score"] for game in played if game["grade_score"] is not None]
    return letter(sum(scores) / len(scores)) if scores else None


def scoreboard(scrim: dict) -> dict:
    """One scrim from fetch_scrims() as the bot shows it."""
    players = sorted(filter(is_visible, scrim["players"]), key=lambda p: (-p["damage"], p["riot_name"].lower()))
    rows = [{
        "name": p["riot_name"],
        "champion": champion_name(p["champion"]),
        "team": p["team"],
        "won": p["won"],
        "kills": p["kills"],
        "deaths": p["deaths"],
        "assists": p["assists"],
        "kda": round(player_kda(p), 2),
        "damage": p["damage"],
        "damage_share": round(p["damage_share"], 3),
        "seconds_dead": p["seconds_dead"],
        "grade": average_grade([p]),
    } for p in players]
    # Same rule as !feeders.
    fed = [row for row in rows if row["deaths"] >= MIN_DEATHS and row["kda"] < MAX_KDA]
    return {
        "match_id": scrim["match_id"],
        "minutes": scrim["duration_seconds"] // 60,
        "winner": scrim["winner"],
        "teams": scrim["teams"],
        "players": rows,
        "best": max(rows, key=lambda row: row["kda"], default=None),
        "feeder": min(fed, key=lambda row: row["kda"], default=None),
    }


def player_summaries(scrims: List[dict]) -> List[dict]:
    """Totals per person over every scrim, most games first. `scrims` is newest first."""
    games: Dict[str, List[dict]] = {}
    for scrim in scrims:
        for player in filter(is_visible, scrim["players"]):
            games.setdefault(player["puuid"], []).append({**player, "uploaded_at": scrim["uploaded_at"]})

    summaries = []
    for puuid, played in games.items():
        def total(field: str) -> float:
            return sum(game[field] for game in played)

        wins = total("won")
        summaries.append({
            "puuid": puuid,
            "name": played[0]["riot_name"],  # Their newest name, if it changed.
            # The first upload they appear in. Replays do not say when a game was played.
            "since": min(game["uploaded_at"] for game in played).strftime("%Y/%m/%d"),
            "games": len(played),
            "wins": wins,
            "losses": len(played) - wins,
            "win_rate": round(100 * wins / len(played)),
            "grade": average_grade(played),
            "kda": round(kda(total("kills"), total("deaths"), total("assists")), 2),
            "damage_share": round(total("damage_share") / len(played), 3),
            "cs_per_minute": round(total("cs") / total("minutes"), 1),
            # How often they picked each champion. Not shown yet: it is for a command
            # with stats per champion.
            "champions": [{"name": champion_name(name), "games": count}
                          for name, count in Counter(game["champion"] for game in played).most_common()],
        })
    return sorted(summaries, key=lambda s: (-s["games"], -s["win_rate"], -s["kda"], s["name"].lower()))


def role_rankings(scrims: List[dict]) -> Dict[str, List[dict]]:
    """Per role, everyone with enough games in it, against the opponents they faced there.

    Best win rate first. `scrims` is newest first.
    """
    games: Dict[str, Dict[str, List[dict]]] = {role: {} for role in ROLES.values()}
    faced: Dict[str, Dict[str, List[dict]]] = {role: {} for role in ROLES.values()}
    for scrim in scrims:
        players = [p for p in scrim["players"] if is_visible(p) and p["position"] in ROLES]
        for player in players:
            role = ROLES[player["position"]]
            games[role].setdefault(player["puuid"], []).append(player)
            faced[role].setdefault(player["puuid"], []).extend(
                p for p in players if p["position"] == player["position"] and p["team"] != player["team"])

    def average(played: List[dict], value, show: str) -> Optional[str]:
        # None when every opponent opted out.
        return SHOW[show](sum(map(value, played)) / len(played)) if played else None

    rankings = {}
    for role, by_player in games.items():
        rows = []
        for puuid, played in by_player.items():
            if len(played) < MIN_ROLE_GAMES:
                continue
            wins = sum(game["won"] for game in played)
            rows.append({
                "name": played[0]["riot_name"],
                "wins": wins,
                "losses": len(played) - wins,
                "win_rate": round(100 * wins / len(played)),
                "stats": [{"label": label, "value": average(played, value, show),
                           "opponents": average(faced[role][puuid], value, show)}
                          for label, value, show in ROLE_STATS[role]],
            })
        rankings[role] = sorted(rows, key=lambda r: (-r["win_rate"], -r["wins"], r["name"].lower()))
    return rankings


def write_snapshot(db_connection: object) -> None:
    scrims = fetch_scrims(db_connection)
    _, timestamp = get_current_date_time()
    snapshot = {
        "timestamp": timestamp,
        "total": len(scrims),
        # The day the first replay was uploaded, for people without any scrims.
        "first_upload": min(scrim["uploaded_at"] for scrim in scrims).strftime("%Y-%m-%d") if scrims else None,
        "recent": [scoreboard(scrim) for scrim in scrims[:RECENT_GAMES]],
        "players": player_summaries(scrims),
        "roles": role_rankings(scrims),
        "min_role_games": MIN_ROLE_GAMES,
        "links": fetch_links(db_connection),
    }
    path = os.path.join(config.DATA_DIR, "scrims", "latest.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Replaced in one step: an upload and the hourly run can overlap.
    temporary = f"{path}.{os.getpid()}"
    with open(temporary, 'w', encoding='utf-8') as f:
        json.dump(snapshot, f, indent=2)
    os.replace(temporary, path)
    logger.info(f"{len(scrims)} scrims saved to {path}")


def import_replay(db_connection: object, path: str, file_name: str) -> dict:
    """Store one replay and say what happened, as the bot expects it."""
    try:
        scrim = parse_scrim(match_id_from(file_name), read_stats(path))
        stored_as = find_scrim(db_connection, scrim)
        if stored_as is None:
            check_is_custom(scrim["match_id"])
            if not save_scrim(db_connection, scrim):
                stored_as = find_scrim(db_connection, scrim)
    except RejectedReplay as e:
        return {"status": "rejected", "reason": str(e)}
    if stored_as is not None:
        return {"status": "duplicate", "match_id": stored_as}
    write_snapshot(db_connection)
    # Read back, because the grades need more than the columns parse_scrim fills.
    stored = next(s for s in fetch_scrims(db_connection) if s["match_id"] == scrim["match_id"])
    return {"status": "saved", "scrim": scoreboard(stored)}


def main() -> None:
    engine = config.get_engine()
    if len(sys.argv) == 3:
        print(json.dumps(import_replay(engine, sys.argv[1], sys.argv[2])))
    else:
        write_snapshot(engine)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        logger.error(f"Unhandled exception in main: {e}", exc_info=True)
        raise
