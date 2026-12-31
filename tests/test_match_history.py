"""!feeders: which games are fetched from Riot, and which ones count as feeding."""

from datetime import datetime

import pytest

import match_history
from grades import grade_score
from match_history import champion_name, collect_games, parse_game, worst_games

ENDED = datetime(2026, 12, 28, 13, 0, 0)
SINCE = datetime(2026, 12, 27, 14, 0, 0)
ONE, TWO = ({"id": n, "summ_id": f"p{n}", "puuid": f"u{n}"} for n in (1, 2))


def match(*puuids, queue=420, remake=False):
    return {"info": {
        "queueId": queue, "gameDuration": 1591, "gameEndTimestamp": int(ENDED.timestamp() * 1000),
        "participants": [{"puuid": p, "championName": "Ivern", "kills": 1, "deaths": 6, "assists": 2,
                          "win": False, "gameEndedInEarlySurrender": remake} for p in puuids]}}


def riot(ids, matches):
    """A stand-in for the Riot API that records what was asked for."""
    calls = []

    def get(path, params=None):
        calls.append(path)
        return ids.get(path.split("/")[1]) if path.startswith("by-puuid/") else matches.get(path)
    return get, calls


def game(key, kills, deaths, assists, match_id="m", **extra):
    return {"match_id": match_id, "player_key": key, "summ_id": f"p{key}", "queue_type": "RANKED_SOLO_5x5",
            "champion": "Lux", "kills": kills, "deaths": deaths, "assists": assists, "won": False,
            "duration_seconds": 1500, **extra}


def test_parse_game_reads_the_right_player():
    row = parse_game("m1", match("someone", "u1"), ONE)
    assert row == {"match_id": "m1", "player_key": 1, "queue_type": "RANKED_SOLO_5x5", "champion": "Ivern",
                   "kills": 1, "deaths": 6, "assists": 2, "won": False, "duration_seconds": 1591, "ended_at": ENDED,
                   "role": None, "stats": None}  # An old game without the numbers for a grade.


def test_parse_game_keeps_the_role_and_what_a_grade_needs():
    numbers = {"totalMinionsKilled": 150, "neutralMinionsKilled": 10, "totalDamageDealtToChampions": 9000,
               "damageDealtToTurrets": 1, "damageDealtToEpicMonsters": 2, "visionScore": 3, "timeCCingOthers": 4}
    full = match("someone", "u1", "enemy")
    for player, team in zip(full["info"]["participants"], (100, 100, 200)):
        player.update(numbers, teamId=team, teamPosition="BOTTOM")
    row = parse_game("m1", full, ONE)
    assert (row["role"], row["stats"]["team_kills"], row["stats"]["damage_share"]) == ("adc", 2, 0.5)
    assert 0 <= grade_score(row["role"], row["stats"]) <= 100


def test_remakes_and_other_queues_are_ignored():
    assert parse_game("m", match("u1", remake=True), ONE) is None
    assert parse_game("m", match("u1", queue=450), ONE) is None


def test_new_games_are_fetched_oldest_first_and_stored_ones_skipped():
    get, calls = riot({"u1": ["m3", "m2", "m1"]}, {"m2": match("u1"), "m3": match("u1")})
    games = collect_games([ONE], {1: {"m1"}}, SINCE, get)
    assert [g["match_id"] for g in games] == ["m2", "m3"]
    assert calls == ["by-puuid/u1/ids", "m2", "m3"]


def test_a_shared_game_is_fetched_once_and_counts_for_both():
    get, calls = riot({"u1": ["m1"], "u2": ["m1"]}, {"m1": match("u1", "u2")})
    assert [g["player_key"] for g in collect_games([ONE, TWO], {}, SINCE, get)] == [1, 2]
    assert calls.count("m1") == 1


def test_requests_stop_at_the_cap(monkeypatch):
    monkeypatch.setattr(match_history, "MAX_REQUESTS", 3)
    get, calls = riot({"u1": ["m3", "m2", "m1"], "u2": []}, {m: match("u1") for m in ("m1", "m2", "m3")})
    assert [g["match_id"] for g in collect_games([ONE, TWO], {}, SINCE, get)] == ["m1", "m2"]
    assert len(calls) == 3


def test_a_failed_game_does_not_let_a_newer_one_be_stored():
    get, _ = riot({"u1": ["m3", "m2", "m1"]}, {"m1": match("u1"), "m3": match("u1")})
    assert [g["match_id"] for g in collect_games([ONE], {}, SINCE, get)] == ["m1"]


def test_every_request_failing_raises_but_nothing_to_do_does_not():
    get, _ = riot({}, {})
    with pytest.raises(RuntimeError, match="RIOT_API_KEY"):
        collect_games([ONE, TWO], {}, SINCE, get)
    assert collect_games([], {}, SINCE, get) == []


def test_feeding_needs_a_bad_kda_and_enough_deaths():
    games = [game(1, 0, 4, 0), game(2, 2, 5, 2), game(3, 3, 8, 3), game(4, 0, 5, 0)]
    # 0/4/0 has too few deaths and 2/5/2 is exactly 0.8.
    assert [(g["summ_id"], g["kda"]) for g in worst_games(games)] == [("p4", 0.0), ("p3", 0.75)]


def test_each_player_is_listed_once_with_their_worst_game():
    [row] = worst_games([game(1, 2, 8, 2, "a"), game(1, 1, 11, 3, "b"), game(1, 5, 5, 0, "c")])
    assert (row["kills"], row["deaths"], row["assists"], row["kda"], row["minutes"]) == (1, 11, 3, 0.36, 25)


def test_worst_five_with_ties_broken_by_deaths():
    rows = worst_games([game(n, 0, 4 + n, 0) for n in range(1, 8)])
    assert [row["deaths"] for row in rows] == [11, 10, 9, 8, 7]


def test_champion_names_are_readable():
    names = ["MissFortune", "JarvanIV", "KSante", "MonkeyKing", "FiddleSticks", "Lux"]
    assert [champion_name(n) for n in names] == [
        "Miss Fortune", "Jarvan IV", "KSante", "Wukong", "Fiddlesticks", "Lux"]
