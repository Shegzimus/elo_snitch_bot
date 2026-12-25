"""The SQL that picks which scans to compare.

Needs a real Postgres, so it is skipped unless TEST_DATABASE_URL is set. Point it
at a throwaway database: the tests recreate the players and elo_history tables.
"""

import os
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text

from elo_check import save_scan
from elo_tracker import fetch_previous_elo

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

NOW = datetime(2026, 8, 9, 12, 0, 0)


@pytest.fixture
def engine():
    engine = create_engine(URL)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS elo_history, players"))
        connection.execute(text("CREATE TABLE players (id INT PRIMARY KEY, summ_id TEXT, puuid TEXT)"))
        connection.execute(text("""CREATE TABLE elo_history (timestamp TIMESTAMP, player_key INT,
            queue_type TEXT, tier TEXT, rank TEXT, league_points INT, wins INT, losses INT)"""))
        connection.execute(text("INSERT INTO players VALUES (1, 'one', 'p1'), (2, 'two', 'p2')"))
    yield engine
    engine.dispose()


def scan(player, hours_ago, lp, queue="RANKED_SOLO_5x5"):
    return {"timestamp": NOW - timedelta(hours=hours_ago), "player_key": player, "queue_type": queue,
            "tier": "GOLD", "rank": "I", "league_points": lp, "wins": 1, "losses": 1}


def lp(rows):
    return {row["summ_id"]: row["league_points"] for row in rows}


def test_baseline_is_the_newest_scan_at_least_12_hours_old(engine):
    save_scan([scan(1, h, 100 - h) for h in range(0, 49)], engine)
    current, _, previous, _ = fetch_previous_elo(engine)
    assert lp(current) == {"one": 100}
    assert lp(previous) == {"one": 88}


def test_gap_in_scanning_falls_back_to_the_last_scan_before_it(engine):
    save_scan([scan(1, 0, 90), scan(1, 1, 80), scan(1, 2000, 10), scan(1, 3000, 5)], engine)
    assert lp(fetch_previous_elo(engine)[2]) == {"one": 10}


def test_player_with_under_12_hours_of_history_uses_their_oldest_scan(engine):
    save_scan([scan(1, 0, 50), scan(1, 5, 40), scan(1, 11, 30)], engine)
    current, _, previous, _ = fetch_previous_elo(engine)
    assert lp(current) == {"one": 50}
    assert lp(previous) == {"one": 30}


def test_first_ever_scan_has_no_baseline(engine):
    save_scan([scan(1, 0, 50)], engine)
    current, _, previous, _ = fetch_previous_elo(engine)
    assert lp(current) == {"one": 50}
    assert previous == []


def test_queues_and_players_do_not_mix(engine):
    save_scan([scan(1, 0, 1), scan(1, 24, 2), scan(1, 0, 3, "RANKED_FLEX_SR"),
               scan(1, 24, 4, "RANKED_FLEX_SR"), scan(2, 0, 5), scan(2, 24, 6)], engine)
    solo, flex, old_solo, old_flex = fetch_previous_elo(engine)
    assert (lp(solo), lp(old_solo)) == ({"one": 1, "two": 5}, {"one": 2, "two": 6})
    assert (lp(flex), lp(old_flex)) == ({"one": 3}, {"one": 4})
