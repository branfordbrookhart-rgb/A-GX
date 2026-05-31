from __future__ import annotations

import pandas as pd
import pytest

from data_sync.sync_validate import build_validation_report
from data_sync.upsert import upsert_dataframe


@pytest.fixture
def conn(tmp_path):
    import duckdb

    connection = duckdb.connect(str(tmp_path / "validate.duckdb"))
    try:
        yield connection
    finally:
        connection.close()


def test_build_validation_report_flags_missing_index_and_daily_basic_gap(conn):
    upsert_dataframe(
        conn,
        "trade_cal",
        pd.DataFrame(
            [
                {
                    "exchange": "SSE",
                    "cal_date": "20240102",
                    "is_open": "1",
                    "pretrade_date": "20231229",
                }
            ]
        ),
        ["exchange", "cal_date"],
    )
    upsert_dataframe(
        conn,
        "stock_basic",
        pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "name": "平安银行",
                    "list_date": "19910403",
                    "delist_date": None,
                }
            ]
        ),
        ["ts_code"],
    )
    upsert_dataframe(
        conn,
        "namechange",
        pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "name": "*ST平安",
                    "start_date": "20200101",
                    "end_date": None,
                }
            ]
        ),
        ["ts_code", "start_date", "name"],
    )
    upsert_dataframe(
        conn,
        "prices",
        pd.DataFrame([{"ts_code": "000001.SZ", "trade_date": "20240102", "close": 10.0}]),
        ["ts_code", "trade_date"],
    )
    upsert_dataframe(
        conn,
        "index_prices",
        pd.DataFrame(
            [
                {"ts_code": "000001.SH", "trade_date": "20240102", "close": 3000.0},
                {"ts_code": "000300.SH", "trade_date": "20240102", "close": 4000.0},
            ]
        ),
        ["ts_code", "trade_date"],
    )

    report = build_validation_report(conn, trade_date="20240102", days=7)

    assert report["status"] == "failed"
    assert report["checks"]["daily_basic_latest"]["status"] == "failed"
    assert report["checks"]["index_prices"]["missing_codes"] == ["000905.SH", "000852.SH"]
    assert report["checks"]["prices_without_daily_basic"]["missing_count"] == 1
    assert conn.execute("SELECT COUNT(*) FROM validation_report").fetchone()[0] == 1


def test_build_validation_report_flags_duplicate_primary_keys(conn):
    conn.execute(
        """
        CREATE TABLE prices AS
        SELECT *
        FROM (
            VALUES
                ('000001.SZ', '20240102', 10.0),
                ('000001.SZ', '20240102', 10.1)
        ) AS t(ts_code, trade_date, close)
        """
    )
    upsert_dataframe(
        conn,
        "trade_cal",
        pd.DataFrame([{"exchange": "SSE", "cal_date": "20240102", "is_open": "1"}]),
        ["exchange", "cal_date"],
    )

    report = build_validation_report(conn, trade_date="20240102", days=7)

    assert report["checks"]["duplicates"]["status"] == "failed"
    assert report["checks"]["duplicates"]["tables"]["prices"] == 1
