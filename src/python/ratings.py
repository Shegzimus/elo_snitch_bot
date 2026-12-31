"""How strong each player is: their rank, moved by scrim results.

    python ratings.py     how well the ratings would have predicted the saved scrims

Points are on the scale of ladder_points(): 100 per division, 400 per tier. The
constants are first guesses. Tune them once there are 30 or more scrims.
"""

from typing import Dict, List, Tuple

START: int = 1600          # Platinum IV, only used if nobody has a rank.
STEP: int = 80             # Most points one scrim can move someone.
STEP_WITHOUT_RANK: int = 160
GRADE_EFFECT: float = 0.25  # The result decides the direction, the grade only the size.


def win_chance(difference: float) -> float:
    """For a team whose players are on average `difference` points stronger."""
    return 1 / (1 + 10 ** (-difference / 400))


def rate(scrims: List[dict], ranks: Dict[str, int], grade_effect: float = GRADE_EFFECT
         ) -> Tuple[Dict[str, float], float, List[Tuple[float, bool]]]:
    """Ratings by puuid, the starting rating without a rank, and (chance of blue, blue won) per scrim.

    `scrims` come from fetch_scrims(). They are replayed in the order they were
    played, so a late upload changes nothing but its own effect.
    """
    start = sum(ranks.values()) / len(ranks) if ranks else START
    rating: Dict[str, float] = {}
    predictions = []
    for scrim in sorted(scrims, key=lambda scrim: int(scrim["match_id"].split("_")[1])):
        teams: Dict[str, List[float]] = {"blue": [], "red": []}
        for player in scrim["players"]:
            rating.setdefault(player["puuid"], ranks.get(player["puuid"], start))
            teams[player["team"]].append(rating[player["puuid"]])
        if not teams["blue"] or not teams["red"]:
            continue  # A whole team opted out.
        blue = win_chance(sum(teams["blue"]) / len(teams["blue"]) - sum(teams["red"]) / len(teams["red"]))
        predictions.append((blue, scrim["winner"] == "blue"))
        for player in scrim["players"]:
            expected = blue if player["team"] == "blue" else 1 - blue
            step = STEP if player["puuid"] in ranks else STEP_WITHOUT_RANK
            # -1 to 1. A good game wins more and loses less.
            grade = 0 if player["grade_score"] is None else player["grade_score"] / 50 - 1
            size = 1 + grade_effect * (grade if player["won"] else -grade)
            rating[player["puuid"]] += step * (player["won"] - expected) * size
    return rating, start, predictions


def score(predictions: List[Tuple[float, bool]]) -> str:
    right = sum((chance > 0.5) == won for chance, won in predictions)
    error = sum((chance - won) ** 2 for chance, won in predictions) / max(len(predictions), 1)
    return f"favourite won {right} of {len(predictions)}, error {error:.3f} (0.250 is a coin flip)"


def main() -> None:
    import config
    from ranks import fetch_ranks, scrim_ranks
    from scrims import fetch_scrims

    engine = config.get_engine()
    scrims = fetch_scrims(engine)
    ranks = scrim_ranks(scrims, fetch_ranks(engine))
    start = sum(ranks.values()) / len(ranks) if ranks else START
    by_rank = []
    for scrim in scrims:
        teams = {side: [ranks.get(p["puuid"], start) for p in scrim["players"] if p["team"] == side]
                 for side in ("blue", "red")}
        if all(teams.values()):
            difference = sum(teams["blue"]) / len(teams["blue"]) - sum(teams["red"]) / len(teams["red"])
            by_rank.append((win_chance(difference), scrim["winner"] == "blue"))
    print("rank only:          ", score(by_rank))
    print("ratings:            ", score(rate(scrims, ranks, grade_effect=0)[2]))
    print("ratings with grades:", score(rate(scrims, ranks)[2]))


if __name__ == "__main__":
    main()
