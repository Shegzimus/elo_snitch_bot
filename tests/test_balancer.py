"""Ratings and team balancing, without a database."""

import random
from collections import Counter
from itertools import combinations, permutations

import pytest

import balancer
from balancer import GUESS, ROLES, ROLE_COST, NoLineup, balance, strength
from ratings import START, rate, win_chance


def scrim(number, winner="blue", grade=50, players="ab"):
    return {"match_id": f"EUW1_{number}", "winner": winner, "players": [
        {"puuid": puuid, "team": team, "won": team == winner, "grade_score": grade}
        for puuid, team in zip(players, ("blue", "red"))]}


def test_an_even_win_moves_both_by_half_a_step():
    rating, start, predictions = rate([scrim(1)], {"a": 1000, "b": 1000})
    assert (rating, start, predictions) == ({"a": 1040, "b": 960}, 1000, [(0.5, True)])


def test_grades_change_the_size_but_never_the_direction():
    good, _, _ = rate([scrim(1, grade=100)], {"a": 1000, "b": 1000})
    bad, _, _ = rate([scrim(1, grade=0)], {"a": 1000, "b": 1000})
    assert good == {"a": 1050, "b": 970} and bad == {"a": 1030, "b": 950}
    assert rate([scrim(1, grade=None)], {"a": 1000, "b": 1000})[0] == {"a": 1040, "b": 960}


def test_an_upset_moves_more_and_people_without_a_rank_start_at_the_average():
    rating, start, _ = rate([scrim(1, winner="red")], {"a": 1400, "x": 1000})
    assert start == 1200 and 1400 - rating["a"] > 40 and rating["b"] - 1200 > 80
    assert rate([scrim(1)], {})[1] == START


def test_the_order_of_uploads_does_not_matter():
    scrims = [scrim(n, winner) for n, winner in ((9, "blue"), (10, "red"), (11, "red"))]
    assert rate(scrims, {"a": 1000}) == rate(scrims[::-1], {"a": 1000})


def test_a_tier_of_difference_is_a_clear_favourite():
    assert win_chance(0) == 0.5 and 0.90 < win_chance(400) < 0.92


def person(rating=1600, *roles, guess=False, games=None, name="A"):
    """Plays `roles`, best first, or anything if there are none."""
    choices = {role: level for level, role in enumerate(roles)} or dict.fromkeys(ROLES, 0)
    if guess:
        choices = {role: choices.get(role, GUESS) for role in ROLES}
    return {"name": name, "rating": rating, "choices": choices, "games": games or {}}


def test_off_role_costs_points_until_they_play_it():
    player = person(1600, "mid", "top", guess=True, games={"adc": 3})
    assert [strength(player, role) for role in ("mid", "top", "jungle", "adc")] == [1600, 1550, 1400, 1500]


def random_players(seed):
    rng = random.Random(seed)
    players = []
    for _ in range(10):
        roles = rng.sample(ROLES, rng.randint(2, 4))
        players.append(person(rng.randint(800, 2600), *roles, guess=rng.random() < 0.3, games={roles[0]: rng.randint(0, 5)}))
    return players


def allowed(players, team):
    return [order for order in permutations(team) if all(role in players[p]["choices"] for p, role in zip(order, ROLES))]


def cost(players, pairs):
    """What the balancer minimises, written out: distance from everyone's first role, lane gaps, evenness."""
    lanes = [[strength(players[p], role) for p in pair] for pair, role in zip(pairs, ROLES)]
    difference = sum(blue - red for blue, red in lanes)
    if not 0.45 <= win_chance(difference / 5) <= 0.55:
        return float("inf")
    return round(sum(ROLE_COST[players[p]["choices"][role]] for pair, role in zip(pairs, ROLES) for p in pair)
                 + sum(abs(blue - red) for blue, red in lanes) + abs(difference) / 1000, 6)


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_finds_the_same_best_lineup_as_trying_everything(seed):
    players = random_players(seed)
    best = min(cost(players, list(zip(blue_order, red_order)))
               for blue in combinations(range(10), 5) if 0 in blue
               for red_orders in [allowed(players, [p for p in range(10) if p not in blue])]
               for blue_order in allowed(players, blue) for red_order in red_orders)
    assert best < float("inf") and cost(players, balance(players)[0]["lineup"]) == best


def test_options_are_different_teams_and_within_the_limit():
    options = balance(random_players(3))
    teams = [frozenset(pair[0] for pair in option["lineup"]) for option in options]
    assert len(set(teams)) == len(options) == balancer.OPTIONS
    for option in options:
        assert 0.45 <= option["chance"] <= 0.55
        assert Counter(p for pair in option["lineup"] for p in pair) == Counter(range(10))


def lanes(players):
    return {role: {players[p]["name"] for p in pair} for role, pair in zip(ROLES, balance(players)[0]["lineup"])}


def test_nobody_gets_a_role_they_did_not_list():
    for seed in range(20):
        players = random_players(seed)
        try:
            options = balance(players)
        except NoLineup:
            continue
        for option in options:
            assert all(role in players[p]["choices"] for pair, role in zip(option["lineup"], ROLES) for p in pair)


def test_only_flexible_people_are_moved_to_make_a_lane_closer():
    others = [person(1600, role, name=f"{role}{n}") for role in ("jungle", "adc", "support") for n in (1, 2)]
    # Strong against weak in both lanes, unless the two strong ones meet.
    strong, weak = person(2400, "top", "mid", name="S1"), person(1000, "top", "mid", name="W1")
    flexible = [strong, weak, person(2400, "mid", "top", name="S2"), person(1000, "mid", "top", name="W2")]
    assert lanes(flexible + others)["top"] in ({"S1", "S2"}, {"W1", "W2"})
    fixed = [person(p["rating"], next(iter(p["choices"])), name=p["name"]) for p in flexible]
    assert lanes(fixed + others)["top"] == {"S1", "W1"}


def test_two_people_who_only_play_mid_meet_each_other():
    players = [person(2100, "mid", name="Shegz"), person(1250, "mid", name="Josh")] + [person(1600)] * 8
    assert lanes(players)["mid"] == {"Shegz", "Josh"}


def test_wishes_that_cannot_fit_are_explained():
    with pytest.raises(NoLineup, match="room for 2 on adc, but 3 people play nothing else: X, Y, Z"):
        balance([person(1600, "adc", name=name) for name in "XYZ"] + [person()] * 7)
    with pytest.raises(NoLineup, match="room for 4 on top and mid, but 5"):
        balance([person(1600, "top", "mid", name=name) for name in "VWXYZ"] + [person()] * 5)
    not_support = ("top", "jungle", "mid", "adc")
    with pytest.raises(NoLineup, match="need 2 people for support, but only A will"):
        balance([person(1600, *not_support, name="B")] * 9 + [person()])
    with pytest.raises(NoLineup, match="support, but nobody will"):
        balance([person(1600, *not_support)] * 10)


def test_a_hopeless_lobby_still_gets_the_most_even_teams():
    options = balance([person(9000)] + [person(1000)] * 9)
    assert len(options) == balancer.OPTIONS and options[0]["chance"] > 0.55
