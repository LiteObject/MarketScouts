from marketscouts.db import EXPECTED_TABLES, init_db, table_names


def test_init_db_creates_expected_tables(tmp_path):
    database_path = tmp_path / "state.db"

    init_db(database_path)

    assert EXPECTED_TABLES.issubset(table_names(database_path))
