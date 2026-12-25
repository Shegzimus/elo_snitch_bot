"""Google Sheet rows -> player records."""

from datetime import datetime

from fetch_google_forms_data import parse_responses

HEADER = ["Timestamp", "Region", "Summoner ID (case sensitive)", "Tag line (e.g #EUW) "]


def test_row_is_mapped_and_normalised():
    assert parse_responses([HEADER, ["6/7/2025 14:03:54", "EUW", " Shegz\u2069", "#EUW "]]) == [{
        "summ_id": "Shegz", "player_tag": "EUW", "region": "EUW",
        "registered_at": datetime(2025, 6, 7, 14, 3, 54),
    }]


def test_short_and_blank_rows_are_dropped():
    """The Sheets API omits trailing empty cells."""
    assert parse_responses([HEADER, ["6/7/2025 14:03:54", "EUW", "NoTag"], []]) == []


def test_oldest_first_with_unparseable_timestamps_last():
    rows = [["garbage", "EUW", "c", "1"], ["6/10/2025 1:00:00", "EUW", "b", "1"], ["6/9/2025 1:00:00", "EUW", "a", "1"]]
    records = parse_responses([HEADER] + rows)
    assert [r["summ_id"] for r in records] == ["a", "b", "c"]
    assert records[-1]["registered_at"] is None


def test_no_rows():
    assert parse_responses([]) == []
    assert parse_responses([HEADER]) == []
