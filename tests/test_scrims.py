"""Scrims: reading replays, refusing what is not a scrim, and counting each game once.

The database tests need TEST_DATABASE_URL, like test_history_queries.py.
"""

import json
import os
import struct
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

import scrims
from scrims import (RejectedReplay, check_is_custom, fetch_scrims, import_replay, match_id_from,
                    parse_scrim, player_summaries, read_stats, scoreboard)

SQL = Path(__file__).parents[1] / "sql/migrations/004_create_scrims.sql"
NAME = "EUW1-8089499538.rofl"


def player(n, **changes):
    """Player n of 10: 0-4 are blue and lose, 5-9 are red and win. All values are text, as in a replay."""
    blue = n < 5
    return {**{
        "PUUID": f"id{n}", "RIOT_ID_GAME_NAME": f"P{n}", "RIOT_ID_TAG_LINE": "EUW", "TEAM": "100" if blue else "200",
        "WIN": "Fail" if blue else "Win", "SKIN": "Lux", "CHAMPIONS_KILLED": "4", "NUM_DEATHS": "4", "ASSISTS": "4",
        "MINIONS_KILLED": "150", "NEUTRAL_MINIONS_KILLED": "30", "GOLD_EARNED": "10000",
        "TOTAL_DAMAGE_DEALT_TO_CHAMPIONS": "20000", "TOTAL_TIME_SPENT_DEAD": "100", "TIME_PLAYED": "1800",
        "FRIENDLY_TURRET_LOST": "9" if blue else "2", "DRAGON_KILLS": "0", "BARON_KILLS": "0",
    }, **changes}


def lobby(changes=None):
    return [player(n, **(changes or {}).get(n, {})) for n in range(10)]


def write_replay(path, stats, recording=b"\x00" * 500):
    footer = json.dumps({"gameLength": 1, "statsJson": json.dumps(stats)}).encode()
    path.write_bytes(b"RIOT\x02\x00" + recording + footer + struct.pack("<I", len(footer)))
    return str(path)


# --- reading -------------------------------------------------------------------

def test_match_id_survives_the_names_phones_and_browsers_give():
    for name in (NAME, "EUW1-8089499538 (1).rofl", "euw1_8089499538.ROFL"):
        assert match_id_from(name) == "EUW1_8089499538"
    for name in ("scrim.rofl", "EUW1-.rofl", ""):
        with pytest.raises(RejectedReplay, match="original name"):
            match_id_from(name)


def test_reads_the_stats_at_the_end_of_the_file(tmp_path):
    assert read_stats(write_replay(tmp_path / "a.rofl", lobby())) == lobby()


@pytest.mark.parametrize("content", [
    b"", b"RIOT", b"not a replay at all", b"RIOT" + b"\xff" * 50, b"RIOT{}\x02\x00\x00\x00",
    b"RIOT" + b"\x00" * 20 + b"{bad\x04\x00\x00\x00"])
def test_broken_files_are_refused(tmp_path, content):
    path = tmp_path / "a.rofl"
    path.write_bytes(content)
    with pytest.raises(RejectedReplay, match="Could not read"):
        read_stats(str(path))


def test_parse_scrim_adds_up_each_side():
    scrim = parse_scrim("EUW1_1", lobby({0: {"TOTAL_DAMAGE_DEALT_TO_CHAMPIONS": "80000"}, 5: {"DRAGON_KILLS": "3"}}))
    assert (scrim["winner"], scrim["duration_seconds"]) == ("red", 1800)
    assert scrim["teams"]["red"] == {"kills": 20, "gold": 50000, "towers": 9, "dragons": 3, "barons": 0}
    assert scrim["teams"]["blue"]["towers"] == 2
    first = scrim["players"][0]
    assert (first["team"], first["won"], first["cs"], first["damage_share"]) == ("blue", False, 180, 0.5)


def test_games_that_are_not_scrims_are_refused():
    with pytest.raises(RejectedReplay, match="5v5"):
        parse_scrim("EUW1_1", lobby()[:9])
    with pytest.raises(RejectedReplay, match="remake"):
        parse_scrim("EUW1_1", lobby({0: {"TIME_PLAYED": "80"}}))
    missing = lobby()
    del missing[3]["GOLD_EARNED"]
    with pytest.raises(RejectedReplay, match="Could not read"):
        parse_scrim("EUW1_1", missing)


def test_fingerprint_follows_the_result_not_the_file():
    original = parse_scrim("EUW1_1", lobby())["fingerprint"]
    assert parse_scrim("EUW1_2", lobby()[::-1][5:] + lobby()[5:])["fingerprint"] == original
    assert parse_scrim("EUW1_1", lobby({0: {"GOLD_EARNED": "10001"}}))["fingerprint"] != original


def test_names_cannot_break_the_message():
    scrim = parse_scrim("EUW1_1", lobby({0: {"RIOT_ID_GAME_NAME": "*A*\n_b_"}, 1: {"RIOT_ID_GAME_NAME": "**"}}))
    assert [p["riot_name"] for p in scrim["players"][:2]] == ["Ab", "Unknown"]


@pytest.mark.parametrize("status, info, refusal", [
    (404, None, None), (200, {"tournamentCode": "EUW-1"}, None), (200, {}, "matchmade"),
    (401, None, "expired"), (503, None, "expired")])
def test_only_custom_lobbies_are_accepted(monkeypatch, status, info, refusal):
    class Response:
        status_code = status

        def json(self):
            return {"info": info}
    monkeypatch.setattr(scrims.requests, "get", lambda *args, **kwargs: Response())
    monkeypatch.setattr(scrims.config, "riot_headers", dict)
    if refusal:
        with pytest.raises(RejectedReplay, match=refusal):
            check_is_custom("EUW1_1")
    else:
        check_is_custom("EUW1_1")


# --- reports -------------------------------------------------------------------

def test_scoreboard_picks_the_best_and_the_feeder():
    board = scoreboard(parse_scrim("EUW1_1", lobby({
        2: {"NUM_DEATHS": "11", "CHAMPIONS_KILLED": "4", "ASSISTS": "2", "SKIN": "MissFortune"},
        7: {"NUM_DEATHS": "0"}, 8: {"TOTAL_DAMAGE_DEALT_TO_CHAMPIONS": "30000"}})))
    assert (board["minutes"], board["best"]["name"], board["best"]["kda"]) == (30, "P7", 8.0)
    assert (board["feeder"]["name"], board["feeder"]["champion"], board["feeder"]["kda"]) == ("P2", "Miss Fortune", 0.55)
    assert board["players"][0]["name"] == "P8"
    assert scoreboard(parse_scrim("EUW1_1", lobby()))["feeder"] is None


def test_summary_adds_up_every_scrim_of_a_person():
    newer = parse_scrim("EUW1_2", lobby({0: {"RIOT_ID_GAME_NAME": "New name", "CHAMPIONS_KILLED": "0"}}))
    older = parse_scrim("EUW1_1", lobby({0: {"WIN": "Win", "TEAM": "200", "SKIN": "Ahri"},
                                         5: {"WIN": "Fail", "TEAM": "100"}}))
    summary = next(s for s in player_summaries([newer, older]) if s["name"] == "New name")
    assert summary == {"name": "New name", "games": 2, "wins": 1, "losses": 1, "win_rate": 50, "kda": 1.5,
                       "damage_share": 0.2, "cs_per_minute": 6.0,
                       "champions": [{"name": "Lux", "games": 1}, {"name": "Ahri", "games": 1}]}


def test_opted_out_players_are_not_shown(monkeypatch):
    monkeypatch.setattr(scrims, "OPTED_OUT", {"p0"})
    scrim = parse_scrim("EUW1_1", lobby())
    assert len(scoreboard(scrim)["players"]) == 9 and scoreboard(scrim)["teams"]["blue"]["kills"] == 20
    assert "P0" not in [s["name"] for s in player_summaries([scrim])]


# --- database ------------------------------------------------------------------

@pytest.fixture
def engine(monkeypatch, tmp_path):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS scrim_players, scrims"))
        for _ in range(2):  # Re-runnable.
            connection.execute(text(SQL.read_text()))
    monkeypatch.setattr(scrims.config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(scrims, "check_is_custom", lambda match_id: None)
    yield engine
    engine.dispose()


def test_one_game_counts_once_however_it_is_uploaded(engine, tmp_path):
    first = write_replay(tmp_path / "a", lobby())
    # Someone else's download: same result, different recording.
    second = write_replay(tmp_path / "b", lobby(), recording=b"\x01" * 900)
    assert import_replay(engine, first, NAME)["status"] == "saved"
    for path, name in ((first, NAME), (second, NAME), (second, "EUW1-8089499538 (1).rofl"), (second, "EUW1-9999999999.rofl")):
        assert import_replay(engine, path, name) == {"status": "duplicate", "match_id": "EUW1_8089499538"}

    snapshot = json.loads((tmp_path / "data/scrims/latest.json").read_text())
    assert snapshot["total"] == 1 and {s["games"] for s in snapshot["players"]} == {1}


def test_scrims_are_listed_by_game_number_not_upload_order(engine, tmp_path):
    for number in (300000, 1000000, 200000):
        path = write_replay(tmp_path / "a", lobby({0: {"GOLD_EARNED": str(number)}}))
        assert import_replay(engine, path, f"EUW1-{number}.rofl")["status"] == "saved"
    assert [s["match_id"] for s in fetch_scrims(engine)] == ["EUW1_1000000", "EUW1_300000", "EUW1_200000"]


def test_a_refused_replay_is_not_stored(engine, tmp_path):
    path = write_replay(tmp_path / "a", lobby()[:4])
    assert import_replay(engine, path, NAME)["status"] == "rejected"
    assert fetch_scrims(engine) == []


def test_full_stats_are_kept_except_for_opted_out_players(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(scrims, "OPTED_OUT", {"p0"})
    import_replay(engine, write_replay(tmp_path / "a", lobby()), NAME)
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT puuid, raw_stats FROM scrim_players ORDER BY puuid")).all()
    assert [row.puuid for row in rows] == [f"id{n}" for n in range(1, 10)]
    assert rows[0].raw_stats == player(1)
