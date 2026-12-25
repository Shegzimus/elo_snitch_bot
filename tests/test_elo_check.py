"""elo_check: telling "nobody is ranked" apart from "Riot refused every request"."""

import pytest

import elo_check

PLAYERS = [{"id": 1, "summ_id": "a", "puuid": "pa"}, {"id": 2, "summ_id": "b", "puuid": "pb"}]
SOLO = [{"queueType": "RANKED_SOLO_5x5", "tier": "GOLD", "rank": "I", "leaguePoints": 5, "wins": 1, "losses": 1}]


@pytest.fixture
def run(monkeypatch):
    def _run(responses):
        monkeypatch.setattr(elo_check, "fetch_players", lambda: PLAYERS)
        monkeypatch.setattr(elo_check, "fetch_entries", lambda session, puuid: responses[puuid])
        monkeypatch.setattr(elo_check.time, "sleep", lambda seconds: None)
        return elo_check.elo_check()
    return _run


def test_every_request_failing_raises(run):
    with pytest.raises(RuntimeError, match="RIOT_API_KEY"):
        run({"pa": None, "pb": None})


def test_one_failure_keeps_the_other_players(run):
    assert [row["player_key"] for row in run({"pa": None, "pb": SOLO})] == [2]


def test_nobody_ranked_is_not_a_failure(run):
    assert run({"pa": [], "pb": []}) == []
