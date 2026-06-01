from __future__ import annotations

import pandas as pd
import pytest

from data_sync.sync_metadata import ensure_metadata_tables, write_data_coverage
from data_sync.sync_validate import check_data_exists
from data_sync.tushare_client import TushareClient, sync_daily_basic_trade_date
from data_sync.upsert import upsert_dataframe


@pytest.fixture
def conn(tmp_path):
    import duckdb

    connection = duckdb.connect(str(tmp_path / "data_sync.duckdb"))
    try:
        yield connection
    finally:
        connection.close()


def test_upsert_dataframe_skips_empty_frame_and_logs(conn):
    result = upsert_dataframe(
        conn,
        "daily_basic",
        pd.DataFrame(columns=["ts_code", "trade_date", "turnover_rate"]),
        ["ts_code", "trade_date"],
        start_date="20240102",
        end_date="20240102",
    )

    assert result["status"] == "skipped"
    assert result["rows_inserted"] == 0
    assert result["rows_updated_or_deleted"] == 0
    assert not _table_exists(conn, "daily_basic")
    logs = conn.execute(
        """
        SELECT table_name, status, rows_inserted, rows_updated_or_deleted
        FROM update_log
        """
    ).fetchall()
    assert logs == [("daily_basic", "skipped", 0, 0)]


def test_upsert_dataframe_replaces_existing_keys_without_duplicates(conn):
    first = pd.DataFrame(
        [{"ts_code": "000001.SZ", "trade_date": "20240102", "turnover_rate": 1.0}]
    )
    second = pd.DataFrame(
        [{"ts_code": "000001.SZ", "trade_date": "20240102", "turnover_rate": 2.5}]
    )

    first_result = upsert_dataframe(conn, "daily_basic", first, ["ts_code", "trade_date"])
    second_result = upsert_dataframe(conn, "daily_basic", second, ["ts_code", "trade_date"])

    rows = conn.execute(
        """
        SELECT ts_code, trade_date, turnover_rate
        FROM daily_basic
        """
    ).fetchall()
    assert first_result["rows_inserted"] == 1
    assert first_result["rows_updated_or_deleted"] == 0
    assert second_result["rows_inserted"] == 1
    assert second_result["rows_updated_or_deleted"] == 1
    assert rows == [("000001.SZ", "20240102", 2.5)]


def test_check_data_exists_requires_coverage_and_real_target_rows(conn):
    ensure_metadata_tables(conn)
    key_params = {
        "data_type": "market_daily",
        "scope_key": "trade_date:20240102",
        "target_filters": {"trade_date": "20240102"},
    }

    write_data_coverage(
        conn,
        table_name="daily_basic",
        data_type="market_daily",
        scope_key="trade_date:20240102",
        start_date="20240102",
        end_date="20240102",
        row_count=1,
        status="success",
        source="tushare",
    )

    assert check_data_exists(conn, "daily_basic", key_params) is False

    upsert_dataframe(
        conn,
        "daily_basic",
        pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "trade_date": "20240103",
                    "turnover_rate": 1.0,
                }
            ]
        ),
        ["ts_code", "trade_date"],
    )
    assert check_data_exists(conn, "daily_basic", key_params) is False

    upsert_dataframe(
        conn,
        "daily_basic",
        pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "trade_date": "20240102",
                    "turnover_rate": 1.0,
                }
            ]
        ),
        ["ts_code", "trade_date"],
    )
    assert check_data_exists(conn, "daily_basic", key_params) is True


def test_sync_daily_basic_trade_date_skips_second_run(conn):
    class FakePro:
        def __init__(self):
            self.calls = []

        def daily_basic(self, ts_code, trade_date):
            self.calls.append((ts_code, trade_date))
            return pd.DataFrame(
                [
                    {
                        "ts_code": "000001.SZ",
                        "trade_date": trade_date,
                        "turnover_rate": 1.0,
                    }
                ]
            )

    fake_pro = FakePro()

    first = sync_daily_basic_trade_date(conn, "20240102", pro=fake_pro)
    second = sync_daily_basic_trade_date(conn, "20240102", pro=fake_pro)

    assert first["status"] == "success"
    assert second["status"] == "skipped"
    assert fake_pro.calls == [("", "20240102")]
    assert conn.execute("SELECT COUNT(*) FROM daily_basic").fetchone()[0] == 1
    statuses = conn.execute(
        """
        SELECT status
        FROM update_log
        WHERE table_name = 'daily_basic'
        ORDER BY started_at
        """
    ).fetchall()
    assert statuses == [("success",), ("skipped",)]
    coverage = conn.execute(
        """
        SELECT scope_key, status, row_count
        FROM data_coverage
        WHERE table_name = 'daily_basic'
        """
    ).fetchall()
    assert coverage == [("trade_date:20240102", "success", 1)]


def test_tushare_client_retries_frequency_limit_and_logs(conn):
    class FakePro:
        def __init__(self):
            self.calls = 0

        def daily_basic(self, **kwargs):
            self.calls += 1
            raise RuntimeError("接口 daily_basic 频率超限 200次/分钟")

    sleeps = []
    client = TushareClient(
        FakePro(),
        conn=conn,
        max_calls_per_minute=120,
        sleep_func=sleeps.append,
        monotonic_func=lambda: 1.0,
    )

    with pytest.raises(RuntimeError):
        client.query("daily_basic", ts_code="", trade_date="20240102")

    assert sleeps == [60.0, 60.0, 60.0]
    logs = conn.execute(
        """
        SELECT table_name, status, error_message
        FROM update_log
        WHERE table_name = 'daily_basic'
        ORDER BY started_at
        """
    ).fetchall()
    assert [row[1] for row in logs] == ["retry", "retry", "retry", "failed"]
    assert "频率超限" in logs[-1][2]


def test_tushare_client_waits_before_exceeding_minute_limit():
    class FakePro:
        def __init__(self):
            self.calls = 0

        def daily(self, **kwargs):
            self.calls += 1
            return pd.DataFrame([{"trade_date": kwargs["trade_date"]}])

    current_time = [0.0, 0.0, 1.0, 60.0, 60.0]

    def monotonic():
        return current_time.pop(0) if current_time else 2.0

    sleeps = []
    client = TushareClient(
        FakePro(),
        max_calls_per_minute=1,
        sleep_func=sleeps.append,
        monotonic_func=monotonic,
    )

    client.query("daily", trade_date="20240102")
    client.query("daily", trade_date="20240103")

    assert sleeps == [59.0]


def _table_exists(conn, table_name: str) -> bool:
    return bool(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM information_schema.tables
            WHERE table_schema = 'main' AND table_name = ?
            """,
            [table_name],
        ).fetchone()[0]
    )
