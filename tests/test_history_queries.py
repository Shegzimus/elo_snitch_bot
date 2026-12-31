"""The SQL that compares scans, finds streaks and decides whose games to fetch.

Needs a real Postgres, so it is skipped unless TEST_DATABASE_URL is set. Point it
at a throwaway database: the tests recreate players, elo_history and matches.
"""

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from elo_check import save_scan
from elo_tracker import fetch_previous_elo
from match_history import fetch_due_players, fetch_games, save_games
from weekly_stats import fetch_streaks

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

NOW = datetime(2026, 8, 9, 12, 0, 0)
MIGRATIONS = Path(__file__).parents[1] / "sql/migrations"


@pytest.fixture
def engine():
    engine = create_engine(URL)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS matches, elo_history, players"))
        connection.execute(text("CREATE TABLE players (id INT PRIMARY KEY, summ_id TEXT, puuid TEXT)"))
        connection.execute(text("""CREATE TABLE elo_history (timestamp TIMESTAMP, player_key INT,
            queue_type TEXT, tier TEXT, rank TEXT, league_points INT, wins INT, losses INT)"""))
        connection.execute(text("INSERT INTO players VALUES (1, 'one', 'p1'), (2, 'two', 'p2')"))
        for name in ("003_create_matches.sql", "007_add_match_stats.sql", "007_add_match_stats.sql"):  # Re-runnable.
            connection.execute(text((MIGRATIONS / name).read_text()))
    yield engine
    engine.dispose()


def scan(player, hours_ago, lp, queue="RANKED_SOLO_5x5", wins=1, losses=1):
    return {"timestamp": NOW - timedelta(hours=hours_ago), "player_key": player, "queue_type": queue,
            "tier": "GOLD", "rank": "I", "league_points": lp, "wins": wins, "losses": losses}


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


def test_comparison_period_can_be_changed(engine):
    save_scan([scan(1, 0, 90), scan(1, 12, 80), scan(1, 168, 10)], engine)
    assert lp(fetch_previous_elo(engine, 168)[2]) == {"one": 10}


def record(*counts, player=1, newest=0):
    """Hourly scans from (wins, losses) pairs, oldest first."""
    return [scan(player, newest + len(counts) - 1 - i, 0, wins=w, losses=l) for i, (w, l) in enumerate(counts)]


def streaks(engine):
    return {row["summ_id"]: (row["result"], row["games"]) for row in fetch_streaks(engine)}


def test_streak_counts_back_to_the_last_opposite_result(engine):
    # Two games in one hour count twice; hours without games do not end a streak.
    save_scan(record((5, 5), (6, 5), (6, 6), (6, 8), (6, 8), (6, 9)), engine)
    assert streaks(engine) == {"one": ("loss", 4)}


def test_streak_starts_after_an_hour_with_both_results(engine):
    save_scan(record((0, 0), (3, 0), (4, 1), (7, 1)), engine)
    assert streaks(engine) == {"one": ("win", 3)}


def test_no_streak_when_the_latest_hour_had_both_results(engine):
    save_scan(record((0, 0), (5, 0), (6, 1)), engine)
    assert streaks(engine) == {}


def test_short_and_stale_streaks_are_left_out(engine):
    save_scan(record((0, 0), (2, 0)) + record((0, 0), (9, 0), player=2, newest=200), engine)
    assert streaks(engine) == {}


def test_season_reset_ends_a_streak(engine):
    save_scan(record((50, 40), (55, 40), (0, 0), (3, 0)), engine)
    assert streaks(engine) == {"one": ("win", 3)}


def stored_game(hours_ago, player=1, match_id="m1"):
    return {"match_id": match_id, "player_key": player, "queue_type": "RANKED_SOLO_5x5", "champion": "Lux",
            "kills": 0, "deaths": 5, "assists": 0, "won": False, "duration_seconds": 1500,
            "ended_at": NOW - timedelta(hours=hours_ago), "role": "mid", "stats": {"cs": 180} if player == 1 else None}


def due(engine):
    return [row["summ_id"] for row in fetch_due_players(engine, NOW - timedelta(hours=24))]


def test_only_players_whose_record_changed_in_the_window_are_due(engine):
    save_scan(record((5, 5), (5, 5)) + record((5, 5), (5, 6), player=2), engine)
    assert due(engine) == ["two"]


def test_an_old_game_is_not_due(engine):
    save_scan(record((5, 5), (5, 6), newest=30), engine)
    assert due(engine) == []


def test_player_stays_due_until_a_game_that_recent_is_stored(engine):
    save_scan(record((5, 5), (5, 6), (5, 6)), engine)  # The game ended 1 to 2 hours ago.
    save_games(engine, [stored_game(3)])
    assert due(engine) == ["one"]
    save_games(engine, [stored_game(1.5, match_id="m2")])
    assert due(engine) == []


def test_saving_a_game_twice_keeps_one_row(engine):
    save_games(engine, [stored_game(1), stored_game(1, player=2)])
    save_games(engine, [stored_game(1)])
    save_games(engine, [])
    assert sorted(row["summ_id"] for row in fetch_games(engine, NOW - timedelta(hours=24))) == ["one", "two"]
    assert fetch_games(engine, NOW) == []
    assert {row["summ_id"]: row["stats"] for row in fetch_games(engine, NOW - timedelta(hours=24))} == {
        "one": {"cs": 180}, "two": None}
