import os
from datetime import datetime
import json
from typing import Tuple, Dict, List

from sqlalchemy import text

import config
from logger_config import setup_logger

logger = setup_logger(__name__, 'elo_tracker.log')

engine = config.get_engine()

# Constants for message formatting
MESSAGE_HEADER = "*ELO CHANGES UPDATE*\n\n"
QUEUE_TYPES = {
    "RANKED_SOLO_5x5": "Solo/Duo Queue",
    "RANKED_FLEX_SR": "Flex Queue"
}

# How far back !elocheck looks.
COMPARISON_HOURS: int = 12

def format_tier_rank(tier: str, rank: str)-> str:
    return f"{tier} {rank}" if rank else tier

TIER_ORDER:list[str] = [
    "IRON",
    "BRONZE",
    "SILVER",
    "GOLD",
    "PLATINUM",
    "EMERALD",
    "DIAMOND",
    "MASTER",
    "GRANDMASTER",
    "CHALLENGER"
]

DIVISION_ORDER:list[str] = ["IV", "III", "II", "I"]

DIVISIONS_PER_TIER: int = 4
LP_PER_DIVISION: int = 100
LP_PER_TIER: int = DIVISIONS_PER_TIER * LP_PER_DIVISION

# Master, Grandmaster and Challenger have no divisions and share one continuous
# LP pool -- the upper two are percentile cutoffs, not separate LP ranges.
APEX_TIERS: frozenset = frozenset({"MASTER", "GRANDMASTER", "CHALLENGER"})

def get_current_date_time()-> Tuple[str, str]:
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    timestamp = now.strftime("%Y-%m-%d_%H-%M-%S")
    return date_str, timestamp

def create_daily_directory(folder: str)-> Tuple[str, str]:
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    date_str = datetime.now().strftime("%Y-%m-%d")
    data_dir = os.path.join(project_root, "data", folder)
    daily_dir = os.path.join(data_dir, date_str)
    os.makedirs(daily_dir, exist_ok=True)
    return data_dir, daily_dir
    
def write_snapshot(daily_path: str, latest_path: str, payload: Dict[str, any])-> None:
    """Write a snapshot to its dated file and mirror it to latest.json.

    latest.json is a plain copy rather than a symlink: os.symlink needs the
    SeCreateSymbolicLink privilege on Windows, so the symlink always failed and
    latest.json never actually existed.
    """
    for path in (daily_path, latest_path):
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(payload, f, indent=2)

def get_tier_index(tier: str)-> int:
    if tier not in TIER_ORDER:
        raise ValueError(f"Unknown tier: {tier!r}. Expected one of {TIER_ORDER}")
    return TIER_ORDER.index(tier)

def get_division_index(division: str)-> int:
    """
    Get division index where higher index = better division
    IV=0 (worst), III=1, II=2, I=3 (best)
    """
    if division is None:
        return 0
    if division not in DIVISION_ORDER:
        raise ValueError(f"Unknown division: {division!r}. Expected one of {DIVISION_ORDER}")
    return DIVISION_ORDER.index(division)

def ladder_points(tier: str, division: str, lp: int)-> int:
    """Absolute position on the ranked ladder, expressed in LP.

    Riot's league_points restarts near zero on every promotion, so subtracting
    two raw values reports a tier climb as a large loss: Gold I 98 LP ->
    Platinum IV 4 LP looks like -94 LP when the player in fact gained 6. Mapping
    both ends onto one monotonic scale first makes the difference mean what
    people expect.

    Apex tiers all use the Master base, so a Grandmaster on 100 LP correctly
    outranks a Master on 90 rather than being pushed a whole tier above them.

    A division spans 100 points, which makes "GOLD IV 100 LP" and "GOLD III
    0 LP" score identically. That is deliberate: 100 LP is the promotion
    threshold, so crossing it is a zero-LP move, and keeping the divisions
    exactly 100 wide is what makes the reported delta equal the LP the player
    actually gained. Widening them to 101 would restore strict monotonicity at
    the cost of every number being wrong by one per division crossed.
    """
    if tier in APEX_TIERS:
        base = TIER_ORDER.index("MASTER") * LP_PER_TIER
        return base + (lp or 0)
    return (
        get_tier_index(tier) * LP_PER_TIER
        + get_division_index(division) * LP_PER_DIVISION
        + (lp or 0)
    )

def get_top_changes(changes: List[Dict[str, any]], n: int=5)-> List[Dict[str, any]]:
    """
    Get top N changes by absolute ladder movement.
    Returns a list of top changes sorted by absolute change (descending)
    """
    if not changes:
        return []

    for change in changes:
        change['absolute_change'] = abs(change.get('lp_change', 0))

    # Ties broken by name so the ordering is stable run to run.
    sorted_changes: list = sorted(
        changes,
        key=lambda x: (-x['absolute_change'], str(x['summ_id']).lower())
    )

    formatted_top = []
    for i, change in enumerate(sorted_changes[:n], 1):
        formatted_top.append({
            'rank': i,
            'summ_id': change['summ_id'],
            'queue': change['queue'],
            'tier': change['tier'],
            'lp': change['lp'],
            'change': change['change'],
            'lp_change': change.get('lp_change', 0),
            'absolute_change': change['absolute_change']
        })

    return formatted_top

def get_top_ranked(players: List[Dict[str, any]], n: int=10)-> List[Dict[str, any]]:
    """The n highest-ranked players of one queue, best first."""
    # Ties broken by name so the ordering is stable run to run.
    ranked = sorted(
        players,
        key=lambda p: (-ladder_points(p['tier'], p['rank'], p['lp']), p['summ_id'].lower())
    )
    return [{
        "summ_id": p['summ_id'],
        # Riot sends division "I" for apex tiers, which have no divisions.
        "tier": p['tier'] if p['tier'] in APEX_TIERS else format_tier_rank(p['tier'], p['rank']),
        "lp": p['lp']
    } for p in ranked[:n]]

def calculate_elo_change(
    old_tier: str,
    old_division: str,
    old_lp: int,
    new_tier: str,
    new_division: str,
    new_lp: int
    )-> Dict[str, any]:
    
    """
    Calculate comprehensive ELO change including tier and division changes
    Returns a dictionary with detailed change information

    lp_change is movement in ladder points (see ladder_points), not the raw
    difference between two league_points values.
    """
    if old_tier is None:
        # Nothing to diff against. Report the current standing, and a change of
        # zero so a newly tracked player cannot dominate the top-changes list.
        return {
            "lp_change": 0,
            "tier_change": None,
            "division_change": None,
            "total_change": f"Now {format_tier_rank(new_tier, new_division)} ({new_lp or 0} LP)"
        }

    lp_change: int = (
        ladder_points(new_tier, new_division, new_lp)
        - ladder_points(old_tier, old_division, old_lp)
    )

    old_tier_idx: int = get_tier_index(old_tier)
    new_tier_idx: int = get_tier_index(new_tier)
    
    tier_change = None
    if new_tier_idx > old_tier_idx:
        tier_change = "PROMOTED"
    elif new_tier_idx < old_tier_idx:
        tier_change = "DEMOTED"
    
    division_change = None
    division_change_type = None
    if old_tier == new_tier and old_division and new_division: # Skips division comparison if elo is MASTER and above
        old_div_idx = get_division_index(old_division)
        new_div_idx = get_division_index(new_division)
        
        if new_div_idx > old_div_idx:
            # Higher index = better division (promotion within tier)
            division_change = f"{old_division} → {new_division}"
            division_change_type = "PROMOTED"
        elif new_div_idx < old_div_idx:
            # Lower index = worse division (demotion within tier)
            division_change = f"{old_division} → {new_division}"
            division_change_type = "DEMOTED"
        
    change_parts = []
    
    if lp_change != 0:
        change_parts.append(f"{lp_change:+} LP")
    
    # Handle tier changes (takes priority over division changes)
    if tier_change:
        if tier_change == "PROMOTED":
            change_parts.append(f"PROMOTED from {old_tier} to {new_tier}")
        else:
            change_parts.append(f"DEMOTED from {old_tier} to {new_tier}")
        
    # Handle division changes (only if no tier change)
    elif division_change:
        if division_change_type == "PROMOTED":
            change_parts.append(f"Promoted to Division {division_change}")
        else:
            change_parts.append(f"Demoted to Division {division_change}")
    
    # The two guards that used to sit here -- rewriting the message when LP rose
    # but the division fell, and vice versa -- are gone. They papered over the
    # raw-LP subtraction. Ladder points are monotonic, so a promotion cannot
    # produce a negative change and a demotion cannot produce a positive one.

    # If no changes detected, just show current tier/division
    if not change_parts:
        change_parts.append(f"No change - {format_tier_rank(new_tier, new_division)}")
    
    return {
        "lp_change": lp_change,
        "tier_change": tier_change,
        "division_change": division_change,
        "total_change": " - ".join(change_parts)
    }

def fetch_players(db_connection: object)-> List[Dict[str, any]]:
    with db_connection.connect() as connection:
        rows = connection.execute(text("""
            SELECT summ_id, puuid
            FROM public.players
            WHERE puuid IS NOT NULL
        """)).mappings()
        return [dict(row) for row in rows]

def fetch_previous_elo(db_connection: object)-> Tuple[List[dict], List[dict], List[dict], List[dict]]:
    """Each player's latest scan, and the scan to compare it against.

    The baseline is the newest scan at least COMPARISON_HOURS older than the
    latest one, so the report covers the same period however often the pipeline
    runs. After a gap in scanning that is simply the last scan before the gap.

    A player without a scan that old is compared with their oldest one, so new
    sign-ups appear from their second scan instead of being hidden at first.

    The selection happens in SQL because elo_history grows without limit and
    this runs hourly; at most two rows per player per queue leave the database.
    """
    query = text("""
        WITH latest AS (
            SELECT DISTINCT ON (player_key, queue_type) *
            FROM public.elo_history
            ORDER BY player_key, queue_type, timestamp DESC
        ),
        baseline AS (
            SELECT DISTINCT ON (eh.player_key, eh.queue_type) eh.*
            FROM public.elo_history eh
            JOIN latest l
              ON l.player_key = eh.player_key AND l.queue_type = eh.queue_type
            CROSS JOIN LATERAL (
                SELECT eh.timestamp <= l.timestamp - make_interval(hours => :hours) AS old_enough
            ) age
            WHERE eh.timestamp < l.timestamp
            -- Old enough: newest first. Otherwise: oldest first.
            ORDER BY eh.player_key, eh.queue_type, age.old_enough DESC,
                     CASE WHEN age.old_enough THEN eh.timestamp END DESC, eh.timestamp
        ),
        scans AS (
            SELECT 'current' AS scan, player_key, queue_type, tier, rank, league_points FROM latest
            UNION ALL
            SELECT 'previous', player_key, queue_type, tier, rank, league_points FROM baseline
        )
        SELECT s.scan, p.summ_id, s.queue_type, s.tier, s.rank, s.league_points
        FROM scans s
        JOIN public.players p ON s.player_key = p.id
    """)
    with db_connection.connect() as connection:
        rows = [dict(row) for row in connection.execute(query, {"hours": COMPARISON_HOURS}).mappings()]

    def select(scan: str, queue_type: str)-> List[dict]:
        return [r for r in rows if r['scan'] == scan and r['queue_type'] == queue_type]

    return (
        select('current', 'RANKED_SOLO_5x5'),
        select('current', 'RANKED_FLEX_SR'),
        select('previous', 'RANKED_SOLO_5x5'),
        select('previous', 'RANKED_FLEX_SR'),
    )

def process_queue_changes(
    summ_id: str,
    current_rows: List[dict],
    previous_rows: List[dict],
    queue_name: str
) -> List[Dict[str, any]]:
    """
    Process ELO changes for a specific queue type and summoner.
    
    Args:
        summ_id: Summoner ID to process
        current_rows: Current scan rows for the queue
        previous_rows: Baseline scan rows for the queue
        queue_name: Display name for the queue (e.g., "Solo/Duo Queue")
        
    Returns:
        List containing change data if there are changes, empty list otherwise
    """
    current_row = next((row for row in current_rows if row['summ_id'] == summ_id), None)
    previous_row = next((row for row in previous_rows if row['summ_id'] == summ_id), None)
    if current_row is None or previous_row is None:
        return []
    
    change_info = calculate_elo_change(
        old_tier=previous_row['tier'],
        old_division=previous_row['rank'],
        old_lp=previous_row['league_points'],
        new_tier=current_row['tier'],
        new_division=current_row['rank'],
        new_lp=current_row['league_points']
    )
    
    # Skip players who did not actually move. The previous check compared the
    # message against "GOLD I" while the message reads "No change - GOLD I", so
    # it never matched and unchanged players were reported every run.
    if (
        change_info["lp_change"] == 0
        and change_info["tier_change"] is None
        and change_info["division_change"] is None
    ):
        return []

    return [{
        "summ_id": summ_id,
        "queue": queue_name,
        "tier": format_tier_rank(current_row['tier'], current_row['rank']),
        "lp": current_row['league_points'],
        "lp_change": change_info["lp_change"],
        "change": change_info["total_change"]
    }]

# -----------------------------

def get_queue_data() -> Tuple[List[dict], Dict[str, Tuple[List[dict], List[dict]]]]:
    """
    Fetch and organize queue data for processing.
    
    Returns:
        Tuple of (players, queue_data_dict) where queue_data_dict contains
        current and previous rows for each queue type
    """
    players = fetch_players(engine)
    if not players:
        return players, {}
    
    current_solo, current_flex, previous_solo, previous_flex = fetch_previous_elo(engine)
    
    queue_data = {
        "Solo/Duo Queue": (current_solo, previous_solo),
        "Flex Queue": (current_flex, previous_flex)
    }
    
    return players, queue_data





def track_elo_changes() -> List[Dict[str, any]]:
    """
    Track ELO changes for all summoners across all queue types.
    
    Returns:
        List of dictionaries containing change information for summoners with changes
    """
    logger.info("Starting ELO change tracking")
    players, queue_data = get_queue_data()
    
    if not players:
        logger.warning("No PUUID data found")
        return []
    
    if not queue_data:
        logger.warning("No queue data available")
        return []
    
    all_changes = []
    
    for row in players:
        summ_id = row['summ_id']
        
        for queue_name, (current_rows, previous_rows) in queue_data.items():
            changes = process_queue_changes(summ_id, current_rows, previous_rows, queue_name)
            all_changes.extend(changes)
    
    logger.info(f"Found {len(all_changes)} ELO changes")
    return all_changes

def fetch_winrate()-> Tuple[List[Dict[str, any]], List[Dict[str, any]]]:
    wr_solo = []
    wr_flex = []
    with engine.connect() as connection:
        query:str = """
        WITH latest_scans AS (
            SELECT
                p.summ_id,
                eh.queue_type,
                eh.tier,
                eh.rank,
                eh.league_points,
                eh.wins,
                eh.losses,
                eh.timestamp,
                ROW_NUMBER() OVER (
                    PARTITION BY eh.player_key, eh.queue_type
                    ORDER BY eh.timestamp DESC
                ) AS scan_number
            FROM public.elo_history eh
            JOIN public.players p
                ON eh.player_key = p.id
        ),
        filtered_scans AS (
            SELECT *
            FROM latest_scans
            WHERE scan_number = 1
        )
        SELECT
            summ_id,
            queue_type,
            tier,
            rank,
            league_points as lp,
            wins,
            losses,
            (wins + losses) AS total_games,
            COALESCE(
                ROUND(((wins::numeric / NULLIF(wins + losses, 0)) * 100)::numeric, 2),
                0
            ) AS win_rate,
            timestamp
        FROM filtered_scans
        ORDER BY win_rate DESC;
        """
        for row in connection.execute(text(query)).mappings():
            if row['queue_type'] == 'RANKED_SOLO_5x5':
                wr_solo.append({
                "summ_id": str(row['summ_id']),
                "tier": str(row['tier']),
                "rank": str(row['rank']),
                "lp": int(row['lp']),
                "wins": int(row['wins']),
                "losses": int(row['losses']),
                "total_games": int(row['total_games']),
                "win_rate": float(row['win_rate'])
            })
            else:
                wr_flex.append({
                "summ_id": str(row['summ_id']),
                "tier": str(row['tier']),
                "rank": str(row['rank']),
                "lp": int(row['lp']),
                "wins": int(row['wins']),
                "losses": int(row['losses']),
                "total_games": int(row['total_games']),
                "win_rate": float(row['win_rate'])
            })
        return wr_solo, wr_flex

def format_winrate_message(winrate_data: List[Dict[str, any]], queue_type: str = "Solo/Duo") -> str:
    """
    Format win rate data for WhatsApp messages.
    
    Args:
        winrate_data: List of dictionaries containing win rate information
        queue_type: Type of queue (e.g., "Solo/Duo" or "Flex")
        
    Returns:
        Formatted message string
    """
    if not winrate_data:
        return f"*{queue_type} Queue Win Rates:*\nNo win rate data available.\n"
    
    winrate_data.sort(key=lambda x: x['summ_id'].lower())
    
    message = f"*{queue_type} Queue Win Rates:*\n"
    
    for player in winrate_data:
        # Format tier and rank (e.g., "GOLD I" or "MASTER")
        tier_rank = f"{player['tier']} {player['rank']}" if player['rank'] else player['tier']
        
        # Format win rate and record (e.g., "60.0% | 12W-8L")
        win_rate = f"{player['win_rate']}%"
        record = f"{player['wins']}W-{player['losses']}L"
        
        message += f"{player['summ_id']} - {tier_rank} ({win_rate} | {record})\n"
    
    return message

def format_elo_changes_message(changes: list) -> str:
    """
    Format ELO changes with improved sorting logic
    """
    message = MESSAGE_HEADER
    
    # Group changes by queue type
    queue_groups = {}
    for change in changes:
        queue = change['queue']
        if queue not in queue_groups:
            queue_groups[queue] = []
        queue_groups[queue].append(change)
    
    # Format each queue group
    for queue, queue_changes in queue_groups.items():
        # Get the display name from QUEUE_TYPES, or use the queue value directly if not found
        queue_display = QUEUE_TYPES.get(queue, queue)
        message += f"*{queue_display}:*\n"
        
        # Sort changes by tier (ascending) and division (descending within tier)
        # This will show IRON IV first, then IRON III, II, I, then BRONZE IV, etc.
        queue_changes.sort(
            key=lambda x: (
                get_tier_index(x['tier'].split()[0]),  # Tier priority
                -get_division_index(x['tier'].split()[1]) if len(x['tier'].split()) > 1 else 0,  # Division priority (negative for desc)
                -x['lp']  # LP as tiebreaker (higher LP first)
            )
        )
        
        for change in queue_changes:
            message += (
                f"{change['summ_id']} - {change['tier']} ({change['lp']} LP) "
                f"{change['change']}\n"
            )
        message += "\n"
    
    return message.strip()

def convert_to_python_types(data: List[Dict[str, any]], is_top_changes: bool = False) -> List[Dict[str, any]]:
    """
    Convert pandas/numpy types to native Python types
    
    Args:
        data: List of dictionaries containing change data
        is_top_changes: Whether the data is for top changes (includes additional fields)
        
    Returns:
        List of dictionaries with converted types
    """
    result: list = []
    for item in data:
        if is_top_changes:
            converted = {
                "rank": int(item["rank"]),
                "summ_id": str(item["summ_id"]),
                "queue": item["queue"],
                "tier": item["tier"],
                "lp": int(item["lp"]),
                "change": item["change"],
                "lp_change": int(item["lp_change"]),
                "absolute_change": int(item["absolute_change"])
            }
        else:
            converted = {
                "summ_id": str(item["summ_id"]),
                "queue": item["queue"],
                "tier": item["tier"],
                "lp": int(item["lp"]),
                "lp_change": int(item["lp_change"]),
                "change": item["change"]
            }
        result.append(converted)
    return result

def main()->None:
    logger.info("Starting ELO tracker main process")
    changes = track_elo_changes()

    wr_solo, wr_flex = fetch_winrate()

    # Written even when nobody moved: otherwise latest.json keeps showing changes
    # that have since fallen out of the comparison window.
    logger.info("Processing ELO changes for output")
    # Format message for WhatsApp bot
    message = format_elo_changes_message(changes)

    python_changes = convert_to_python_types(changes)

    top_changes = get_top_changes(changes, 5)
    python_top_changes = convert_to_python_types(top_changes, is_top_changes=True)

    date_str, timestamp = get_current_date_time()

    data_dir, daily_dir = create_daily_directory("elo_changes")
    latest_path = os.path.join(data_dir, "latest.json")

    # Save message to file in daily directory
    filename = f"elo_changes_{timestamp}.json"
    file_path = os.path.join(daily_dir, filename)

    try:
        write_snapshot(file_path, latest_path, {
            "message": message,
            "timestamp": timestamp,
            "changes": python_changes,
            "top_changes": python_top_changes
        })
        logger.info(f"ELO changes saved to {file_path} and mirrored to latest.json")
    except Exception as e:
        logger.error(f"Failed to save ELO changes data: {e}", exc_info=True)

    if wr_solo or wr_flex:
        _, timestamp = get_current_date_time()
        data_dir, daily_dir = create_daily_directory("top_elo")
        file_path = os.path.join(daily_dir, f"top_elo_{timestamp}.json")

        try:
            write_snapshot(file_path, os.path.join(data_dir, "latest.json"), {
                "timestamp": timestamp,
                "solo": get_top_ranked(wr_solo),
                "flex": get_top_ranked(wr_flex)
            })
            logger.info(f"Top ranked players saved to {file_path} and mirrored to latest.json")
        except Exception as e:
            logger.error(f"Failed to save top ranked players: {e}", exc_info=True)

    if wr_solo:
        logger.info("Processing solo/duo winrate data")
        message = format_winrate_message(wr_solo, queue_type="Solo/Duo")
        _, timestamp = get_current_date_time()
        data_dir, daily_dir = create_daily_directory("winrate/solo")
        latest_path = os.path.join(data_dir, "latest.json")
        filename = f"winrate_solo_{timestamp}.json"
        file_path = os.path.join(daily_dir, filename)
        
        try:
            write_snapshot(file_path, latest_path, {
                "message": message,
                "timestamp": timestamp,
                "changes": wr_solo
            })
            logger.info(f"Solo winrate saved to {file_path} and mirrored to latest.json")
        except Exception as e:
            logger.error(f"Failed to save solo winrate data: {e}", exc_info=True)
    else:
        logger.warning("No solo/duo winrate data available")

    if wr_flex:
        logger.info("Processing flex winrate data")
        message = format_winrate_message(wr_flex, queue_type="Flex")
        _, timestamp = get_current_date_time()
        data_dir, daily_dir = create_daily_directory("winrate/flex")
        latest_path = os.path.join(data_dir, "latest.json")
        
        filename = f"winrate_flex_{timestamp}.json"
        file_path = os.path.join(daily_dir, filename)
        
        try:
            write_snapshot(file_path, latest_path, {
                "message": message,
                "timestamp": timestamp,
                "changes": wr_flex
            })
            logger.info(f"Flex winrate saved to {file_path} and mirrored to latest.json")
        except Exception as e:
            logger.error(f"Failed to save flex winrate data: {e}", exc_info=True)
    else:
        logger.warning("No flex winrate data available")

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        logger.error(f"Unhandled exception in main: {e}", exc_info=True)
        raise
