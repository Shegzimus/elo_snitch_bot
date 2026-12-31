"""Splits 10 players into two fair teams with a role for everyone. Pure: no database."""

from itertools import combinations, permutations
from math import log10
from typing import Dict, List

from ratings import win_chance

ROLES = ("top", "jungle", "mid", "adc", "support")

# Neither team may have a better chance than this.
MAX_CHANCE: float = 0.55

# A player's choices give each role they accept a level: 0 for their first role up
# to 4 for their fifth, or GUESS for a role we have not seen from someone who
# registered nothing. Roles they did not list are missing, and never used.
GUESS: int = 5
# How much closer the lanes must get, added up over all five, to move someone to
# that role (400 points is one tier). Asking 300 per step keeps people high on
# their own list without leaving lanes far apart.
ROLE_COST = (0, 300, 600, 900, 1200, 1500)
# How much weaker someone is there. Playing scrims in the role shrinks it: 3 games halve it.
OFF_ROLE_POINTS = (0, 50, 100, 150, 200, 200)
GAMES_TO_HALVE: int = 3

OPTIONS: int = 5


class NoLineup(Exception):
    """The roles people accept cannot fill two teams. The message says which roles."""


def strength(player: dict, role: str) -> float:
    """`player` has a rating, `choices` (see GUESS) and `games` (role to scrims played)."""
    penalty = OFF_ROLE_POINTS[player["choices"][role]]
    return player["rating"] - penalty * GAMES_TO_HALVE / (GAMES_TO_HALVE + player["games"].get(role, 0))


def check_roles(players: List[dict]) -> None:
    """Raise NoLineup if the 10 roles cannot all be filled."""
    # Too many people for a set of roles is the same as too few for the others, so
    # sets of one and two roles cover every case.
    for size in (1, 2):
        for roles in combinations(ROLES, size):
            only = [player["name"] for player in players if player["choices"].keys() <= set(roles)]
            if len(only) > 2 * size:
                raise NoLineup(f"There is room for {2 * size} on {' and '.join(roles)}, but {len(only)} people "
                               f"play nothing else: {', '.join(only)}.")
            able = [player["name"] for player in players if player["choices"].keys() & set(roles)]
            if len(able) < 2 * size:
                raise NoLineup(f"Two teams need {2 * size} people for {' and '.join(roles)}, but "
                               + (f"only {', '.join(able)} will play that." if able else "nobody will play that."))


def balance(players: List[dict]) -> List[dict]:
    """The best OPTIONS lineups, each with other teams, best first.

    `lineup` has a pair of indexes into `players` for each role, blue first.
    """
    check_roles(players)
    points = [{role: strength(player, role) for role in player["choices"]} for player in players]
    costs = [{role: ROLE_COST[choice] for role, choice in player["choices"].items()} for player in players]
    # Every way to put a team in roles, cheapest first: that lets the search stop early.
    orders: Dict[tuple, list] = {}
    for team in combinations(range(10), 5):
        orders[team] = sorted(
            ((sum(costs[p][r] for r, p in zip(ROLES, order)), sum(points[p][r] for r, p in zip(ROLES, order)),
              tuple(points[p][r] for r, p in zip(ROLES, order)), order)
             for order in permutations(team) if all(r in points[p] for r, p in zip(ROLES, order))),
            key=lambda row: row[0])

    even_enough = 5 * 400 * log10(MAX_CHANCE / (1 - MAX_CHANCE))

    def search(splits: list, limit: float, by_cost: bool) -> List[dict]:
        found: List[tuple] = []
        for blue, red in splits:
            # Only worth it if it beats the last option that would still be kept.
            best = found[OPTIONS - 1][0] if len(found) >= OPTIONS else float("inf")
            choice = None
            for blue_cost, blue_points, blue_lanes, blue_order in orders[blue]:
                if by_cost and blue_cost + orders[red][0][0] >= best:
                    break
                for red_cost, red_points, red_lanes, red_order in orders[red]:
                    if by_cost and blue_cost + red_cost >= best:
                        break
                    difference = blue_points - red_points
                    if abs(difference) > limit:
                        continue
                    if by_cost:
                        a, b, c, d, e = blue_lanes
                        v, w, x, y, z = red_lanes
                        # The last term only decides between equal lineups.
                        total = (blue_cost + red_cost + abs(a - v) + abs(b - w) + abs(c - x) + abs(d - y)
                                 + abs(e - z) + abs(difference) / 1000)
                    else:
                        total = abs(difference)
                    if total < best:
                        best = total
                        choice = (total, difference, blue_order, red_order)
            if choice:
                found.append(choice)
                found.sort(key=lambda option: option[0])
                del found[OPTIONS:]
        return [{"chance": win_chance(difference / 5), "lineup": list(zip(blue_order, red_order))}
                for _, difference, blue_order, red_order in found]

    # The first player is always blue, or every split would be found twice.
    splits = [(team, tuple(p for p in range(10) if p not in team)) for team in orders if 0 in team]
    splits = [split for split in splits if orders[split[0]] and orders[split[1]]]
    # Cheapest first, for the same early stop.
    splits.sort(key=lambda split: orders[split[0]][0][0] + orders[split[1]][0][0])
    # If no split is even enough, take the most even ones, still within everyone's roles.
    return search(splits, even_enough, True) or search(splits, float("inf"), False)
