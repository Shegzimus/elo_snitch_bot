"""Connects WhatsApp accounts to League accounts, for the bot's !link and !unlink.

    python links.py link <whatsapp id> <Name#TAG>
    python links.py unlink <whatsapp id>
    python links.py unlink-account <Name#TAG>     (the bot's owner only; bot.js checks)

stdout is exactly one JSON object saying what happened. Logs go to stderr.
"""

import json
import sys
from typing import Optional, Tuple

import requests
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

import config
from logger_config import setup_logger
from scrims import clean_name, write_snapshot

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


ACTIONS = {"link": link, "unlink": unlink, "unlink-account": unlink_account}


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
