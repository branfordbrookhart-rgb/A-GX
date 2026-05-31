from __future__ import annotations

import pandas as pd
import pytest

from data_sync.sync_financial_incremental import sync_financial_incremental
from data_sync.sync_metadata import write_data_coverage
from data_sync.upsert import upsert_dataframe


@pytest.fixture
def conn(tmp_path):
    import duckdb

    connection = duckdb.connect(str(tmp_path / "financial_incremental.duckdb"))
    try:
        yield connection
    finally:
        connection.close()


class FakeFinancialPro:
    def __init__(self):
        self.calls: dict[str, list[dict[str, str]]] = {
            "disclosure_date": [],
            "fina_indicator": [],
            "income": [],
            "cashflow": [],
            "balancesheet": [],
        }

    def disclosure_date(self, **kwargs):
        self.calls["disclosure_date"].append(kwargs)
        return pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "end_date": "20240331",
                    "ann_date": "20240529",
                    "actual_date": "20240529",
                },
                {
                    "ts_code": "000002.SZ",
                    "end_date": "20240331",
                    "ann_date": "20240530",
                    "actual_date": "20240530",
                },
            ]
        )

    def fina_indicator(self, **kwargs):
        self.calls["fina_indicator"].append(kwargs)
        return self._frame("fina_indicator", kwargs)

    def income(self, **kwargs):
        self.calls["income"].append(kwargs)
        return self._frame("income", kwargs)

    def cashflow(self, **kwargs):
        self.calls["cashflow"].append(kwargs)
        return self._frame("cashflow", kwargs)

    def balancesheet(self, **kwargs):
        self.calls["balancesheet"].append(kwargs)
        return self._frame("balancesheet", kwargs)

    def _frame(self, table_name: str, kwargs: dict[str, str]):
        return pd.DataFrame(
            [
                {
                    "ts_code": kwargs["ts_code"],
                    "end_date": kwargs.get("end_date") or kwargs["period"],
                    "ann_date": kwargs["ann_date"],
                    "table_name": table_name,
                }
            ]
        )


def test_sync_financial_incremental_only_processes_recent_disclosures(conn):
    pro = FakeFinancialPro()

    result = sync_financial_incremental(conn, days=7, pro=pro, today="20240531")

    assert result["disclosures"] == 2
    assert result["tables"]["fina_indicator"]["success"] == 2
    assert [call["ts_code"] for call in pro.calls["fina_indicator"]] == [
        "000001.SZ",
        "000002.SZ",
    ]
    assert [call["ts_code"] for call in pro.calls["income"]] == ["000001.SZ", "000002.SZ"]
    assert [call["ts_code"] for call in pro.calls["cashflow"]] == ["000001.SZ", "000002.SZ"]
    assert pro.calls["balancesheet"] == []
    assert conn.execute("SELECT COUNT(*) FROM fina_indicator").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM financial_update_log").fetchone()[0] == 6


def test_sync_financial_incremental_can_include_balancesheet_explicitly(conn):
    pro = FakeFinancialPro()

    result = sync_financial_incremental(
        conn,
        days=7,
        pro=pro,
        today="20240531",
        include_balancesheet=True,
    )

    assert result["tables"]["balancesheet"]["success"] == 2
    assert [call["ts_code"] for call in pro.calls["balancesheet"]] == [
        "000001.SZ",
        "000002.SZ",
    ]
    assert conn.execute("SELECT COUNT(*) FROM balancesheet").fetchone()[0] == 2


def test_sync_financial_incremental_skips_only_when_coverage_and_target_rows_exist(conn):
    pro = FakeFinancialPro()
    write_data_coverage(
        conn,
        table_name="fina_indicator",
        data_type="financial_incremental",
        scope_key="000001.SZ:20240331:20240529",
        start_date="20240529",
        end_date="20240529",
        ts_code="000001.SZ",
        report_period="20240331",
        ann_date="20240529",
        row_count=1,
        status="success",
        source="tushare",
    )

    result = sync_financial_incremental(conn, days=7, pro=pro, today="20240531")

    assert result["tables"]["fina_indicator"]["success"] == 2
    assert [call["ts_code"] for call in pro.calls["fina_indicator"]] == [
        "000001.SZ",
        "000002.SZ",
    ]

    upsert_dataframe(
        conn,
        "fina_indicator",
        pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "end_date": "20240331",
                    "ann_date": "20240529",
                    "roe": 1.0,
                }
            ]
        ),
        ["ts_code", "end_date", "ann_date"],
    )
    conn.execute("DELETE FROM data_coverage WHERE table_name = 'fina_indicator' AND ts_code = '000002.SZ'")
    conn.execute("DELETE FROM fina_indicator WHERE ts_code = '000002.SZ'")
    pro = FakeFinancialPro()

    result = sync_financial_incremental(conn, days=7, pro=pro, today="20240531")

    assert result["tables"]["fina_indicator"]["skipped"] == 1
    assert [call["ts_code"] for call in pro.calls["fina_indicator"]] == ["000002.SZ"]


def test_sync_financial_incremental_keeps_new_ann_date_versions(conn):
    upsert_dataframe(
        conn,
        "income",
        pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "end_date": "20240331",
                    "ann_date": "20240501",
                    "n_income_attr_p": 10.0,
                }
            ]
        ),
        ["ts_code", "end_date", "ann_date"],
    )
    pro = FakeFinancialPro()

    sync_financial_incremental(conn, days=7, pro=pro, today="20240531")

    rows = conn.execute(
        """
        SELECT ts_code, end_date, ann_date
        FROM income
        WHERE ts_code = '000001.SZ'
        ORDER BY ann_date
        """
    ).fetchall()
    assert rows == [
        ("000001.SZ", "20240331", "20240501"),
        ("000001.SZ", "20240331", "20240529"),
    ]
