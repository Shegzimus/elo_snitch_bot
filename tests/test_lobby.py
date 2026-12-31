"""!lobby, !roles and !today: who is meant, and what is saved. Needs TEST_DATABASE_URL."""

import json
import os
from collections import Counter
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text

import links
import lobby
import ranks
import scrims
from test_scrims import MIGRATIONS, lobby as replay_players, write_replay

NAMES = [f"P{n}" for n in range(10)]


@pytest.fixture
def engine(monkeypatch, tmp_path):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text(
            "DROP TABLE IF EXISTS lobbies, guest_ranks, links, scrim_players, scrims, matches, elo_history, players"))
        connection.execute(text("CREATE TABLE players (id INT PRIMARY KEY, summ_id TEXT, player_tag TEXT, puuid TEXT)"))
        connection.execute(text("""CREATE TABLE elo_history (timestamp TIMESTAMP, player_key INT, queue_type TEXT,
            tier TEXT, rank TEXT, league_points INT, wins INT, losses INT)"""))
        for name in ("004_create_scrims.sql", "005_create_links.sql", "006_create_lobbies.sql", "006_create_lobbies.sql"):
            connection.execute(text((MIGRATIONS / name).read_text()))
        # P0 to P8 are on the sheet, and so is a stranger who shares part of a name.
        for n, name in enumerate(NAMES[:9] + ["Peter", "Petra"]):
            connection.execute(text("INSERT INTO players VALUES (:id, :name, '#EUW')"), {"id": n, "name": name})
        for n in range(9):
            for queue, tier in (("RANKED_FLEX_SR", "IRON"), ("RANKED_SOLO_5x5", "GOLD")):
                connection.execute(text("INSERT INTO elo_history VALUES (:at, :id, :queue, :tier, 'I', 50, 1, 1)"),
                                   {"at": datetime.now(), "id": n, "queue": queue, "tier": tier})
    monkeypatch.setattr(scrims.config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(scrims, "check_is_custom", lambda match_id: None)
    asked = []
    engine.asked = asked
    monkeypatch.setattr(ranks, "ask_riot", lambda session, key: asked.append(key) or
                        {"tier": "GOLD", "rank": "I", "league_points": 99})
    scrims.import_replay(engine, write_replay(tmp_path / "a", replay_players()), "EUW1-8089499538.rofl")
    yield engine
    engine.dispose()


def lineup(result):
    return {lane[side]["name"]: (lane["role"], lane[side]["choice"])
            for lane in result["lobby"]["lanes"] for side in ("blue", "red")}


def link(engine, number, name):
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO links (whatsapp_id, riot_name, riot_tag) VALUES (:id, :name, 'EUW')"),
                           {"id": f"{number}@lid", "name": name})


def test_tags_and_names_can_be_mixed(engine):
    link(engine, 1234567, "P0")
    link(engine, 7654321, "P1")
    result = lobby.run(engine, "new", "@1234567 @7654321\np2, @P3 @p4\nP5,p6 ,P7, p8,P9#euw", "1234567@lid", "7654321@lid")
    assert result["status"] == "balanced" and result["lobby"]["even"]
    # Everyone is where they played in the scrim.
    roles = ("top", "jungle", "mid", "adc", "support")
    assert lineup(result) == {name: (roles[n % 5], 0) for n, name in enumerate(NAMES)}
    assert engine.asked == ["p9#euw"] and result["lobby"]["no_rank"] == []


def test_all_problems_are_reported_together(engine):
    reason = lobby.run(engine, "new", "@1234567, nobody, pet, P1, p1", "1234567@lid")["reason"]
    assert reason.splitlines() == [
        "@1234567 is not linked yet. Send !register @1234567 TheirName#TAG first, or type their League name.", "I don't know \"nobody\".",
        "\"pet\" could be Peter, Petra. Type more of the name.", "P1 is in there twice."]
    assert "I count 9" in lobby.run(engine, "new", ",".join(NAMES[:9]))["reason"]
    assert "I count 11" in lobby.run(engine, "new", ",".join(NAMES + ["peter"]))["reason"]
    assert "no lobby yet" in lobby.run(engine, "next")["reason"]


def test_solo_rank_wins_over_flex_and_guests_are_asked_once(engine):
    lobby.run(engine, "new", ",".join(NAMES))
    lobby.run(engine, "new", ",".join(NAMES))
    assert engine.asked == ["p9#euw"]
    known = ranks.fetch_ranks(engine)
    assert known["p0#euw"] > 1400 and known["p9#euw"] > known["p0#euw"]
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM players")).scalar() == 11


def test_without_an_answer_from_riot_the_lobby_still_works(engine, monkeypatch):
    monkeypatch.setattr(ranks, "ask_riot", lambda session, key: None)
    result = lobby.run(engine, "new", ",".join(NAMES))
    assert result["status"] == "balanced" and result["lobby"]["no_rank"] == ["P9"]


def test_next_shows_other_teams_until_there_are_none(engine):
    seen = [lobby.run(engine, "new", ",".join(NAMES))]
    while (result := lobby.run(engine, "next"))["status"] == "balanced":
        seen.append(result)
    assert len({json.dumps(result) for result in seen}) == len(seen) > 1
    assert "all the good options" in result["reason"]


def test_swap_works_in_either_order_and_balances_again(engine):
    lobby.run(engine, "new", ",".join(NAMES))
    result = lobby.run(engine, "swap", "peter, p3")
    assert "Peter" in lineup(result) and "P3" not in lineup(result)
    assert result["lobby"]["no_roles"] == ["Peter"]
    for bad in ("p1, p2", "petra", "p1, petra, peter", "p3, petra"):
        assert "one player who leaves" in lobby.run(engine, "swap", bad)["reason"]


def choices(engine, name):
    return lobby.role_choices(lobby.load_people(engine, scrims.fetch_scrims(engine))[f"{name}#euw"])


def test_registered_roles_replace_the_guess(engine):
    assert "!link" in links.run(engine, "roles", "1@lid", "mid")["reason"]
    link(engine, 1, "P0")
    assert links.run(engine, "roles", "1@lid") == {"status": "roles", "name": "P0", "roles": None, "today": None}
    assert links.run(engine, "roles", "1@lid", "Sup, ADC mid")["roles"] == ["support", "adc", "mid"]
    assert choices(engine, "p0") == {"support": 0, "adc": 1, "mid": 2}
    links.run(engine, "roles", "1@lid", "jg fill")
    assert choices(engine, "p0") == {"jungle": 0, "top": 1, "mid": 1, "adc": 1, "support": 1}
    links.run(engine, "roles", "1@lid", "fill")
    assert set(choices(engine, "p0").values()) == {0}
    for bad in ("mid mid", "fill mid", "carry", ","):
        assert "best first" in links.run(engine, "roles", "1@lid", bad)["reason"]
    assert links.run(engine, "roles", "1@lid")["roles"] == ["fill"]
    assert choices(engine, "p1") == {"jungle": 0, "top": 5, "mid": 5, "adc": 5, "support": 5}
    assert set(choices(engine, "peter").values()) == {0}


def test_today_beats_the_usual_roles_until_the_next_morning(engine):
    link(engine, 1, "P0")
    links.run(engine, "roles", "1@lid", "jungle mid")
    assert links.run(engine, "today", "1@lid", "adc") == {
        "status": "today", "name": "P0", "today": ["adc"]}
    assert links.run(engine, "roles", "1@lid")["today"] == ["adc"]
    assert choices(engine, "p0") == {"adc": 0}
    with engine.begin() as connection:
        connection.execute(text("UPDATE links SET today_until = :past"), {"past": datetime.now() - timedelta(minutes=1)})
    assert choices(engine, "p0") == {"jungle": 0, "mid": 1} and links.run(engine, "today", "1@lid")["today"] is None
    links.run(engine, "today", "1@lid", "top")
    off = {"status": "today_off", "name": "P0", "today": []}
    assert links.run(engine, "today", "1@lid", "OFF") == links.run(engine, "today", "1@lid") == off
    assert links.run(engine, "today", "1@lid", "on") == {"status": "today_on", "name": "P0", "today": None}
    assert choices(engine, "p0") == {"jungle": 0, "mid": 1}


def test_people_who_deregistered_are_refused_until_they_are_back(engine):
    link(engine, 1, "P0")
    link(engine, 2, "P1")
    everyone = ",".join(NAMES)
    lobby.run(engine, "new", everyone)
    links.run(engine, "today", "1@lid", "off")
    links.run(engine, "today", "2@lid", "off")
    refused = lobby.run(engine, "new", everyone.replace("P0", "P0:top"))["reason"]
    assert "P0 has deregistered" in refused and "P1 has deregistered" in refused and "!register P0, P1" in refused
    assert "P0 has deregistered" in lobby.run(engine, "next")["reason"]
    links.run(engine, "today", "2@lid", "on")
    assert lobby.run(engine, "swap", "p0, peter")["status"] == "balanced"
    assert "P0 has deregistered" in lobby.run(engine, "swap", "peter, p0")["reason"]
    with engine.begin() as connection:
        connection.execute(text("UPDATE links SET today_until = :past"), {"past": datetime.now() - timedelta(minutes=1)})
    assert lobby.run(engine, "new", everyone)["status"] == "balanced"


def test_the_owner_can_register_other_people(engine):
    link(engine, 1, "P0")
    link(engine, 7654321, "P1")
    links.run(engine, "today", "1@lid", "off")
    assert lobby.run(engine, "register", "p0, @7654321:adc/mid", "7654321@lid") == {"status": "registered", "players": [
        {"name": "P0", "roles": None}, {"name": "P1", "roles": ["adc", "mid"]}]}
    assert choices(engine, "p0")["top"] == 0 and choices(engine, "p1") == {"adc": 0, "mid": 1}
    assert lobby.run(engine, "register", "p1:OFF")["players"] == [{"name": "P1", "roles": []}]
    assert "P1 has deregistered" in lobby.run(engine, "new", ",".join(NAMES))["reason"]
    # One mistake and nobody is changed.
    reason = lobby.run(engine, "register", "p1, p0:carry, nobody")["reason"]
    assert "p0:carry" in reason and "nobody" in reason
    assert links.run(engine, "today", "7654321@lid")["status"] == "today_off"
    assert "Not linked yet: P2" in lobby.run(engine, "register", "p2:mid")["reason"]
    assert "at least one" in lobby.run(engine, "register", ",")["reason"]


def test_the_owner_can_link_someone(engine):
    assert lobby.run(engine, "register", "@1234567 p2#euw", "1234567@lid") == {"status": "linked_other", "name": "P2#EUW"}
    assert lobby.run(engine, "register", "p2:mid")["status"] == "registered"
    assert "already linked" in lobby.run(engine, "register", "@7654321 P2#EUW", "7654321@lid")["reason"]
    assert "after you type @" in lobby.run(engine, "register", "@7654321 P3#EUW")["reason"]


def test_an_evening_ends_at_six():
    assert links.evening_end(datetime(2026, 12, 31, 20, 15)) == datetime(2027, 1, 1, 6)
    assert links.evening_end(datetime(2027, 1, 1, 2, 0)) == datetime(2027, 1, 1, 6)


def test_roles_for_one_lobby_beat_everything_and_survive_a_swap(engine):
    link(engine, 1234567, "P0")
    links.run(engine, "today", "1234567@lid", "adc")
    # P0 and P3 trade roles for this lobby.
    typed = "@1234567 : mid/support, p1,p2:ADC,p3,p4,p5,p6,p7,p8,p9"
    result = lobby.run(engine, "new", typed, "1234567@lid")
    assert lineup(result)["P0"] == ("mid", 0) and lineup(result)["P2"] == ("adc", 0)
    assert "P0" not in result["lobby"]["guessed"] and "P1" in result["lobby"]["guessed"]
    result = lobby.run(engine, "swap", "p1, peter:jungle")
    assert (lineup(result)["P0"], lineup(result)["Peter"]) == (("mid", 0), ("jungle", 0))
    assert "role in \"p1:carry\"" in lobby.run(engine, "new", "p1:carry")["reason"]


def test_wishes_that_cannot_fit_make_no_teams(engine):
    reason = lobby.run(engine, "new", "p0:adc,p1:adc,p2:adc,p3,p4,p5,p6,p7,p8,p9")["reason"]
    assert "P0, P1, P2" in reason and "be flexible" in reason
    assert "no lobby yet" in lobby.run(engine, "next")["reason"]


def test_scrim_roles_are_guessed_by_how_often_they_were_played():
    person = {"roles": None, "games": Counter({"top": 2, "mid": 2, "adc": 1})}
    assert lobby.role_choices(person) == {"top": 0, "mid": 0, "adc": 1, "jungle": 5, "support": 5}


@pytest.mark.parametrize("status, answer", [
    (404, {"tier": None, "rank": None, "league_points": None}), (401, None), (503, None)])
def test_an_unknown_account_has_no_rank_but_an_error_is_tried_again(monkeypatch, status, answer):
    class Session:
        def get(self, url, **kwargs):
            assert url.endswith("/by-riot-id/k4t%20x/mad")
            self.status_code = status
            return self
    monkeypatch.setattr(ranks.config, "riot_headers", dict)
    assert ranks.ask_riot(Session(), "k4t x#mad") == answer


def test_solo_is_preferred_for_guests(monkeypatch):
    class Session:
        status_code = 200

        def get(self, url, **kwargs):
            return self

        def json(self):
            return {"puuid": "p"}
    entries = [{"queueType": "RANKED_FLEX_SR", "tier": "IRON", "rank": "I", "leaguePoints": 1},
               {"queueType": "RANKED_SOLO_5x5", "tier": "GOLD", "rank": "II", "leaguePoints": 5}]
    monkeypatch.setattr(ranks.config, "riot_headers", dict)
    monkeypatch.setattr(ranks, "fetch_entries", lambda session, puuid: entries)
    assert ranks.ask_riot(Session(), "a#b") == {"tier": "GOLD", "rank": "II", "league_points": 5}
