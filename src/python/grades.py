"""Grades from D to S+ for one game, by comparing it with ranked games in the same role.

Riot's own post-game grade is not in replays or the API. Winning does not count
here, so a good game in a lost scrim still gets a good grade. grade_baseline.json
holds the ranked numbers; grade_baseline.py makes it.
"""

import json
from bisect import bisect_left, bisect_right
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

BASELINE_PATH = Path(__file__).with_name("grade_baseline.json")

# Riot's name for each role, in replays and in the API.
ROLES = {"TOP": "top", "JUNGLE": "jungle", "MIDDLE": "mid", "BOTTOM": "adc", "UTILITY": "support"}

# Per minute, so long and short games compare fairly.
STATS = {
    "damage": lambda g: g["damage"] / g["minutes"],
    "damage_share": lambda g: g["damage_share"],
    "cs": lambda g: g["cs"] / g["minutes"],
    "turret_damage": lambda g: g["turret_damage"] / g["minutes"],
    "epic_damage": lambda g: g["epic_damage"] / g["minutes"],
    "kill_participation": lambda g: (g["kills"] + g["assists"]) / max(g["team_kills"], 1),
    "vision": lambda g: g["vision"] / g["minutes"],
    "crowd_control": lambda g: g["crowd_control"] / g["minutes"],
    # Negative, so that more is better for every stat.
    "deaths": lambda g: -g["deaths"] / g["minutes"],
}

# How much each stat counts in a role. After changing these, run
# `python grade_baseline.py build <samples>` again.
WEIGHTS = {
    "top": {"damage": 30, "cs": 25, "turret_damage": 20, "deaths": 25},
    "jungle": {"kill_participation": 35, "epic_damage": 25, "deaths": 40},
    "mid": {"damage": 35, "kill_participation": 25, "cs": 15, "deaths": 25},
    "adc": {"damage": 30, "damage_share": 20, "cs": 25, "deaths": 25},
    "support": {"vision": 25, "kill_participation": 25, "crowd_control": 15, "deaths": 35},
}

# The share of ranked games a game has to beat for each letter.
LETTERS = [(97, "S+"), (90, "S"), (70, "A"), (40, "B"), (15, "C"), (0, "D")]


@lru_cache(maxsize=None)
def load_baseline() -> dict:
    return json.loads(BASELINE_PATH.read_text())


def riot_stats(info: dict, player: dict) -> Optional[dict]:
    """What a grade needs from one player of a match-v5 game, with the keys fetch_scrims() uses.

    None if Riot gave the player no role or the game is too old to have every number.
    """
    team = [mate for mate in info["participants"] if mate.get("teamId") == player.get("teamId")]
    try:
        return {
            "role": ROLES[player["teamPosition"]],
            "minutes": info["gameDuration"] / 60,
            "team_kills": sum(mate["kills"] for mate in team),
            "kills": player["kills"],
            "deaths": player["deaths"],
            "assists": player["assists"],
            "cs": player["totalMinionsKilled"] + player["neutralMinionsKilled"],
            "damage": player["totalDamageDealtToChampions"],
            "damage_share": player["totalDamageDealtToChampions"]
                            / max(sum(mate["totalDamageDealtToChampions"] for mate in team), 1),
            "turret_damage": player["damageDealtToTurrets"],
            "epic_damage": player["damageDealtToEpicMonsters"],
            "vision": player["visionScore"],
            "crowd_control": player["timeCCingOthers"],
        }
    except KeyError:
        return None


def percentile(value: float, points: List[float]) -> float:
    """How many percent of the baseline is below `value`. `points` are its 0th to 100th percentiles."""
    # Halfway through equal points: a jungler without a dragon is not better than the others without one.
    position = (bisect_left(points, value) + bisect_right(points, value)) / 2
    return 100 * position / len(points)


def weighted_score(role: str, game: dict, stats: Dict[str, List[float]]) -> float:
    weights = WEIGHTS[role]
    return sum(weight * percentile(STATS[stat](game), stats[stat])
               for stat, weight in weights.items()) / sum(weights.values())


def grade_score(role: str, game: dict) -> float:
    """0 to 100: the share of ranked games in this role that this game beats."""
    baseline = load_baseline()[role]
    return percentile(weighted_score(role, game, baseline["stats"]), baseline["scores"])


def letter(score: float) -> str:
    return next(name for minimum, name in LETTERS if score >= minimum)
