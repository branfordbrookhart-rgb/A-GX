from __future__ import annotations

import pandas as pd
import pytest

from data_sync.sync_market_daily import sync_market_daily
from data_sync.sync_metadata import write_data_coverage
from data_sync.upsert import upsert_dataframe


@pytest.fixture
def conn(tmp_path):
    import duckdb

    connection = duckdb.connect(str(tmp_path / "market_daily.duckdb"))
    try:
        yield connection
    finally:
        connection.close()


class FakeMarketPro:
    def __init__(self):
        self.calls: list[tuple[str, dict[str, str]]] = []

    def trade_cal(self, **kwargs):
        self.calls.append(("trade_cal", kwargs))
        return pd.DataFrame(
            [
                {
                    "exchange": kwargs.get("exchange", "SSE"),
                    "cal_date": "20240102",
                    "is_open": "1",
                    "pretrade_date": "20231229",
                }
            ]
        )

    def stock_basic(self, **kwargs):
        self.calls.append(("stock_basic", kwargs))
        return pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "symbol": "000001",
                    "name": "平安银行",
                    "area": "深圳",
                    "industry": "银行",
                    "market": "主板",
                    "list_date": "19910403",
                    "delist_date": None,
                    "list_status": kwargs.get("list_status", "L"),
                }
            ]
        )

    def daily(self, **kwargs):
        self.calls.append(("daily", kwargs))
        return pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "trade_date": kwargs["trade_date"],
                    "open": 10.0,
                    "high": 11.0,
                    "low": 9.5,
                    "close": 10.5,
                }
            ]
        )

    def adj_factor(self, **kwargs):
        self.calls.append(("adj_factor", kwargs))
        return pd.DataFrame(
            [{"ts_code": "000001.SZ", "trade_date": kwargs["trade_date"], "adj_factor": 1.2}]
        )

    def stk_limit(self, **kwargs):
        self.calls.append(("stk_limit", kwargs))
        return pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "trade_date": kwargs["trade_date"],
                    "up_limit": 11.55,
                    "down_limit": 9.45,
                }
            ]
        )

    def daily_basic(self, **kwargs):
        self.calls.append(("daily_basic", kwargs))
        return pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "trade_date": kwargs["trade_date"],
                    "turnover_rate": 1.1,
                }
            ]
        )

    def index_daily(self, **kwargs):
        self.calls.append(("index_daily", kwargs))
        return pd.DataFrame(
            [
                {
                    "ts_code": kwargs["ts_code"],
                    "trade_date": kwargs["start_date"],
                    "close": 3000.0,
                }
            ]
        )

    def namechange(self, **kwargs):
        self.calls.append(("namechange", kwargs))
        return pd.DataFrame(
            [
                {
                    "ts_code": kwargs["ts_code"],
                    "name": "平安银行",
                    "start_date": "19910403",
                    "end_date": None,
                    "ann_date": "19910403",
                    "change_reason": "上市",
                }
            ]
        )


def test_sync_market_daily_skips_prices_when_coverage_and_rows_exist(conn):
    upsert_dataframe(
        conn,
        "prices",
        pd.DataFrame([{"ts_code": "000001.SZ", "trade_date": "20240102", "close": 10.0}]),
        ["ts_code", "trade_date"],
    )
    write_data_coverage(
        conn,
        table_name="prices",
        data_type="market_daily",
        scope_key="trade_date:20240102",
        start_date="20240102",
        end_date="20240102",
        row_count=1,
        status="success",
        source="tushare",
    )
    pro = FakeMarketPro()

    result = sync_market_daily(conn, trade_date="20240102", pro=pro)

    assert result["items"]["prices"]["status"] == "skipped"
    assert "daily" not in [name for name, _ in pro.calls]
    progress = conn.execute(
        """
        SELECT status
        FROM sync_progress
        WHERE module = 'prices' AND item_key = '20240102'
        """
    ).fetchall()
    assert progress == [("skipped",)]


def test_sync_market_daily_downloads_missing_trade_date_and_records_metadata(conn):
    pro = FakeMarketPro()

    result = sync_market_daily(conn, trade_date="20240102", pro=pro)

    assert result["trade_date"] == "20240102"
    assert result["items"]["prices"]["status"] == "success"
    assert result["items"]["daily_basic"]["status"] == "success"
    assert conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM daily_basic").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM index_prices").fetchone()[0] == 4
    coverage = conn.execute(
        """
        SELECT table_name, scope_key, status
        FROM data_coverage
        WHERE table_name IN ('prices', 'daily_basic')
        ORDER BY table_name
        """
    ).fetchall()
    assert coverage == [
        ("daily_basic", "trade_date:20240102", "success"),
        ("prices", "trade_date:20240102", "success"),
    ]
