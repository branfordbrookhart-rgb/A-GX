from __future__ import annotations

import pandas as pd
import pytest

from data_sync.sync_financial_incremental import (
    fetch_disclosure_records_by_date_range,
    sync_financial_incremental,
)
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


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    import data_sync.sync_financial_incremental as module

    monkeypatch.setattr(module, "is_sync_paused", lambda: False)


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


class EmptyDisclosurePro(FakeFinancialPro):
    def disclosure_date(self, **kwargs):
        self.calls["disclosure_date"].append(kwargs)
        return pd.DataFrame(columns=["ts_code", "end_date", "ann_date", "actual_date"])


class PausingDisclosurePro(FakeFinancialPro):
    def __init__(self, pause_after_first_request):
        super().__init__()
        self.pause_after_first_request = pause_after_first_request
        self._financial_requests = 0

    def _frame(self, table_name: str, kwargs: dict[str, str]):
        self._financial_requests += 1
        if self._financial_requests == 1:
            self.pause_after_first_request()
        return super()._frame(table_name, kwargs)


class ManyDisclosurePro(FakeFinancialPro):
    def disclosure_date(self, **kwargs):
        self.calls["disclosure_date"].append(kwargs)
        return pd.DataFrame(
            [
                {
                    "ts_code": f"{index:06d}.SZ",
                    "end_date": "20240331",
                    "ann_date": "20240529",
                    "actual_date": "20240529",
                }
                for index in range(1, 335)
            ]
        )


class DateRangeDisclosurePro(FakeFinancialPro):
    def disclosure_date(self, **kwargs):
        self.calls["disclosure_date"].append(kwargs)
        if kwargs == {"actual_date": "20240529"}:
            return pd.DataFrame(
                [
                    {
                        "ts_code": "000001.SZ",
                        "end_date": "20240331",
                        "ann_date": "20240529",
                        "actual_date": "20240529",
                    }
                ]
            )
        if kwargs == {"ann_date": "20240529"}:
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
                        "ann_date": "20240529",
                        "actual_date": "20240530",
                    },
                ]
            )
        return pd.DataFrame(columns=["ts_code", "end_date", "ann_date", "actual_date"])


class FallbackDisclosurePro(FakeFinancialPro):
    def disclosure_date(self, **kwargs):
        self.calls["disclosure_date"].append(kwargs)
        if "actual_date" in kwargs or "ann_date" in kwargs:
            return pd.DataFrame(columns=["ts_code", "end_date", "ann_date", "actual_date"])
        if kwargs == {"end_date": "20240331"}:
            return pd.DataFrame(
                [
                    {
                        "ts_code": "000003.SZ",
                        "end_date": "20240331",
                        "ann_date": "20240530",
                        "actual_date": "20240530",
                    },
                    {
                        "ts_code": "000004.SZ",
                        "end_date": "20240331",
                        "ann_date": "20240601",
                        "actual_date": "20240601",
                    },
                ]
            )
        return pd.DataFrame(columns=["ts_code", "end_date", "ann_date", "actual_date"])


def test_fetch_disclosure_records_by_date_range_queries_each_day_actual_and_ann_date():
    pro = DateRangeDisclosurePro()

    records, debug = fetch_disclosure_records_by_date_range(
        "20240529",
        "20240530",
        pro=pro,
        return_debug=True,
    )

    assert pro.calls["disclosure_date"] == [
        {"actual_date": "20240529"},
        {"ann_date": "20240529"},
        {"actual_date": "20240530"},
        {"ann_date": "20240530"},
    ]
    assert records == [
        {
            "ts_code": "000001.SZ",
            "end_date": "20240331",
            "ann_date": "20240529",
            "actual_date": "20240529",
            "disclosure_date": "20240529",
        },
        {
            "ts_code": "000002.SZ",
            "end_date": "20240331",
            "ann_date": "20240529",
            "actual_date": "20240530",
            "disclosure_date": "20240530",
        },
    ]
    assert debug["query_start_date"] == "20240529"
    assert debug["query_end_date"] == "20240530"
    assert debug["query_days"] == 2
    assert debug["actual_date_requests"] == 2
    assert debug["ann_date_requests"] == 2
    assert debug["total_requests"] == 4
    assert debug["raw_hit_records"] == 3
    assert debug["actual_date_hits"] == 1
    assert debug["ann_date_hits"] == 2
    assert debug["unique_disclosures"] == 2
    assert debug["sample_records"] == [
        {
            "ts_code": "000001.SZ",
            "end_date": "20240331",
            "ann_date": "20240529",
            "actual_date": "20240529",
        },
        {
            "ts_code": "000002.SZ",
            "end_date": "20240331",
            "ann_date": "20240529",
            "actual_date": "20240530",
        },
    ]


def test_fetch_disclosure_records_by_date_range_does_not_fall_back_when_empty():
    pro = FallbackDisclosurePro()

    records, debug = fetch_disclosure_records_by_date_range(
        "20240529",
        "20240531",
        pro=pro,
        return_debug=True,
    )

    assert pro.calls["disclosure_date"] == [
        {"actual_date": "20240529"},
        {"ann_date": "20240529"},
        {"actual_date": "20240530"},
        {"ann_date": "20240530"},
        {"actual_date": "20240531"},
        {"ann_date": "20240531"},
    ]
    assert records == []
    assert debug["fallback_report_periods"] == []
    assert debug["fallback_hits"] == 0
    assert debug["unique_disclosures"] == 0


def test_fetch_disclosure_records_by_date_range_ten_days_makes_twenty_requests():
    pro = EmptyDisclosurePro()

    records, debug = fetch_disclosure_records_by_date_range(
        "20240501",
        "20240510",
        pro=pro,
        return_debug=True,
    )

    assert records == []
    assert len(pro.calls["disclosure_date"]) == 20
    assert debug["query_days"] == 10
    assert debug["actual_date_requests"] == 10
    assert debug["ann_date_requests"] == 10
    assert debug["total_requests"] == 20


def test_fetch_disclosure_records_by_date_range_uses_limiter_query():
    class QueryOnlyClient:
        def __init__(self):
            self.calls = []

        def query(self, api_name, **kwargs):
            self.calls.append((api_name, kwargs))
            return pd.DataFrame(columns=["ts_code", "end_date", "ann_date", "actual_date"])

    client = QueryOnlyClient()

    fetch_disclosure_records_by_date_range("20240501", "20240501", pro=client)

    assert client.calls == [
        ("disclosure_date", {"actual_date": "20240501"}),
        ("disclosure_date", {"ann_date": "20240501"}),
    ]


def test_fetch_disclosure_records_by_date_range_uses_cache_on_second_query(conn):
    pro = DateRangeDisclosurePro()

    first_records, first_debug = fetch_disclosure_records_by_date_range(
        "20240529",
        "20240529",
        pro=pro,
        conn=conn,
        return_debug=True,
    )
    second_records, second_debug = fetch_disclosure_records_by_date_range(
        "20240529",
        "20240529",
        pro=pro,
        conn=conn,
        return_debug=True,
    )

    assert first_records == second_records
    assert len(pro.calls["disclosure_date"]) == 2
    assert first_debug["total_requests"] == 2
    assert second_debug["total_requests"] == 0
    assert second_debug["cache_hits"] == 2


def test_fetch_disclosure_records_by_date_range_caches_empty_results(conn):
    pro = EmptyDisclosurePro()

    first_records, first_debug = fetch_disclosure_records_by_date_range(
        "20240529",
        "20240529",
        pro=pro,
        conn=conn,
        return_debug=True,
    )
    second_records, second_debug = fetch_disclosure_records_by_date_range(
        "20240529",
        "20240529",
        pro=pro,
        conn=conn,
        return_debug=True,
    )

    assert first_records == []
    assert second_records == []
    assert len(pro.calls["disclosure_date"]) == 2
    assert first_debug["total_requests"] == 2
    assert second_debug["total_requests"] == 0
    assert second_debug["cache_hits"] == 2
    coverage = conn.execute(
        """
        SELECT scope_key, row_count, status
        FROM data_coverage
        WHERE table_name = 'disclosure_date'
        ORDER BY scope_key
        """
    ).fetchall()
    assert coverage == [
        ("actual_date:20240529", 0, "success"),
        ("ann_date:20240529", 0, "success"),
    ]


def test_sync_financial_incremental_empty_disclosures_does_not_call_financial_tables(conn):
    pro = EmptyDisclosurePro()
    events = []

    result = sync_financial_incremental(
        conn,
        start_date="20260530",
        end_date="20260531",
        pro=pro,
        progress=events.append,
    )

    assert result["disclosures"] == 0
    assert result["unique_stocks"] == 0
    assert result["tasks_total"] == 0
    assert result["message"] == "该区间未查询到披露记录，请检查 disclosure_date 查询参数。"
    assert pro.calls["disclosure_date"] == [
        {"actual_date": "20260530"},
        {"ann_date": "20260530"},
        {"actual_date": "20260531"},
        {"ann_date": "20260531"},
    ]
    assert pro.calls["fina_indicator"] == []
    assert pro.calls["income"] == []
    assert pro.calls["cashflow"] == []
    assert pro.calls["balancesheet"] == []
    assert events[-1]["tasks_total"] == 0
    assert events[-1]["message"] == "该区间未查询到披露记录，请检查 disclosure_date 查询参数。"
    assert events[-1]["disclosure_debug"]["final_tasks_total"] == 0


def test_sync_financial_incremental_blocks_large_task_count_without_confirmation(conn):
    pro = ManyDisclosurePro()
    events = []

    result = sync_financial_incremental(
        conn,
        start_date="20240501",
        end_date="20240531",
        pro=pro,
        progress=events.append,
    )

    assert result["status"] == "blocked_large_task"
    assert result["tasks_total"] == 1002
    assert result["message"] == "当前任务数量过大，可能错误进入全市场补全路径，请确认是否继续。"
    assert pro.calls["fina_indicator"] == []
    assert pro.calls["income"] == []
    assert pro.calls["cashflow"] == []
    assert events[-1]["message"] == result["message"]


def test_sync_financial_incremental_date_range_uses_disclosures_not_full_market(conn):
    pro = FakeFinancialPro()
    events = []

    result = sync_financial_incremental(
        conn,
        start_date="20240529",
        end_date="20240531",
        pro=pro,
        progress=events.append,
    )

    assert result["disclosures"] == 2
    assert result["unique_stocks"] == 2
    assert result["unique_disclosures"] == 2
    assert result["core_tables"] == ["fina_indicator", "income", "cashflow"]
    assert result["tasks_total"] == 6
    assert result["tasks_completed"] == 6
    assert [call["ts_code"] for call in pro.calls["fina_indicator"]] == ["000001.SZ", "000002.SZ"]
    assert [call["ts_code"] for call in pro.calls["income"]] == ["000001.SZ", "000002.SZ"]
    assert [call["ts_code"] for call in pro.calls["cashflow"]] == ["000001.SZ", "000002.SZ"]
    assert pro.calls["balancesheet"] == []
    assert events[0]["phase"] == "discovery"
    assert events[0]["tasks_total"] == 6
    assert events[-1]["phase"] == "done"


def test_sync_financial_incremental_stops_before_next_request_when_paused(conn, tmp_path, monkeypatch):
    pause_path = tmp_path / "sync_pause.flag"

    import data_sync.sync_financial_incremental as module

    monkeypatch.setattr(module, "is_sync_paused", lambda: pause_path.exists())

    def pause_after_first_request():
        pause_path.write_text("pause", encoding="utf-8")

    pro = PausingDisclosurePro(pause_after_first_request)
    events = []

    result = sync_financial_incremental(
        conn,
        start_date="20240529",
        end_date="20240531",
        pro=pro,
        progress=events.append,
    )

    assert result["status"] == "paused"
    assert result["tasks_completed"] == 1
    assert len(pro.calls["fina_indicator"]) == 1
    assert pro.calls["income"] == []
    assert events[-1]["action"] == "paused"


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
