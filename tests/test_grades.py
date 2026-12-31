"""Grades: comparing one game with ranked games in the same role."""

import pytest

from grade_baseline import build, percentiles, read_samples
from grades import BASELINE_PATH, ROLES, STATS, WEIGHTS, grade_score, letter, load_baseline, percentile

GAME = {"minutes": 30, "team_kills": 30, "kills": 6, "deaths": 6, "assists": 6, "cs": 180, "damage": 20000,
        "damage_share": 0.2, "turret_damage": 3000, "epic_damage": 5000, "vision": 40, "crowd_control": 20}


def test_percentile_puts_ties_in_the_middle():
    points = [0, 0, 0, 0, 10]
    assert percentile(-1, points) == 0
    assert percentile(0, points) == 40
    assert percentile(5, points) == 80
    assert percentile(11, points) == 100


def test_letters_follow_the_share_of_games_beaten():
    assert [letter(score) for score in (100, 97, 96.9, 90, 70, 40, 15, 14.9, 0)] == \
        ["S+", "S+", "S", "S", "A", "B", "C", "D", "D"]


@pytest.mark.parametrize("role", WEIGHTS)
def test_more_deaths_lower_the_grade_and_better_stats_raise_it(role):
    middle = grade_score(role, GAME)
    assert grade_score(role, {**GAME, "deaths": 14}) < middle < grade_score(role, {**GAME, "deaths": 0})
    better = {**GAME, **{key: GAME[key] * 2 for key in
                         ("cs", "damage", "damage_share", "turret_damage", "epic_damage", "vision", "crowd_control", "kills")}}
    assert grade_score(role, better) > middle


def test_a_short_game_is_graded_like_a_long_one():
    half = {**GAME, **{key: value / 2 for key, value in GAME.items() if key != "damage_share"}}
    assert grade_score("mid", half) == grade_score("mid", GAME)


def test_the_committed_baseline_matches_the_weights():
    baseline = load_baseline()
    assert set(baseline) == set(WEIGHTS) == set(ROLES.values())
    for role, weights in WEIGHTS.items():
        assert set(baseline[role]["stats"]) == set(weights) <= set(STATS)
        for points in (*baseline[role]["stats"].values(), baseline[role]["scores"]):
            assert len(points) == 101 and points == sorted(points)
        assert baseline[role]["games"] >= 300
    assert "puuid" not in BASELINE_PATH.read_text().lower()


def match(**changes):
    players = [{"teamId": 100 if n < 5 else 200, "teamPosition": list(ROLES)[n % 5], "gameEndedInEarlySurrender": False,
                "kills": 2, "deaths": 3, "assists": 4, "totalMinionsKilled": 150, "neutralMinionsKilled": 10,
                "totalDamageDealtToChampions": 10000, "damageDealtToTurrets": 1, "damageDealtToEpicMonsters": 2,
                "visionScore": 3, "timeCCingOthers": 4, "puuid": f"id{n}"} for n in range(10)]
    players[0].update(changes)
    return {"info": {"gameDuration": 1800, "participants": players}}


def test_samples_have_what_the_grades_need_and_no_player():
    samples = read_samples(match(kills=12))
    assert len(samples) == 10 and set(samples[0]) == {"role", *GAME}
    assert (samples[0]["role"], samples[0]["team_kills"], samples[0]["cs"], samples[0]["damage_share"]) == ("top", 20, 160, 0.2)


def test_remakes_and_games_without_roles_are_left_out():
    assert read_samples(match(gameEndedInEarlySurrender=True)) == []
    assert read_samples(match(teamPosition="")) == []
    older = match()
    del older["info"]["participants"][3]["damageDealtToEpicMonsters"]
    assert read_samples(older) == []


def test_build_spreads_scores_over_the_baseline():
    samples = [{**GAME, "role": role, "deaths": deaths} for role in WEIGHTS for deaths in range(50)]
    baseline = build(samples)
    assert baseline["top"]["games"] == 50 and len(baseline["top"]["scores"]) == 101
    assert percentiles([3, 1, 2])[::50] == [1, 2, 3]
