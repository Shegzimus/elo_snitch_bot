"""Weekly leaderboards behind !streak, !wanted, !climbers and !grind.

Everything comes from scans already in elo_history, so this stage makes no Riot
requests. It writes one snapshot, data/weekly/latest.json, for all four commands.
"""

import json
import os
from datetime import timedelta
from typing import Dict, List

from sqlalchemy import text

import config
from elo_tracker import (
    QUEUE_TYPES,
    fetch_previous_elo,
    get_current_date_time,
    ladder_points,
    rank_label,
)
from logger_config import setup_logger

logger = setup_logger(__name__, 'weekly_stats.log')

WEEK_HOURS: int = 7 * 24
# Riot's own "hot streak" also starts at three.
MIN_STREAK: int = 3
TOP_N: int = 5


def weekly_progress(current: List[dict], previous: List[dict]) -> List[dict]:
    """What each player did in each queue this week. Players with no games are left out."""
    if not current:
        return []
    baselines = {(row['player_key'], row['queue_type']): row for row in previous}
    newest_scan = max(row['timestamp'] for row in current)

    progress = []
    for new in current:
        old = baselines.get((new['player_key'], new['queue_type']))
        # Someone who lost their ranked status keeps an old "latest" scan. Without
        # the age check, their final week would be reported forever.
        if old is None or newest_scan - new['timestamp'] > timedelta(hours=WEEK_HOURS):
            continue

        won = new['wins'] - old['wins']
        lost = new['losses'] - old['losses']
        if won < 0 or lost < 0:
            # New season: Riot restarts the counts and re-places everyone, so the
            # drop in rank is not something the player did.
            won, lost, lp_change = new['wins'], new['losses'], 0
        else:
            lp_change = (
                ladder_points(new['tier'], new['rank'], new['league_points'])
                - ladder_points(old['tier'], old['rank'], old['league_points'])
            )
        if won + lost == 0:
            continue

        progress.append({
            "player_key": new['player_key'],
            "summ_id": new['summ_id'],
            "queue": QUEUE_TYPES[new['queue_type']],
            "tier": rank_label(new['tier'], new['rank']),
            "lp": new['league_points'],
            "lp_change": lp_change,
            "wins": won,
            "losses": lost,
        })
    return progress


def _top(rows: List[dict], score) -> List[dict]:
    """The TOP_N highest scores. Ties broken by name so the order is stable."""
    return sorted(rows, key=lambda row: (-score(row), row['summ_id'].lower()))[:TOP_N]


def biggest_losers(progress: List[dict]) -> List[dict]:
    """Each player's worst queue, so nobody is listed twice."""
    worst: Dict[int, dict] = {}
    for row in progress:
        known = worst.get(row['player_key'])
        if row['lp_change'] < 0 and (known is None or row['lp_change'] < known['lp_change']):
            worst[row['player_key']] = row
    return _top(list(worst.values()), lambda row: -row['lp_change'])


def biggest_climbers(progress: List[dict], queue: str) -> List[dict]:
    climbers = [row for row in progress if row['queue'] == queue and row['lp_change'] > 0]
    return _top(climbers, lambda row: row['lp_change'])


def most_games(progress: List[dict]) -> List[dict]:
    """Solo/duo and flex added together, one row per player."""
    totals: Dict[int, dict] = {}
    for row in progress:
        player = totals.setdefault(
            row['player_key'], {"summ_id": row['summ_id'], "wins": 0, "losses": 0})
        player['wins'] += row['wins']
        player['losses'] += row['losses']
    return _top(list(totals.values()), lambda row: row['wins'] + row['losses'])


def fetch_streaks(db_connection: object) -> List[dict]:
    """Current run of only wins or only losses, for anyone who played this week.

    Scans are hourly, so a streak is read from how the win and loss counts moved
    between them. When both moved in the same hour the order of those games is
    unknown, and the streak is counted from after that hour: it can be reported
    shorter than it really is, never longer.
    """
    query = text("""
        WITH steps AS (
            SELECT player_key, queue_type, timestamp,
                   wins - LAG(wins) OVER scans AS won,
                   losses - LAG(losses) OVER scans AS lost
            FROM public.elo_history
            WINDOW scans AS (PARTITION BY player_key, queue_type ORDER BY timestamp)
        ),
        played AS (
            SELECT *,
                   CASE WHEN won > 0 AND lost = 0 THEN 'win'
                        WHEN lost > 0 AND won = 0 THEN 'loss'
                        ELSE 'mixed' END AS result
            FROM steps
            WHERE won <> 0 OR lost <> 0
        ),
        ordered AS (
            SELECT *, FIRST_VALUE(result) OVER recent AS latest_result
            FROM played
            WINDOW recent AS (PARTITION BY player_key, queue_type ORDER BY timestamp DESC)
        ),
        marked AS (
            SELECT *, BOOL_OR(result <> latest_result) OVER recent AS ended
            FROM ordered
            WINDOW recent AS (PARTITION BY player_key, queue_type ORDER BY timestamp DESC)
        )
        SELECT p.summ_id, m.queue_type, m.latest_result AS result, SUM(m.won + m.lost)::int AS games
        FROM marked m
        JOIN public.players p ON p.id = m.player_key
        WHERE NOT m.ended AND m.latest_result <> 'mixed'
        GROUP BY m.player_key, p.summ_id, m.queue_type, m.latest_result
        HAVING SUM(m.won + m.lost) >= :min_streak
           AND MAX(m.timestamp) >= (SELECT MAX(timestamp) FROM public.elo_history)
                                   - make_interval(hours => :hours)
    """)
    with db_connection.connect() as connection:
        rows = connection.execute(query, {"min_streak": MIN_STREAK, "hours": WEEK_HOURS}).mappings()
        return [{
            "summ_id": row['summ_id'],
            "queue": QUEUE_TYPES[row['queue_type']],
            "result": row['result'],
            "games": row['games'],
        } for row in rows]


def build_snapshot(progress: List[dict], streaks: List[dict]) -> dict:
    def longest(result: str) -> List[dict]:
        return _top([row for row in streaks if row['result'] == result], lambda row: row['games'])

    _, timestamp = get_current_date_time()
    return {
        "timestamp": timestamp,
        "win_streaks": longest('win'),
        "loss_streaks": longest('loss'),
        "losers": biggest_losers(progress),
        "climbers": {queue: biggest_climbers(progress, queue) for queue in QUEUE_TYPES.values()},
        "grinders": most_games(progress),
    }


def main() -> None:
    engine = config.get_engine()
    current_solo, current_flex, previous_solo, previous_flex = fetch_previous_elo(engine, WEEK_HOURS)
    progress = weekly_progress(current_solo + current_flex, previous_solo + previous_flex)
    snapshot = build_snapshot(progress, fetch_streaks(engine))

    # Only latest.json, unlike the other stages: nothing reads their dated copies,
    # and every hourly file uses up one of the volume's limited inodes.
    path = os.path.join(config.DATA_DIR, "weekly", "latest.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(snapshot, f, indent=2)
    logger.info(f"Weekly stats for {len(progress)} active player queues saved to {path}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        logger.error(f"Unhandled exception in main: {e}", exc_info=True)
        raise
