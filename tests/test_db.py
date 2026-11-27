from datetime import datetime, timezone

from marketscouts.db import (
    EXPECTED_TABLES,
    connect,
    init_db,
    insert_raw_event,
    table_names,
)
from marketscouts.models import AssetClass, RawEvent


def test_init_db_creates_expected_tables(tmp_path):
    database_path = tmp_path / "state.db"

    init_db(database_path)

    assert EXPECTED_TABLES.issubset(table_names(database_path))


def test_insert_raw_event_is_idempotent(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)
    event = RawEvent(
        source="sec_form4",
        source_id="0000000000-26-000001:0",
        asset="AAPL",
        asset_class=AssetClass.equity,
        event_type="form4_purchase",
        occurred_at=datetime(2026, 1, 3, tzinfo=timezone.utc),
        url="https://www.sec.gov/example",
        payload={"transaction_value_usd": 100000},
    )

    first_id = insert_raw_event(database_path, event)
    second_id = insert_raw_event(database_path, event)

    assert first_id == second_id
    with connect(database_path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0]
    assert count == 1
