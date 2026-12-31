"""Makes grade_baseline.json, the ranked numbers that scrims are graded against.

Run by hand, not by the pipeline. `collect` needs the Riot key and takes about 8
minutes; start it just after an hourly run, which needs the same request limit.

    python grade_baseline.py collect > samples.jsonl   one line per player per game, without names
    python grade_baseline.py build samples.jsonl       write grade_baseline.json
"""

import json
import sys
import time
from typing import Iterator, List

from sqlalchemy import text

import config
from elo_check import create_session_with_retries
from grades import BASELINE_PATH, STATS, WEIGHTS, riot_stats, weighted_score
from match_history import riot_get
from scrims import MIN_SECONDS

GAMES: int = 200
# So that nobody's games dominate the sample.
GAMES_PER_PLAYER: int = 5
# With the request itself this stays below Riot's 100 requests per 2 minutes.
PAUSE_SECONDS: float = 1.4
MAX_FAILURES: int = 5


def read_samples(match: dict) -> List[dict]:
    """All 10 players of a ranked game, or nothing for a remake or a game without all the numbers."""
    info = match["info"]
    players = info["participants"]
    if info["gameDuration"] < MIN_SECONDS or len(players) != 10 or any(p["gameEndedInEarlySurrender"] for p in players):
        return []
    samples = [riot_stats(info, player) for player in players]
    return samples if all(samples) else []


def collect() -> Iterator[dict]:
    session = create_session_with_retries()
    failures = 0

    def get(path: str, params: dict = None) -> object:
        nonlocal failures
        time.sleep(PAUSE_SECONDS)
        answer = riot_get(session, path, params)
        failures = failures + 1 if answer is None else 0
        if failures >= MAX_FAILURES:
            raise RuntimeError(f"{failures} Riot requests failed in a row; check RIOT_API_KEY")
        return answer

    with config.get_engine().connect() as connection:
        match_ids = set(connection.execute(text("SELECT DISTINCT match_id FROM public.matches")).scalars())
        puuids = list(connection.execute(text("SELECT puuid FROM public.players WHERE puuid IS NOT NULL")).scalars())
    for puuid in puuids:
        match_ids.update(get(f"by-puuid/{puuid}/ids", {"type": "ranked", "count": GAMES_PER_PLAYER}) or [])
    used = 0
    # Newest first: Riot numbers games in order.
    for match_id in sorted(match_ids, key=lambda match_id: int(match_id.split("_")[1]), reverse=True):
        if used == GAMES:
            break
        match = get(match_id)
        samples = read_samples(match) if match else []
        used += bool(samples)
        yield from samples


def percentiles(values: List[float]) -> List[float]:
    """The 0th to 100th percentile."""
    ordered = sorted(values)
    return [round(ordered[round(p * (len(ordered) - 1) / 100)], 4) for p in range(101)]


def build(samples: List[dict]) -> dict:
    baseline = {}
    for role, weights in WEIGHTS.items():
        games = [sample for sample in samples if sample["role"] == role]
        stats = {stat: percentiles([STATS[stat](game) for game in games]) for stat in weights}
        baseline[role] = {"games": len(games), "stats": stats,
                          "scores": percentiles([weighted_score(role, game, stats) for game in games])}
    return baseline


def main() -> None:
    if sys.argv[1:] == ["collect"]:
        for sample in collect():
            print(json.dumps(sample), flush=True)
    elif len(sys.argv) == 3 and sys.argv[1] == "build":
        with open(sys.argv[2], encoding='utf-8') as f:
            baseline = build([json.loads(line) for line in f])
        BASELINE_PATH.write_text(json.dumps(baseline) + "\n")
        print({role: numbers["games"] for role, numbers in baseline.items()})
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
