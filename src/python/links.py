"""Connects WhatsApp accounts to League accounts, for the bot's !link and !unlink,
and keeps the roles from !roles and !today.

    python links.py link <whatsapp id> <Name#TAG>
    python links.py unlink <whatsapp id>
    python links.py unlink-account <Name#TAG>     (the bot's owner only; bot.js checks)
    python links.py roles <whatsapp id> [<roles, best first>]
    python links.py today <whatsapp id> [<roles, best first> | off | on]

stdout is exactly one JSON object saying what happened. Logs go to stderr.
"""

import json
import re
import sys
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

import requests
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

import config
from logger_config import setup_logger
from scrims import ROLES, clean_name, write_snapshot

logger = setup_logger(__name__, 'links.log')


class RejectedLink(Exception):
    """The link cannot be made. The message is shown in the group."""


def parse_riot_id(riot_id: str) -> Tuple[str, str]:
    name, _, tag = clean_name(riot_id).rpartition('#')
    if not name.strip() or not tag.strip():
        raise RejectedLink("I need your full Riot ID with the tag, for example: !link YourName#EUW")
    return name.strip(), tag.strip()


def find_in_scrims(db_connection: object, name: str, tag: str) -> Optional[dict]:
    """The player of that name in the newest scrim they appear in."""
    with db_connection.connect() as connection:
        row = connection.execute(text("""
            SELECT riot_name, riot_tag, puuid FROM public.scrim_players
            WHERE lower(riot_name) = lower(:name) AND lower(riot_tag) = lower(:tag)
            ORDER BY split_part(match_id, '_', 2)::bigint DESC
            LIMIT 1
        """), {"name": name, "tag": tag}).mappings().first()
    return dict(row) if row else None


def find_at_riot(name: str, tag: str) -> Tuple[str, str]:
    """The Riot ID as Riot spells it. Raises if there is no such account."""
    quote = requests.utils.quote
    try:
        response = requests.get(
            f"{config.RIOT_ACCOUNT_BASE_URL}/riot/account/v1/accounts/by-riot-id/"
            f"{quote(name, safe='')}/{quote(tag, safe='')}",
            headers=config.riot_headers(), timeout=15)
        status = response.status_code
    except requests.RequestException as e:
        logger.error(f"Account lookup failed: {e}")
        status = None
    if status == 200:
        account = response.json()
        return account.get("gameName") or name, account.get("tagLine") or tag
    if status == 404:
        raise RejectedLink(f"Riot has no account called {name}#{tag}. Check the spelling and the tag.")
    logger.error(f"Riot API returned {status}")
    raise RejectedLink("Could not check that account with Riot right now. "
                       "The Riot key may have expired. Try again later.")


def link(db_connection: object, whatsapp_id: str, riot_id: str) -> dict:
    """Connect an account, replacing the sender's earlier link."""
    name, tag = parse_riot_id(riot_id)
    # A name from a stored scrim is known to exist, so it works without a Riot key.
    played = find_in_scrims(db_connection, name, tag)
    if not played:
        name, tag = find_at_riot(name, tag)
        played = find_in_scrims(db_connection, name, tag)
    if played:
        name, tag = played["riot_name"], played["riot_tag"]
    puuid = played["puuid"] if played else None

    taken = RejectedLink(f"{name}#{tag} is already linked to someone else in this group. "
                         "If it is yours, ask the owner of the bot to remove that link.")
    try:
        with db_connection.begin() as connection:
            # The unique index misses an account that was linked under an older name.
            if connection.execute(text("""
                SELECT 1 FROM public.links WHERE scrim_puuid = :puuid AND whatsapp_id <> :whatsapp_id
            """), {"puuid": puuid, "whatsapp_id": whatsapp_id}).first():
                raise taken
            connection.execute(text("""
                INSERT INTO public.links (whatsapp_id, riot_name, riot_tag, scrim_puuid)
                VALUES (:whatsapp_id, :name, :tag, :puuid)
                ON CONFLICT (whatsapp_id) DO UPDATE
                SET riot_name = :name, riot_tag = :tag, scrim_puuid = :puuid, linked_at = now()
            """), {"whatsapp_id": whatsapp_id, "name": name, "tag": tag, "puuid": puuid})
    except IntegrityError:
        raise taken
    return {"status": "linked", "name": f"{name}#{tag}"}


def unlink(db_connection: object, whatsapp_id: str) -> dict:
    with db_connection.begin() as connection:
        row = connection.execute(text("""
            DELETE FROM public.links WHERE whatsapp_id = :whatsapp_id RETURNING riot_name, riot_tag
        """), {"whatsapp_id": whatsapp_id}).first()
    if not row:
        raise RejectedLink("Your WhatsApp is not linked to a League account.")
    return {"status": "unlinked", "name": f"{row.riot_name}#{row.riot_tag}"}


def unlink_account(db_connection: object, riot_id: str) -> dict:
    name, tag = parse_riot_id(riot_id)
    with db_connection.begin() as connection:
        row = connection.execute(text("""
            DELETE FROM public.links
            WHERE lower(riot_name) = lower(:name) AND lower(riot_tag) = lower(:tag)
            RETURNING riot_name, riot_tag
        """), {"name": name, "tag": tag}).first()
    if not row:
        raise RejectedLink(f"Nobody is linked to {name}#{tag}.")
    return {"status": "unlinked", "name": f"{row.riot_name}#{row.riot_tag}"}


ROLE_NAMES = {**{role: role for role in (*ROLES.values(), "fill")},
              "jg": "jungle", "jgl": "jungle", "middle": "mid", "bot": "adc", "bottom": "adc", "sup": "support", "supp": "support"}
# An evening of scrims ends at this hour of the next morning.
DAY_ENDS: int = 6


def parse_roles(typed: str) -> Optional[List[str]]:
    """"Jg, ADC fill" -> ["jungle", "adc", "fill"], or None if it is not a list of different roles."""
    chosen = [ROLE_NAMES.get(word) for word in re.split(r"[\s,/]+", typed.lower().strip())]
    if None in chosen or len(set(chosen)) != len(chosen) or "fill" in chosen[:-1]:
        return None
    return chosen


def evening_end(now: datetime) -> datetime:
    end = now.replace(hour=DAY_ENDS, minute=0, second=0, microsecond=0)
    return end if now < end else end + timedelta(days=1)


def save_today(connection: object, whatsapp_id: str, chosen: Optional[List[str]]) -> None:
    """Roles for this evening. An empty list means they are not playing, None that nothing special is set."""
    connection.execute(text("""
        UPDATE public.links SET today_roles = :roles, today_until = :until WHERE whatsapp_id = :whatsapp_id
    """), {"roles": chosen, "until": None if chosen is None else evening_end(datetime.now()), "whatsapp_id": whatsapp_id})


def set_roles(db_connection: object, whatsapp_id: str, typed: str, today: bool) -> dict:
    """Save the roles typed after !roles or !today. Without any, only show what is saved."""
    word = typed.strip().lower() if today else ""
    # "on" takes back "off" and goes back to the usual roles.
    chosen = {"off": [], "on": None}[word] if word in ("off", "on") else parse_roles(typed) if typed else None
    if typed and not chosen and word not in ("off", "on"):
        raise RejectedLink("Send the roles you will play, best first, for example: "
                           f"!{'today adc' if today else 'roles jungle adc mid'}\n"
                           "The roles are top, jungle, mid, adc and support. End with fill if you play anything else too.")
    with db_connection.begin() as connection:
        if typed and today:
            save_today(connection, whatsapp_id, chosen)
        elif typed:
            connection.execute(text("UPDATE public.links SET roles = :roles WHERE whatsapp_id = :whatsapp_id"),
                               {"roles": chosen, "whatsapp_id": whatsapp_id})
        row = connection.execute(text("""
            SELECT riot_name, roles, CASE WHEN today_until > :now THEN today_roles END AS today
            FROM public.links WHERE whatsapp_id = :whatsapp_id
        """), {"whatsapp_id": whatsapp_id, "now": datetime.now()}).first()
    if not row:
        raise RejectedLink("I need to know your League account first. Send !link YourName#EUW, then try again.")
    if today:
        status = "today_on" if word == "on" else "today_off" if row.today == [] else "today"
        return {"status": status, "name": row.riot_name, "today": row.today}
    return {"status": "roles", "name": row.riot_name, "roles": row.roles, "today": row.today}


def roles(db_connection: object, whatsapp_id: str, typed: str = "") -> dict:
    return set_roles(db_connection, whatsapp_id, typed, today=False)


def today(db_connection: object, whatsapp_id: str, typed: str = "") -> dict:
    return set_roles(db_connection, whatsapp_id, typed, today=True)


ACTIONS = {"link": link, "unlink": unlink, "unlink-account": unlink_account, "roles": roles, "today": today}


def run(db_connection: object, action: str, *arguments: str) -> dict:
    try:
        result = ACTIONS[action](db_connection, *arguments)
    except RejectedLink as e:
        return {"status": "rejected", "reason": str(e)}
    # The bot reads links from the scrim snapshot.
    write_snapshot(db_connection)
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(run(config.get_engine(), *sys.argv[1:])))
    except Exception as e:
        logger.error(f"Unhandled exception in main: {e}", exc_info=True)
        raise
