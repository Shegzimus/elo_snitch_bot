"""Scrims: reading replays, refusing what is not a scrim, and counting each game once.

The database tests need TEST_DATABASE_URL, like test_history_queries.py.
"""

import json
import os
import struct
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

import links
import scrims
from scrims import (RejectedReplay, check_is_custom, fetch_scrims, import_replay, match_id_from,
                    parse_scrim, player_summaries, read_stats, scoreboard)

MIGRATIONS = Path(__file__).parents[1] / "sql/migrations"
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
        "TEAM_POSITION": ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")[n % 5], "VISION_SCORE": "30",
        "TOTAL_DAMAGE_DEALT_TO_TURRETS": "5000", "TOTAL_DAMAGE_DEALT_TO_EPIC_MONSTERS": "1000", "WARD_KILLED": "2",
        "NEUTRAL_MINIONS_KILLED_ENEMY_JUNGLE": "3", "VISION_WARDS_BOUGHT_IN_GAME": "1", "TIME_CCING_OTHERS": "10",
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


def test_aram_is_refused():
    aram = lobby({n: {"NEUTRAL_MINIONS_KILLED": "0", "TEAM_POSITION": ""} for n in range(10)})
    with pytest.raises(RejectedReplay, match="ARAM"):
        parse_scrim("EUW1_1", aram)


@pytest.mark.parametrize("bots", [
    {3: {"PUUID": ""}}, {3: {"PUUID": "00000000-0000-0000-0000-000000000000"}}, {3: {"PUUID": "same"}, 4: {"PUUID": "same"}}])
def test_games_with_bots_are_refused(bots):
    with pytest.raises(RejectedReplay, match="bots"):
        parse_scrim("EUW1_1", lobby(bots))


def test_fingerprint_follows_the_result_not_the_file():
    original = parse_scrim("EUW1_1", lobby())["fingerprint"]
    assert parse_scrim("EUW1_2", lobby()[::-1][5:] + lobby()[5:])["fingerprint"] == original
    assert parse_scrim("EUW1_1", lobby({0: {"GOLD_EARNED": "10001"}}))["fingerprint"] != original


def test_names_cannot_break_the_message():
    scrim = parse_scrim("EUW1_1", lobby({0: {"RIOT_ID_GAME_NAME": "*A*\n_b_"}, 1: {"RIOT_ID_GAME_NAME": "**"}}))
    assert [p["riot_name"] for p in scrim["players"][:2]] == ["Ab", "Unknown"]


@pytest.mark.parametrize("status, info, refusal", [
    (404, None, None), (200, {"tournamentCode": "EUW-1"}, None), (200, {}, "not a custom lobby"),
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

def stored(changes=None, match_id="EUW1_1", score=None):
    """A scrim as fetch_scrims() returns it, as far as the reports without roles need."""
    scrim = parse_scrim(match_id, lobby(changes))
    players = [{**p, "minutes": 30, "grade_score": score} for p in scrim["players"]]
    return {**scrim, "players": players, "uploaded_at": datetime(2026, 12, 29)}


def test_scoreboard_picks_the_best_and_the_feeder():
    board = scoreboard(stored({
        2: {"NUM_DEATHS": "11", "CHAMPIONS_KILLED": "4", "ASSISTS": "2", "SKIN": "MissFortune"},
        7: {"NUM_DEATHS": "0"}, 8: {"TOTAL_DAMAGE_DEALT_TO_CHAMPIONS": "30000"}}))
    assert (board["minutes"], board["best"]["name"], board["best"]["kda"]) == (30, "P7", 8.0)
    assert (board["feeder"]["name"], board["feeder"]["champion"], board["feeder"]["kda"]) == ("P2", "Miss Fortune", 0.55)
    assert board["players"][0]["name"] == "P8"
    assert scoreboard(stored())["feeder"] is None


def test_summary_adds_up_every_scrim_of_a_person():
    newer = stored({0: {"RIOT_ID_GAME_NAME": "New name", "CHAMPIONS_KILLED": "0"}}, "EUW1_2", score=95)
    older = stored({0: {"WIN": "Win", "TEAM": "200", "SKIN": "Ahri"}, 5: {"WIN": "Fail", "TEAM": "100"}}, score=55)
    # The older game was uploaded later, as with a backlog.
    newer["uploaded_at"], older["uploaded_at"] = datetime(2026, 12, 29), datetime(2027, 1, 3)
    summary = next(s for s in player_summaries([newer, older]) if s["name"] == "New name")
    assert summary == {"puuid": "id0", "name": "New name", "since": "2026/12/29", "games": 2, "wins": 1, "losses": 1, "win_rate": 50, "grade": "A", "kda": 1.5,
                       "damage_share": 0.2, "cs_per_minute": 6.0,
                       "champions": [{"name": "Lux", "games": 1}, {"name": "Ahri", "games": 1}]}


def test_opted_out_players_are_not_shown(monkeypatch):
    monkeypatch.setattr(scrims, "OPTED_OUT", {"p0"})
    scrim = stored()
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
        connection.execute(text("DROP TABLE IF EXISTS links, scrim_players, scrims"))
        for _ in range(2):  # Re-runnable.
            for name in ("004_create_scrims.sql", "005_create_links.sql"):
                connection.execute(text((MIGRATIONS / name).read_text()))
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
    assert {s["since"] for s in snapshot["players"]} == {datetime.now().strftime("%Y/%m/%d")}
    assert snapshot["total"] == 1 and {s["games"] for s in snapshot["players"]} == {1}


def test_scrims_are_listed_by_game_number_not_upload_order(engine, tmp_path):
    for number in (300000, 1000000, 200000):
        path = write_replay(tmp_path / "a", lobby({0: {"GOLD_EARNED": str(number)}}))
        assert import_replay(engine, path, f"EUW1-{number}.rofl")["status"] == "saved"
    assert [s["match_id"] for s in fetch_scrims(engine)] == ["EUW1_1000000", "EUW1_300000", "EUW1_200000"]


def test_snapshot_has_the_day_of_the_first_upload(engine, tmp_path):
    first_upload = lambda: json.loads((tmp_path / "data/scrims/latest.json").read_text())["first_upload"]
    scrims.write_snapshot(engine)
    assert first_upload() is None
    upload(engine, tmp_path, 1000001)
    with engine.begin() as connection:
        connection.execute(text("UPDATE scrims SET uploaded_at = '2026-12-28 23:59'"))
    upload(engine, tmp_path, 1000002, {0: {"GOLD_EARNED": "1"}})
    assert first_upload() == "2026-12-28"


def test_grades_reach_the_reply_and_the_snapshot(engine, tmp_path):
    great = {"CHAMPIONS_KILLED": "20", "NUM_DEATHS": "0", "TOTAL_DAMAGE_DEALT_TO_CHAMPIONS": "90000", "MINIONS_KILLED": "350"}
    awful = {"CHAMPIONS_KILLED": "0", "ASSISTS": "1", "NUM_DEATHS": "15", "TOTAL_DAMAGE_DEALT_TO_CHAMPIONS": "4000", "MINIONS_KILLED": "60"}
    path = write_replay(tmp_path / "a", lobby({2: great, 7: awful, 8: {"TEAM_POSITION": ""}}))
    board = import_replay(engine, path, NAME)["scrim"]
    grades = {p["name"]: p["grade"] for p in board["players"]}
    assert (grades["P2"], grades["P7"], grades["P8"]) == ("S+", "D", None)  # P2 lost, which does not matter.
    snapshot = json.loads((tmp_path / "data/scrims/latest.json").read_text())
    assert snapshot["recent"][0] == board
    assert {p["name"]: p["grade"] for p in snapshot["players"]} == grades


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


def test_roles_compare_with_the_opponents_actually_faced(engine, tmp_path):
    # P0 plays top three times against P5; P5 misses the third, when P9 fills in.
    upload(engine, tmp_path, 1000001, {0: {"TOTAL_DAMAGE_DEALT_TO_TURRETS": "9000"}, 5: {"TOTAL_DAMAGE_DEALT_TO_TURRETS": "1000"}})
    upload(engine, tmp_path, 1000002, {0: {"TOTAL_DAMAGE_DEALT_TO_TURRETS": "9000", "GOLD_EARNED": "2"}, 5: {"TOTAL_DAMAGE_DEALT_TO_TURRETS": "1000"}})
    roles = lambda: json.loads((tmp_path / "data/scrims/latest.json").read_text())["roles"]
    assert set(roles()) == set(scrims.ROLE_STATS) and not any(roles().values())
    upload(engine, tmp_path, 1000003, {0: {"TOTAL_DAMAGE_DEALT_TO_TURRETS": "3000", "GOLD_EARNED": "3"}, 5: {"TEAM_POSITION": "UTILITY"},
                                       9: {"TEAM_POSITION": "TOP", "TOTAL_DAMAGE_DEALT_TO_TURRETS": "4000"}})
    assert [row["name"] for row in roles()["top"]] == ["P0"]  # P5 and P9 have too few games there.
    top = roles()["top"][0]
    assert (top["wins"], top["losses"], top["win_rate"]) == (0, 3, 0)
    assert top["stats"][0] == {"label": "Turret damage", "value": "7.0k", "opponents": "2.0k"}
    assert [row["name"] for row in roles()["jungle"]] == ["P6", "P1"]  # Winners first.
    assert [s["value"] for s in roles()["jungle"][0]["stats"]] == ["1.0k", "40%", "3.0"]
    assert [s["value"] for s in roles()["mid"][0]["stats"]] == ["667", "2.0", "40%"]
    assert [s["value"] for s in roles()["adc"][0]["stats"]] == ["667", "20%", "6.0"]
    assert [s["value"] for s in roles()["support"][0]["stats"]] == ["1.0", "2.0", "1.0", "10 s"]


def test_role_without_visible_opponents_has_no_comparison(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(scrims, "OPTED_OUT", {"p5"})
    for number in (1000001, 1000002, 1000003):
        upload(engine, tmp_path, number, {0: {"GOLD_EARNED": str(number)}})
    [top] = json.loads((tmp_path / "data/scrims/latest.json").read_text())["roles"]["top"]
    assert top["name"] == "P0" and top["stats"][0]["opponents"] is None


# --- links ---------------------------------------------------------------------

ME, YOU = "111@lid", "222@lid"


@pytest.fixture
def riot(monkeypatch):
    """Riot's account lookup. Set `riot.status`, and see in `riot.urls` what was asked."""
    class Riot:
        status, urls = 200, []

        def get(self, url, **kwargs):
            self.urls.append(url)
            self.status_code = self.status
            return self

        def json(self):
            return {"gameName": "Late Comer", "tagLine": "EUW"}
    fake = Riot()
    fake.urls = []
    monkeypatch.setattr(links.requests, "get", fake.get)
    monkeypatch.setattr(links.config, "riot_headers", dict)
    return fake


def upload(engine, tmp_path, number=8089499538, changes=None):
    assert import_replay(engine, write_replay(tmp_path / "a", lobby(changes)), f"EUW1-{number}.rofl")["status"] == "saved"


def snapshot_links(tmp_path):
    return json.loads((tmp_path / "data/scrims/latest.json").read_text())["links"]


def test_riot_id_needs_a_name_and_a_tag():
    assert links.parse_riot_id(" Lord Loyesco # EUW\u2069") == ("Lord Loyesco", "EUW")
    for riot_id in ("", "Shegz", "#EUW", "Shegz#", "#"):
        with pytest.raises(links.RejectedLink, match="full Riot ID"):
            links.parse_riot_id(riot_id)


def test_linking_a_scrim_player_needs_no_riot_request(engine, tmp_path, riot):
    upload(engine, tmp_path)
    assert links.run(engine, "link", ME, "p3#euw") == {"status": "linked", "name": "P3#EUW"}
    assert snapshot_links(tmp_path) == {ME: {"name": "P3", "puuid": "id3"}}
    assert riot.urls == []


def test_linking_before_the_first_scrim_works_once_one_is_stored(engine, tmp_path, riot):
    assert links.run(engine, "link", ME, "late comer#euw")["name"] == "Late Comer#EUW"
    assert riot.urls[0].endswith("/by-riot-id/late%20comer/euw")
    assert snapshot_links(tmp_path) == {ME: {"name": "Late Comer", "puuid": None}}
    upload(engine, tmp_path, changes={3: {"RIOT_ID_GAME_NAME": "Late Comer"}})
    assert snapshot_links(tmp_path)[ME]["puuid"] == "id3"


def test_a_link_survives_a_name_change_and_blocks_a_second_claim(engine, tmp_path, riot):
    upload(engine, tmp_path, 1000001)
    links.run(engine, "link", ME, "P3#EUW")
    upload(engine, tmp_path, 1000002, {3: {"RIOT_ID_GAME_NAME": "Renamed", "GOLD_EARNED": "1"}})
    assert snapshot_links(tmp_path)[ME]["puuid"] == "id3"
    for riot_id in ("P3#EUW", "Renamed#EUW"):
        assert "already linked" in links.run(engine, "link", YOU, riot_id)["reason"]
    assert links.run(engine, "link", ME, "Renamed#EUW")["status"] == "linked"


def test_relinking_replaces_and_frees_the_old_account(engine, tmp_path, riot):
    upload(engine, tmp_path)
    links.run(engine, "link", ME, "P3#EUW")
    links.run(engine, "link", ME, "P4#EUW")
    assert links.run(engine, "link", YOU, "P3#EUW")["status"] == "linked"
    assert {k: v["puuid"] for k, v in snapshot_links(tmp_path).items()} == {ME: "id4", YOU: "id3"}


def test_a_claim_is_refused_without_any_scrims(engine, riot):
    links.run(engine, "link", ME, "Late Comer#EUW")
    assert "already linked" in links.run(engine, "link", YOU, "late comer#euw")["reason"]


@pytest.mark.parametrize("status, reason", [(404, "no account called"), (401, "expired"), (503, "expired")])
def test_unknown_accounts_are_not_linked(engine, riot, status, reason):
    riot.status = status
    assert reason in links.run(engine, "link", ME, "Nobody#EUW")["reason"]
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM links")).scalar() == 0


def test_unlinking(engine, tmp_path, riot):
    upload(engine, tmp_path)
    links.run(engine, "link", ME, "P3#EUW")
    assert "not linked" in links.run(engine, "unlink", YOU)["reason"]
    assert links.run(engine, "unlink", ME) == {"status": "unlinked", "name": "P3#EUW"}
    assert snapshot_links(tmp_path) == {}
    links.run(engine, "link", YOU, "P3#EUW")
    assert links.run(engine, "unlink-account", "p3#euw")["status"] == "unlinked"
    assert "Nobody is linked" in links.run(engine, "unlink-account", "p3#euw")["reason"]
