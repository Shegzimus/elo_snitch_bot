import unicodedata
from datetime import datetime
from typing import List, Optional
from urllib.parse import quote

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account
from sqlalchemy import text

import config
from logger_config import setup_logger

logger = setup_logger(__name__, 'fetch_google_forms_data.log')

engine = config.get_engine()  # requires the Postgres container to be running

# Our field name -> the form question, exactly as it appears in the header row.
SHEET_COLUMNS = {
    'registered_at': 'Timestamp',
    'player_tag': 'Tag line (e.g #EUW) ',
    'summ_id': 'Summoner ID (case sensitive)',
    'region': 'Region',
}


def test_network_connectivity() -> None:
    """Test if we can reach Google's servers with proper SSL context"""
    logger.info("Testing network connectivity to Google services")
    import socket
    import ssl

    test_hosts = [
        ('accounts.google.com', 443, '/.well-known/openid-configuration'),
        ('sheets.googleapis.com', 443, '/$discovery/rest?version=v4'),
        ('www.google.com', 443, '/')
    ]

    for host, port, path in test_hosts:
        try:
            logger.info(f"Testing connection to {host}:{port}...")

            context = ssl.create_default_context()
            context.check_hostname = True
            context.verify_mode = ssl.CERT_REQUIRED

            with socket.create_connection((host, port), timeout=10) as sock:
                logger.debug(f"TCP connection to {host}:{port} successful")

                with context.wrap_socket(sock, server_hostname=host) as ssock:
                    logger.debug(f"SSL handshake successful. Protocol: {ssock.version()}")

                    request = f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n"
                    ssock.sendall(request.encode())
                    response = ssock.recv(4096).decode()
                    status_line = response.split('\r\n')[0]
                    logger.debug(f"HTTP request successful. Status: {status_line}")

        except Exception as e:
            logger.error(f"Error connecting to {host}:{port}: {str(e)}")
            import traceback
            logger.debug(traceback.format_exc())


def normalize_riot_component(value) -> str:
    """Clean one half of a Riot ID as submitted through the Google Form.

    Form responses arrive with characters Riot's API ignores but a unique index
    does not: trailing spaces, non-breaking spaces, and bidi isolates
    (U+2066/U+2069) or zero-width joiners pasted in from phone keyboards. A '#'
    is also stripped anywhere in the string -- people type it into the tag field
    in inconsistent positions.

    Mirrors public.normalize_riot_component in sql/migrations/002.
    """
    if not isinstance(value, str):
        return ''
    # NFKC folds non-breaking spaces and other compatibility forms to ASCII.
    value = unicodedata.normalize('NFKC', value)
    # Category Cf is "format" -- zero-width and bidi control characters.
    value = ''.join(ch for ch in value if unicodedata.category(ch) != 'Cf')
    return value.replace('#', '').strip()


def parse_timestamp(value: str) -> Optional[datetime]:
    """Google Forms writes US-style M/D/YYYY H:MM:SS. None if it is anything else."""
    try:
        return datetime.strptime(value, '%m/%d/%Y %H:%M:%S')
    except ValueError:
        return None


def parse_responses(values: List[list]) -> List[dict]:
    """Turn raw sheet rows (header first) into player records, oldest first."""
    if not values:
        return []

    header = values[0]
    columns = {field: header.index(title) for field, title in SHEET_COLUMNS.items()}

    records = []
    for row in values[1:]:
        # The Sheets API omits trailing empty cells, so rows vary in length.
        row = row + [''] * (len(header) - len(row))
        record = {
            'summ_id': normalize_riot_component(row[columns['summ_id']]),
            'player_tag': normalize_riot_component(row[columns['player_tag']]),
            'region': row[columns['region']] or None,
            'registered_at': parse_timestamp(row[columns['registered_at']]),
        }
        # Drop submissions we cannot build a Riot ID from.
        if record['summ_id'] and record['player_tag']:
            records.append(record)

    return sorted(records, key=lambda r: r['registered_at'] or datetime.max)


def fetch_google_sheet_data(range_name: str = None) -> List[dict]:
    """Read form responses from the Google Sheet as normalised player records."""
    range_name = range_name or config.GOOGLE_SHEET_RANGE
    sheet_id = config.google_sheet_id()
    credentials_path = config.GOOGLE_CREDENTIALS_PATH

    if not credentials_path.exists():
        raise ValueError(
            f"Google Cloud credentials file not found at: {credentials_path}\n"
            "Please follow these steps to set up credentials:\n"
            "1. Go to Google Cloud Console (https://console.cloud.google.com/)\n"
            "2. Create a new project or select an existing one\n"
            "3. Enable the Google Sheets API\n"
            "4. Create a service account and download the JSON key file\n"
            f"5. Save the file as 'credentials.json' at: {credentials_path.parent}"
        )

    creds = service_account.Credentials.from_service_account_file(
        str(credentials_path),
        scopes=['https://www.googleapis.com/auth/spreadsheets.readonly'],
    )
    # One GET, so the REST endpoint is called directly: google-api-python-client
    # adds over 100MB to the image for it.
    response = AuthorizedSession(creds).get(
        f"https://sheets.googleapis.com/v4/spreadsheets/{quote(sheet_id, safe='')}"
        f"/values/{quote(range_name, safe='')}",
        timeout=30,
    )
    response.raise_for_status()
    return parse_responses(response.json().get('values', []))


def upsert_players(records: List[dict]) -> int:
    """Insert any player not already registered. Returns the number added.

    Keyed on the Riot ID rather than sheet position, so re-ordering or deleting
    rows in the sheet can no longer reassign a player's ELO history.
    """
    if not records:
        logger.info("No form responses to load")
        return 0

    statement = text("""
        INSERT INTO public.players (summ_id, player_tag, region, registered_at)
        VALUES (:summ_id, :player_tag, :region, :registered_at)
        ON CONFLICT (lower(summ_id), lower(player_tag)) DO NOTHING
    """)

    with engine.begin() as connection:
        result = connection.execute(statement, records)
        inserted = result.rowcount if result.rowcount and result.rowcount > 0 else 0

    logger.info(f"{inserted} new player(s) registered out of {len(records)} responses")
    return inserted


def main():
    logger.info("Starting Google Forms data fetch process")
    records = fetch_google_sheet_data()
    if not records:
        logger.warning("No data was fetched from Google Sheets")
        return

    logger.info(f"Fetched {len(records)} valid entries from Google Sheets")
    upsert_players(records)
    logger.info("Google Forms data fetch process completed")


if __name__ == "__main__":
    try:
        test_network_connectivity()
        main()
    except Exception as e:
        logger.error(f"Unhandled exception in main: {e}", exc_info=True)
        print("\nTroubleshooting steps:")
        print("1. Verify your internet connection")
        print("2. Check if the Google Sheet ID is correct and shared with the service account")
        print("3. Ensure the Google Sheets API is enabled in your Google Cloud project")
        print("4. Verify the service account has the correct permissions")
        print("5. Check if your system time is synchronized")
        raise
