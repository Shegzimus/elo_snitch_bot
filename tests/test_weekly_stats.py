"""Weekly leaderboards: what counts as progress, and how it is ranked."""

from datetime import datetime, timedelta

from weekly_stats import biggest_climbers, biggest_losers, build_snapshot, most_games, weekly_progress

NOW = datetime(2026, 12, 27, 12, 0, 0)
SOLO, FLEX = "RANKED_SOLO_5x5", "RANKED_FLEX_SR"


def scan(key, wins, losses, lp=50, tier="GOLD", rank="II", queue=SOLO, age_hours=0):
    return {"player_key": key, "summ_id": f"p{key}", "queue_type": queue, "tier": tier, "rank": rank,
            "league_points": lp, "wins": wins, "losses": losses, "timestamp": NOW - timedelta(hours=age_hours)}


def test_progress_is_the_difference_between_the_two_scans():
    [row] = weekly_progress([scan(1, 12, 9, lp=10, rank="I")], [scan(1, 10, 8, lp=90)])
    assert (row["wins"], row["losses"], row["lp_change"], row["tier"]) == (2, 1, 20, "GOLD I")


def test_players_without_games_or_a_baseline_are_left_out():
    # LP can move without games (decay), which is not something they did.
    assert weekly_progress([scan(1, 5, 5, lp=0), scan(2, 5, 5)], [scan(1, 5, 5, lp=75)]) == []
    assert weekly_progress([], []) == []


def test_players_not_seen_for_a_week_are_left_out():
    current = [scan(1, 10, 9), scan(2, 10, 9, age_hours=169)]
    previous = [scan(1, 5, 5), scan(2, 5, 5)]
    assert [row["player_key"] for row in weekly_progress(current, previous)] == [1]


def test_season_reset_counts_new_games_but_no_lp_loss():
    [row] = weekly_progress([scan(1, 3, 2, tier="SILVER")], [scan(1, 80, 70, tier="EMERALD")])
    assert (row["wins"], row["losses"], row["lp_change"]) == (3, 2, 0)
    assert biggest_losers([row]) == []


def test_losers_and_climbers_are_ranked_by_lp():
    before = [scan(key, 0, 0) for key in (1, 2, 3)] + [scan(4, 0, 0, queue=FLEX)]
    after = [scan(1, 1, 3, lp=20), scan(2, 0, 4, lp=5), scan(3, 5, 0, lp=99), scan(4, 1, 0, lp=70, queue=FLEX)]
    progress = weekly_progress(after, before)
    assert [(r["summ_id"], r["lp_change"]) for r in biggest_losers(progress)] == [("p2", -45), ("p1", -30)]
    assert [r["summ_id"] for r in biggest_climbers(progress, "Solo/Duo Queue")] == ["p3"]
    assert [r["summ_id"] for r in biggest_climbers(progress, "Flex Queue")] == ["p4"]


def test_losing_in_both_queues_lists_a_player_once():
    progress = weekly_progress(
        [scan(1, 0, 1, lp=40), scan(1, 0, 3, lp=5, queue=FLEX)],
        [scan(1, 0, 0), scan(1, 0, 0, queue=FLEX)])
    assert [(r["queue"], r["lp_change"]) for r in biggest_losers(progress)] == [("Flex Queue", -45)]


def test_games_are_added_across_queues():
    progress = weekly_progress(
        [scan(1, 3, 2), scan(1, 4, 0, queue=FLEX), scan(2, 6, 0)],
        [scan(1, 0, 0), scan(1, 0, 0, queue=FLEX), scan(2, 0, 0)])
    assert most_games(progress) == [
        {"summ_id": "p1", "wins": 7, "losses": 2}, {"summ_id": "p2", "wins": 6, "losses": 0}]


def test_snapshot_keeps_the_longest_five_streaks():
    streaks = [{"summ_id": f"s{n}", "queue": "Flex Queue", "result": "win", "games": n} for n in range(3, 10)]
    snapshot = build_snapshot([], streaks)
    assert [row["games"] for row in snapshot["win_streaks"]] == [9, 8, 7, 6, 5]
    assert snapshot["loss_streaks"] == [] and snapshot["climbers"] == {"Solo/Duo Queue": [], "Flex Queue": []}
