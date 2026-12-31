"""Balanced teams for the bot's !lobby, and !register to set up players for it.

Only the bot's owner can use them; bot.js checks.

    python lobby.py new <names and tags> [tagged WhatsApp ids]
    python lobby.py next                                 the next best teams for the last lobby
    python lobby.py swap <out, in> [tagged WhatsApp ids]  replace one person and balance again
    python lobby.py register <names and tags> [tagged WhatsApp ids]

Names are separated by commas or new lines, and "josh:mid/top" sets roles for this
lobby only. A tag is "@" and digits, as WhatsApp sends it. stdout is exactly one JSON object. Logs go to stderr.
"""

import json
import re
import sys
from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy import text

import config
import links
from balancer import GUESS, MAX_CHANCE, ROLES as ROLE_ORDER, NoLineup, balance
from links import parse_roles
from logger_config import setup_logger
from ranks import fetch_ranks, refresh_guests, riot_id, scrim_ranks
from ratings import rate
from scrims import ROLES, fetch_scrims

logger = setup_logger(__name__, 'lobby.log')


class RejectedLobby(Exception):
    """No teams can be made. The message is shown in the group."""


# --- Who is meant ----------------------------------------------------------------

def load_people(db_connection: object, scrims: List[dict]) -> Dict[str, dict]:
    """Everyone the bot knows, by Riot ID: scrim players, linked accounts and the sign-up sheet."""
    people: Dict[str, dict] = {}

    def add(name: str, tag: str, puuid: str = None) -> dict:
        return people.setdefault(riot_id(name, tag), {
            "key": riot_id(name, tag), "name": name, "puuid": puuid, "games": Counter(),
            "whatsapp_id": None, "roles": None, "out": False})

    by_puuid: Dict[str, dict] = {}
    for scrim in scrims:  # Newest first, so people keep their newest name.
        for player in scrim["players"]:
            if player["puuid"] not in by_puuid:
                by_puuid[player["puuid"]] = add(player["riot_name"], player["riot_tag"], player["puuid"])
            if player["position"] in ROLES:
                by_puuid[player["puuid"]]["games"][ROLES[player["position"]]] += 1

    with db_connection.connect() as connection:
        linked = connection.execute(text("""
            SELECT whatsapp_id, riot_name, riot_tag, scrim_puuid,
                   CASE WHEN today_until > :now THEN today_roles ELSE roles END AS roles,
                   today_until > :now AND today_roles = '{}' AS out
            FROM public.links
        """), {"now": datetime.now()}).mappings().all()
        sheet = connection.execute(text("SELECT summ_id, player_tag FROM public.players")).all()
    for link in linked:
        person = by_puuid.get(link["scrim_puuid"]) or add(link["riot_name"], link["riot_tag"])
        person.update({field: link[field] for field in ("whatsapp_id", "roles", "out")})
    for row in sheet:
        add(row.summ_id, row.player_tag)
    return people


def find_by_name(typed: str, people: Dict[str, dict]) -> List[dict]:
    """Who `typed` can mean: the full name if there is one, then its start, then any part of it."""
    typed = typed.lower()
    for matches in (lambda p: typed in (p["name"].lower(), p["key"]),
                    lambda p: p["name"].lower().startswith(typed),
                    lambda p: typed in p["name"].lower()):
        found = [person for person in people.values() if matches(person)]
        # Someone with scrims is meant rather than a namesake on the sheet.
        found = [person for person in found if person["puuid"]] or found
        if found:
            return found
    return []


def read_names(typed: str, tagged: List[str], people: Dict[str, dict], words: tuple = ()) -> Dict[str, Optional[List[str]]]:
    """Everyone in the message by Riot ID, with the roles typed after them. Reports every problem at once.

    `words` are accepted in place of roles.
    """
    by_number = {whatsapp_id.split("@")[0]: whatsapp_id for whatsapp_id in tagged}
    linked = {person["whatsapp_id"]: person for person in people.values() if person["whatsapp_id"]}
    chosen: Dict[str, Optional[List[str]]] = {}
    problems = []
    for token in re.split(r"[,;\n]|(@\d{5,}(?:\s*:\s*[a-zA-Z/]+)?)", typed):
        token, _, typed_roles = (part.strip() for part in (token or "").partition(":"))
        roles = [typed_roles.lower()] if typed_roles.lower() in words else parse_roles(typed_roles) if typed_roles else None
        if typed_roles and not roles:
            problems.append(f"I don't know the role in \"{token}:{typed_roles}\". Write it like josh:mid or josh:mid/top.")
        whatsapp_id = by_number.get(token[1:]) if token.startswith("@") else None
        # "@Name" typed without picking the contact is just a name.
        for name in [token] if whatsapp_id else filter(None, map(str.strip, token.split("@"))):
            if whatsapp_id:
                found = [linked[whatsapp_id]] if whatsapp_id in linked else []
                unknown = f"{token} is not linked yet. Send !register {token} TheirName#TAG first, or type their League name."
            else:
                found = find_by_name(name, people)
                unknown = f"I don't know \"{name}\"."
            if not found:
                problems.append(unknown)
            elif len(found) > 1:
                options = ", ".join(sorted(p["name"] for p in found)[:4])
                problems.append(f"\"{name}\" could be {options}. Type more of the name.")
            elif found[0]["key"] in chosen:
                problems.append(f"{found[0]['name']} is in there twice.")
            else:
                chosen[found[0]["key"]] = roles
    if problems:
        raise RejectedLobby("\n".join(problems))
    return chosen


# --- Making the teams --------------------------------------------------------------

def role_choices(person: dict) -> Dict[str, int]:
    """The level of each role they accept, see GUESS in balancer.py."""
    roles, games = person["roles"], person["games"]
    if roles:
        choices = {role: level for level, role in enumerate(roles) if role != "fill"}
        if "fill" in roles:
            choices = {role: choices.get(role, len(roles) - 1) for role in ROLE_ORDER}
        return choices
    if not games:
        return dict.fromkeys(ROLE_ORDER, 0)  # Nothing to go by, and the message says so.
    # Nothing registered: what they played most in scrims. Equal counts are equal choices.
    counts = sorted(set(games.values()), reverse=True)
    return {role: counts.index(games[role]) if games[role] else GUESS for role in ROLE_ORDER}


def make_options(chosen: Dict[str, Optional[List[str]]], people: Dict[str, dict], scrims: List[dict], ranks: Dict[str, int]) -> List[dict]:
    """The best teams as the bot shows them."""
    by_puuid = scrim_ranks(scrims, ranks)
    ratings, start, _ = rate(scrims, by_puuid)
    # Roles set for this lobby beat !today, and load_people() let that beat !roles.
    ten = [{**people[key], "roles": roles or people[key]["roles"]} for key, roles in chosen.items()]
    choices = [role_choices(person) for person in ten]
    options = balance([{"name": person["name"], "rating": ratings.get(person["puuid"], ranks.get(person["key"], start)),
                        "choices": choice, "games": person["games"]} for person, choice in zip(ten, choices)])

    def names(condition) -> List[str]:
        return [person["name"] for person in ten if condition(person)]

    notes = {
        "no_rank": names(lambda p: p["key"] not in ranks and p["puuid"] not in by_puuid),
        "guessed": names(lambda p: not p["roles"] and p["games"]),
        "no_roles": names(lambda p: not p["roles"] and not p["games"]),
    }
    return [{
        "blue_chance": round(100 * option["chance"]),
        "even": abs(option["chance"] - 0.5) <= MAX_CHANCE - 0.5 + 1e-9,
        "lanes": [{"role": role, **{side: {"name": ten[index]["name"], "choice": choices[index][role]}
                                    for side, index in zip(("blue", "red"), pair)}}
                  for role, pair in zip(ROLE_ORDER, option["lineup"])],
        **notes,
    } for option in options]


def check_playing(keys: List[str], people: Dict[str, dict]) -> None:
    out = [people[key]["name"] for key in keys if key in people and people[key]["out"]]
    if out:
        raise RejectedLobby("\n".join(f"{name} has deregistered from scrims this evening." for name in out)
                            + f"\nPick someone else, or bring them back with !register {', '.join(out)}")


def last_lobby(db_connection: object) -> dict:
    with db_connection.connect() as connection:
        row = connection.execute(text(
            "SELECT id, players, options, shown FROM public.lobbies ORDER BY id DESC LIMIT 1")).mappings().first()
    if not row:
        raise RejectedLobby("There is no lobby yet. Send !lobby followed by the 10 players.")
    return dict(row)


def new_lobby(db_connection: object, typed: str, *tagged: str) -> dict:
    scrims = fetch_scrims(db_connection)
    people = load_people(db_connection, scrims)
    return save_lobby(db_connection, read_names(typed, list(tagged), people), people, scrims)


def save_lobby(db_connection: object, chosen: Dict[str, Optional[List[str]]], people: Dict[str, dict],
               scrims: List[dict]) -> dict:
    check_playing(list(chosen), people)
    if len(chosen) != 10:
        raise RejectedLobby(f"A lobby needs 10 players and I count {len(chosen)}: "
                            + ", ".join(people[key]["name"] for key in chosen))
    # Signed-up players are scanned every hour, only the others need a lookup.
    ranks = fetch_ranks(db_connection)
    if any(key not in ranks for key in chosen):
        refresh_guests(db_connection, [key for key in chosen if key not in ranks])
        ranks = fetch_ranks(db_connection)
    try:
        options = make_options(chosen, people, scrims, ranks)
    except NoLineup as e:
        raise RejectedLobby(f"{e}\nAsk someone to be flexible, or set a role yourself, for example josh:mid/support.")
    with db_connection.begin() as connection:
        connection.execute(text("""
            INSERT INTO public.lobbies (created_at, players, options)
            VALUES (:created_at, CAST(:players AS JSONB), CAST(:options AS JSONB))
        """), {"created_at": datetime.now(), "players": json.dumps([{"key": key, "roles": roles} for key, roles in chosen.items()]),
             "options": json.dumps(options)})
    return {"status": "balanced", "lobby": options[0]}


def next_option(db_connection: object) -> dict:
    lobby = last_lobby(db_connection)
    shown = lobby["shown"] + 1
    if shown >= len(lobby["options"]):
        raise RejectedLobby("Those were all the good options. Send !lobby again to start over.")
    check_playing([player["key"] for player in lobby["players"]], load_people(db_connection, fetch_scrims(db_connection)))
    with db_connection.begin() as connection:
        connection.execute(text("UPDATE public.lobbies SET shown = :shown WHERE id = :id"),
                           {"shown": shown, "id": lobby["id"]})
    return {"status": "balanced", "lobby": lobby["options"][shown]}


def swap(db_connection: object, typed: str, *tagged: str) -> dict:
    playing = {player["key"]: player["roles"] for player in last_lobby(db_connection)["players"]}
    scrims = fetch_scrims(db_connection)
    people = load_people(db_connection, scrims)
    pair = read_names(typed, list(tagged), people)
    leaving = [key for key in pair if key in playing]
    if len(pair) != 2 or len(leaving) != 1:
        raise RejectedLobby("Name one player who leaves and one who joins, for example: !lobby swap endar, k4t")
    if any(key not in people for key in playing):
        raise RejectedLobby("Someone in the last lobby changed their name. Send !lobby with all 10 players again.")
    joining = next(key for key in pair if key not in playing)
    return save_lobby(db_connection, {joining if key == leaving[0] else key: pair[joining] if key == leaving[0] else roles
                                      for key, roles in playing.items()}, people, scrims)


def register(db_connection: object, typed: str, *tagged: str) -> dict:
    """Do !link or !today for other people."""
    linking = re.fullmatch(r"@(\d{5,})\s+([^,\n]+#[^,\n]+)", typed.strip())
    if linking:
        whatsapp_id = next((tag for tag in tagged if tag.split("@")[0] == linking[1]), None)
        if not whatsapp_id:
            raise RejectedLobby("Pick the person from the list WhatsApp shows after you type @.")
        result = links.run(db_connection, "link", whatsapp_id, linking[2])
        return {**result, "status": "linked_other"} if result["status"] == "linked" else result

    people = load_people(db_connection, fetch_scrims(db_connection))
    chosen = read_names(typed, list(tagged), people, words=("off",))
    unlinked = [people[key]["name"] for key in chosen if not people[key]["whatsapp_id"]]
    if unlinked:
        raise RejectedLobby(f"Not linked yet: {', '.join(unlinked)}. Tag them with their Riot ID first, "
                            "for example: !register @Endar Endar#EUW")
    if not chosen:
        raise RejectedLobby("Name at least one player, for example: !register endar:adc/mid")
    evening = {key: [] if roles == ["off"] else roles for key, roles in chosen.items()}
    with db_connection.begin() as connection:
        for key, roles in evening.items():
            links.save_today(connection, people[key]["whatsapp_id"], roles)
    return {"status": "registered", "players": [{"name": people[key]["name"], "roles": roles}
                                                for key, roles in evening.items()]}


ACTIONS = {"new": new_lobby, "next": next_option, "swap": swap, "register": register}


def run(db_connection: object, action: str, *arguments: str) -> dict:
    try:
        return ACTIONS[action](db_connection, *arguments)
    except RejectedLobby as e:
        return {"status": "rejected", "reason": str(e)}


if __name__ == "__main__":
    try:
        print(json.dumps(run(config.get_engine(), *sys.argv[1:])))
    except Exception as e:
        logger.error(f"Unhandled exception in main: {e}", exc_info=True)
        raise
