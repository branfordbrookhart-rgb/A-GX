from __future__ import annotations

import pandas as pd
import pytest

from strategy_tool import tushare_client


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(tushare_client, "is_sync_paused", lambda: False)


def test_fetch_frame_with_retry_recovers_after_timeout(monkeypatch):
    monkeypatch.setattr(tushare_client, "sleep", lambda seconds: None)
    calls = {"count": 0}

    def fetcher():
        calls["count"] += 1
        if calls["count"] == 1:
            raise TimeoutError("Read timed out")
        return pd.DataFrame([{"value": 1}])

    df, error = tushare_client._fetch_frame_with_retry(
        fetcher, "daily", "000001.SZ", None, 0, 1, retries=2
    )

    assert error is None
    assert df.loc[0, "value"] == 1
    assert calls["count"] == 2


def test_fetch_frame_with_retry_returns_error_after_retries(monkeypatch):
    monkeypatch.setattr(tushare_client, "sleep", lambda seconds: None)
    calls = {"count": 0}

    def fetcher():
        calls["count"] += 1
        raise TimeoutError("Read timed out")

    df, error = tushare_client._fetch_frame_with_retry(
        fetcher, "daily", "000001.SZ", None, 0, 1, retries=2
    )

    assert df.empty
    assert error and "daily 000001.SZ" in error
    assert calls["count"] == 2


def test_fetch_stock_basic_upserts_listed_delisted_and_paused_with_delist_date(monkeypatch):
    calls = []
    stored = []

    class FakePro:
        def stock_basic(self, **kwargs):
            calls.append(kwargs)
            return pd.DataFrame(
                [{"ts_code": f"{kwargs['list_status']}001.SZ", "list_status": kwargs["list_status"], "delist_date": None}]
            )

    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: FakePro())
    monkeypatch.setattr(
        tushare_client,
        "upsert_table",
        lambda table, df, keys: stored.append((table, df.copy(), keys)) or len(df),
    )
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)

    count = tushare_client.fetch_stock_basic()

    assert count == 3
    assert [call["list_status"] for call in calls] == ["L", "D", "P"]
    assert all("delist_date" in call["fields"] for call in calls)
    assert pd.concat([item[1] for item in stored])["list_status"].tolist() == ["L", "D", "P"]


def test_fetch_stock_namechanges_upserts_complete_history_and_tracks_requested_range(monkeypatch):
    captured = []
    calls = []
    progress_events = []
    sync_rows = []

    class FakePro:
        def namechange(self, **kwargs):
            calls.append(kwargs)
            return pd.DataFrame(
                [{"ts_code": kwargs["ts_code"], "name": "*ST A", "start_date": "20240102", "end_date": "20240120"}]
            )

    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: FakePro())
    monkeypatch.setattr(tushare_client, "_stock_codes", lambda token=None: ["000001.SZ", "000002.SZ"])
    monkeypatch.setattr(tushare_client, "completed_sync_items", lambda *args: set())
    monkeypatch.setattr(
        tushare_client,
        "upsert_table",
        lambda table, df, keys: captured.append((table, keys)) or len(df),
    )
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(tushare_client, "record_sync_progress", lambda *args: sync_rows.append(args))

    count = tushare_client.fetch_stock_namechanges(
        "20240101", "20240131", progress=progress_events.append
    )

    assert count == 2
    assert calls == [{"ts_code": "000001.SZ"}, {"ts_code": "000002.SZ"}]
    assert captured == [
        ("namechange", ["ts_code", "start_date", "name"]),
        ("namechange", ["ts_code", "start_date", "name"]),
    ]
    assert [row[2:4] for row in sync_rows] == [
        ("20240101", "20240131"),
        ("20240101", "20240131"),
    ]
    assert progress_events[-1]["phase"] == "done"
    assert progress_events[-1]["completed"] == 2
    assert progress_events[-1]["total"] == 2


def test_fetch_daily_bundle_skips_completed_dates(monkeypatch):
    class FakePro:
        def __init__(self):
            self.daily_calls = []
            self.daily_basic_calls = []

        def trade_cal(self, **kwargs):
            return pd.DataFrame(
                [
                    {"cal_date": "20240102"},
                    {"cal_date": "20240103"},
                ]
            )

        def daily(self, trade_date):
            self.daily_calls.append(trade_date)
            return pd.DataFrame(
                [
                    {
                        "ts_code": "000002.SZ",
                        "trade_date": trade_date,
                        "close": 10.0,
                    }
                ]
            )

        def adj_factor(self, ts_code, trade_date):
            return pd.DataFrame(
                [
                    {
                        "ts_code": "000002.SZ",
                        "trade_date": trade_date,
                        "adj_factor": 1.0,
                    }
                ]
            )

        def stk_limit(self, trade_date):
            return pd.DataFrame(
                [
                    {
                        "ts_code": "000002.SZ",
                        "trade_date": trade_date,
                        "up_limit": 11.0,
                        "down_limit": 9.0,
                    }
                ]
            )

        def daily_basic(self, ts_code, trade_date):
            self.daily_basic_calls.append(trade_date)
            return pd.DataFrame(
                [
                    {
                        "ts_code": "000002.SZ",
                        "trade_date": trade_date,
                        "turnover_rate": 1.0,
                    }
                ]
            )

    fake_pro = FakePro()
    progress_events = []
    progress_rows = []

    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: fake_pro)
    monkeypatch.setattr(
        tushare_client,
        "completed_price_dates_from_existing_data",
        lambda *args, **kwargs: {"20240102"},
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_daily_basic_dates_from_existing_data",
        lambda *args, **kwargs: {"20240102"},
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_sync_items_with_rows",
        lambda *args, **kwargs: set(),
    )
    monkeypatch.setattr(tushare_client, "failed_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "incomplete_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "upsert_table", lambda table, df, keys: len(df))
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(tushare_client, "aggregate_weekly_monthly", lambda: None)
    monkeypatch.setattr(
        tushare_client,
        "record_sync_progress",
        lambda *args: progress_rows.append(args),
    )

    result = tushare_client.fetch_daily_bundle(
        "20240102", "20240103", progress=progress_events.append
    )

    assert fake_pro.daily_calls == ["20240103"]
    assert fake_pro.daily_basic_calls == ["20240103"]
    assert result["skipped_prices"] == 1
    assert result["skipped_daily_basic"] == 1
    assert result["skipped_total"] == 2
    assert result["active_total"] == 2
    assert result["active_completed"] == 2
    assert progress_rows[0][0:2] == ("prices", "20240103")
    assert progress_rows[1][0:2] == ("daily_basic", "20240103")
    assert progress_events[0]["active_total"] == 2
    assert progress_events[-1]["active_remaining"] == 0


def test_fetch_daily_bundle_does_not_skip_incomplete_existing_date(monkeypatch):
    class FakePro:
        def __init__(self):
            self.daily_calls = []
            self.daily_basic_calls = []

        def trade_cal(self, **kwargs):
            return pd.DataFrame(
                [
                    {"cal_date": "20240102"},
                    {"cal_date": "20240103"},
                ]
            )

        def daily(self, trade_date):
            self.daily_calls.append(trade_date)
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "close": 10.0}]
            )

        def adj_factor(self, ts_code, trade_date):
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "adj_factor": 1.0}]
            )

        def stk_limit(self, trade_date):
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "up_limit": 11.0, "down_limit": 9.0}]
            )

        def daily_basic(self, ts_code, trade_date):
            self.daily_basic_calls.append(trade_date)
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "turnover_rate": 1.0}]
            )

    fake_pro = FakePro()
    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: fake_pro)
    monkeypatch.setattr(
        tushare_client,
        "completed_price_dates_from_existing_data",
        lambda *args, **kwargs: set(),
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_daily_basic_dates_from_existing_data",
        lambda *args, **kwargs: set(),
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_sync_items_with_rows",
        lambda *args, **kwargs: set(),
    )
    monkeypatch.setattr(tushare_client, "failed_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "incomplete_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "upsert_table", lambda table, df, keys: len(df))
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(tushare_client, "aggregate_weekly_monthly", lambda: None)
    monkeypatch.setattr(tushare_client, "record_sync_progress", lambda *args: None)

    result = tushare_client.fetch_daily_bundle("20240102", "20240103")

    assert fake_pro.daily_calls == ["20240102", "20240103"]
    assert fake_pro.daily_basic_calls == ["20240102", "20240103"]
    assert result["skipped_total"] == 0


def test_fetch_daily_bundle_skips_when_existing_coverage_is_complete_without_sync_progress(
    monkeypatch,
):
    class FakePro:
        def __init__(self):
            self.daily_calls = []
            self.daily_basic_calls = []

        def trade_cal(self, **kwargs):
            return pd.DataFrame([{"cal_date": "20240102"}])

        def daily(self, trade_date):
            self.daily_calls.append(trade_date)
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "close": 10.0}]
            )

        def adj_factor(self, ts_code, trade_date):
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "adj_factor": 1.0}]
            )

        def stk_limit(self, trade_date):
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "up_limit": 11.0, "down_limit": 9.0}]
            )

        def daily_basic(self, ts_code, trade_date):
            self.daily_basic_calls.append(trade_date)
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "turnover_rate": 1.0}]
            )

    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: FakePro())
    monkeypatch.setattr(
        tushare_client,
        "completed_price_dates_from_existing_data",
        lambda *args, **kwargs: {"20240102"},
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_daily_basic_dates_from_existing_data",
        lambda *args, **kwargs: {"20240102"},
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_sync_items_with_rows",
        lambda *args, **kwargs: set(),
    )
    monkeypatch.setattr(tushare_client, "failed_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "incomplete_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "upsert_table", lambda table, df, keys: len(df))
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(tushare_client, "aggregate_weekly_monthly", lambda: None)
    monkeypatch.setattr(tushare_client, "record_sync_progress", lambda *args: None)

    result = tushare_client.fetch_daily_bundle("20240102", "20240102")

    assert result["skipped_prices"] == 1
    assert result["skipped_daily_basic"] == 1
    assert result["active_total"] == 0


def test_fetch_daily_bundle_resumes_from_successful_sync_progress_with_rows(monkeypatch):
    class FakePro:
        def __init__(self):
            self.daily_calls = []
            self.daily_basic_calls = []

        def trade_cal(self, **kwargs):
            return pd.DataFrame(
                [
                    {"cal_date": "20240102"},
                    {"cal_date": "20240103"},
                ]
            )

        def daily(self, trade_date):
            self.daily_calls.append(trade_date)
            return pd.DataFrame(
                [{"ts_code": "000003.SZ", "trade_date": trade_date, "close": 10.0}]
            )

        def adj_factor(self, ts_code, trade_date):
            return pd.DataFrame(
                [{"ts_code": "000003.SZ", "trade_date": trade_date, "adj_factor": 1.0}]
            )

        def stk_limit(self, trade_date):
            return pd.DataFrame(
                [{"ts_code": "000003.SZ", "trade_date": trade_date, "up_limit": 11.0, "down_limit": 9.0}]
            )

        def daily_basic(self, ts_code, trade_date):
            self.daily_basic_calls.append(trade_date)
            return pd.DataFrame(
                [{"ts_code": "000003.SZ", "trade_date": trade_date, "turnover_rate": 1.0}]
            )

    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: FakePro())
    monkeypatch.setattr(
        tushare_client,
        "completed_price_dates_from_existing_data",
        lambda *args, **kwargs: set(),
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_daily_basic_dates_from_existing_data",
        lambda *args, **kwargs: set(),
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_sync_items_with_rows",
        lambda module, *args: {"20240102"} if module == "prices" else {"20240102"},
    )
    monkeypatch.setattr(tushare_client, "failed_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "incomplete_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "upsert_table", lambda table, df, keys: len(df))
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(tushare_client, "aggregate_weekly_monthly", lambda: None)
    monkeypatch.setattr(tushare_client, "record_sync_progress", lambda *args: None)

    result = tushare_client.fetch_daily_bundle("20240102", "20240103")

    assert result["skipped_prices"] == 1
    assert result["skipped_daily_basic"] == 1
    assert result["active_total"] == 2


def test_fetch_index_prices_marks_zero_row_response_incomplete(monkeypatch):
    class FakePro:
        def trade_cal(self, **kwargs):
            return pd.DataFrame([{"cal_date": "20240102"}])

        def index_daily(self, ts_code, start_date, end_date):
            return pd.DataFrame()

    progress_rows = []
    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: FakePro())
    monkeypatch.setattr(tushare_client, "upsert_table", lambda table, df, keys: len(df))
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(
        tushare_client,
        "record_sync_progress",
        lambda *args: progress_rows.append(args),
    )
    monkeypatch.setattr(tushare_client, "failed_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "incomplete_sync_items", lambda *args: set())
    monkeypatch.setattr(
        tushare_client,
        "completed_index_codes_from_existing_data",
        lambda *args, **kwargs: set(),
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_sync_items_with_rows",
        lambda *args, **kwargs: set(),
    )

    result = tushare_client.fetch_index_prices("20240102", "20240102", codes=["000001.SH"])

    assert progress_rows[0][5] == "incomplete"
    assert result["remaining_total"] == 1


def test_fetch_daily_bundle_reports_remaining_gap_counts(monkeypatch):
    class FakePro:
        def trade_cal(self, **kwargs):
            return pd.DataFrame([{"cal_date": "20240102"}])

        def daily(self, trade_date):
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "close": 10.0}]
            )

        def adj_factor(self, ts_code, trade_date):
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "adj_factor": 1.0}]
            )

        def stk_limit(self, trade_date):
            return pd.DataFrame(
                [{"ts_code": "000001.SZ", "trade_date": trade_date, "up_limit": 11.0, "down_limit": 9.0}]
            )

        def daily_basic(self, ts_code, trade_date):
            return pd.DataFrame()

    sync_states = {}

    def fake_record_sync_progress(module, item_key, start_date, end_date, row_count, status="success", error=None):
        sync_states[(module, item_key)] = status

    def fake_completed_sync_items_with_rows(module, start_date, end_date, min_row_count=1):
        return {
            item
            for (mod, item), status in sync_states.items()
            if mod == module and status == "success"
        }

    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: FakePro())
    monkeypatch.setattr(
        tushare_client,
        "completed_price_dates_from_existing_data",
        lambda *args, **kwargs: {"20240102"},
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_daily_basic_dates_from_existing_data",
        lambda *args, **kwargs: set(),
    )
    monkeypatch.setattr(
        tushare_client,
        "completed_sync_items_with_rows",
        fake_completed_sync_items_with_rows,
    )
    monkeypatch.setattr(tushare_client, "failed_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "incomplete_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "upsert_table", lambda table, df, keys: len(df))
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(tushare_client, "aggregate_weekly_monthly", lambda: None)
    monkeypatch.setattr(tushare_client, "record_sync_progress", fake_record_sync_progress)

    result = tushare_client.fetch_daily_bundle("20240102", "20240102")

    assert result["remaining_prices"] == 0
    assert result["remaining_daily_basic"] == 1
    assert result["remaining_total"] == 1


def test_fetch_financials_passes_ts_code_to_each_api(monkeypatch):
    monkeypatch.setattr(tushare_client, "sleep", lambda seconds: None)

    class FakePro:
        def __init__(self):
            self.calls = {
                "fina_indicator": [],
                "income": [],
                "balancesheet": [],
                "cashflow": [],
            }

        def _financial_frame(self, table, **kwargs):
            self.calls[table].append(kwargs)
            return pd.DataFrame(
                [
                    {
                        "ts_code": kwargs["ts_code"],
                        "ann_date": "20240430",
                        "end_date": "20231231",
                        "f_ann_date": "20240430",
                        "value": 1.0,
                    }
                ]
            )

        def fina_indicator(self, **kwargs):
            return self._financial_frame("fina_indicator", **kwargs)

        def income(self, **kwargs):
            return self._financial_frame("income", **kwargs)

        def balancesheet(self, **kwargs):
            return self._financial_frame("balancesheet", **kwargs)

        def cashflow(self, **kwargs):
            return self._financial_frame("cashflow", **kwargs)

    fake_pro = FakePro()
    progress_rows = []
    sync_states = {}

    def fake_record_sync_progress(module, item_key, start_date, end_date, row_count, status="success", error=None):
        progress_rows.append((module, item_key, start_date, end_date, row_count, status, error))
        sync_states[(module, item_key)] = status

    def fake_completed_sync_items(module, start_date, end_date):
        return {
            item
            for (mod, item), status in sync_states.items()
            if mod == module and status == "success"
        }

    def fake_missing_sync_intervals(module, codes, start, end):
        return {
            code: [(start, end)]
            for code in codes
            if sync_states.get((module, code)) != "success"
        }

    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: fake_pro)
    monkeypatch.setattr(
        tushare_client, "_stock_codes", lambda token=None: ["000001.SZ", "000002.SZ"]
    )
    monkeypatch.setattr(tushare_client, "completed_sync_items", fake_completed_sync_items)
    monkeypatch.setattr(tushare_client, "failed_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "missing_sync_intervals", fake_missing_sync_intervals)
    monkeypatch.setattr(tushare_client, "upsert_table", lambda table, df, keys: len(df))
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(tushare_client, "record_sync_progress", fake_record_sync_progress)

    result = tushare_client.fetch_financials("20240101", "20241231")

    for table, calls in fake_pro.calls.items():
        assert [call["ts_code"] for call in calls] == ["000001.SZ", "000002.SZ"]
        assert all(call["start_date"] == "20240101" for call in calls)
        assert all(call["end_date"] == "20241231" for call in calls)
        assert result[table] == 2
    assert len(progress_rows) == 8
    assert result["active_total"] == 8
    assert result["active_completed"] == 8
    assert result["remaining_total"] == 0


def test_fetch_financials_only_fetches_missing_intervals(monkeypatch):
    monkeypatch.setattr(tushare_client, "sleep", lambda seconds: None)

    class FakePro:
        def __init__(self):
            self.calls = []

        def fina_indicator(self, **kwargs):
            self.calls.append(kwargs)
            return pd.DataFrame(
                [
                    {
                        "ts_code": kwargs["ts_code"],
                        "ann_date": kwargs["start_date"],
                        "end_date": "20231231",
                        "value": 1.0,
                    }
                ]
            )

        def income(self, **kwargs):
            raise AssertionError("income should not be fetched")

        def balancesheet(self, **kwargs):
            raise AssertionError("balancesheet should not be fetched")

        def cashflow(self, **kwargs):
            raise AssertionError("cashflow should not be fetched")

    fake_pro = FakePro()
    progress_rows = []
    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: fake_pro)
    monkeypatch.setattr(
        tushare_client, "_stock_codes", lambda token=None: ["000001.SZ", "000002.SZ"]
    )
    monkeypatch.setattr(
        tushare_client,
        "missing_sync_intervals",
        lambda table, codes, start, end: {"000001.SZ": [("20240229", "20240309")]},
    )
    monkeypatch.setattr(tushare_client, "upsert_table", lambda table, df, keys: len(df))
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(
        tushare_client,
        "record_sync_progress",
        lambda *args: progress_rows.append(args),
    )

    result = tushare_client.fetch_financials(
        "20240101",
        "20240331",
        tables=("fina_indicator",),
    )

    assert fake_pro.calls == [
        {
            "ts_code": "000001.SZ",
            "start_date": "20240229",
            "end_date": "20240309",
        }
    ]
    assert progress_rows[0][0:4] == (
        "fina_indicator",
        "000001.SZ",
        "20240229",
        "20240309",
    )
    assert result["skipped_items"] == 1
    assert result["active_total"] == 1
    assert result["active_completed"] == 1


def test_fetch_financials_marks_empty_response_success(monkeypatch):
    monkeypatch.setattr(tushare_client, "sleep", lambda seconds: None)

    class FakePro:
        def fina_indicator(self, **kwargs):
            return pd.DataFrame()

        def income(self, **kwargs):
            raise AssertionError("income should not be fetched")

        def balancesheet(self, **kwargs):
            raise AssertionError("balancesheet should not be fetched")

        def cashflow(self, **kwargs):
            raise AssertionError("cashflow should not be fetched")

    progress_rows = []
    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: FakePro())
    monkeypatch.setattr(tushare_client, "_stock_codes", lambda token=None: ["000001.SZ"])
    monkeypatch.setattr(
        tushare_client,
        "missing_sync_intervals",
        lambda table, codes, start, end: {"000001.SZ": [(start, end)]},
    )
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(
        tushare_client,
        "record_sync_progress",
        lambda *args: progress_rows.append(args),
    )

    tushare_client.fetch_financials(
        "20260515",
        "20260515",
        tables=("fina_indicator",),
    )

    assert progress_rows == [
        ("fina_indicator", "000001.SZ", "20260515", "20260515", 0, "success", "")
    ]


def test_fetch_financials_core_tables_skip_unused_apis(monkeypatch):
    monkeypatch.setattr(tushare_client, "sleep", lambda seconds: None)

    class FakePro:
        def __init__(self):
            self.calls = {
                "fina_indicator": [],
                "income": [],
                "balancesheet": [],
                "cashflow": [],
            }

        def _financial_frame(self, table, **kwargs):
            self.calls[table].append(kwargs)
            return pd.DataFrame(
                [
                    {
                        "ts_code": kwargs["ts_code"],
                        "ann_date": "20240430",
                        "end_date": "20231231",
                        "f_ann_date": "20240430",
                        "value": 1.0,
                    }
                ]
            )

        def fina_indicator(self, **kwargs):
            return self._financial_frame("fina_indicator", **kwargs)

        def income(self, **kwargs):
            return self._financial_frame("income", **kwargs)

        def balancesheet(self, **kwargs):
            return self._financial_frame("balancesheet", **kwargs)

        def cashflow(self, **kwargs):
            return self._financial_frame("cashflow", **kwargs)

    fake_pro = FakePro()
    monkeypatch.setattr(tushare_client, "_pro_api", lambda token=None: fake_pro)
    monkeypatch.setattr(
        tushare_client, "_stock_codes", lambda token=None: ["000001.SZ", "000002.SZ"]
    )
    monkeypatch.setattr(tushare_client, "completed_sync_items", lambda *args: set())
    monkeypatch.setattr(tushare_client, "failed_sync_items", lambda *args: set())
    monkeypatch.setattr(
        tushare_client,
        "missing_sync_intervals",
        lambda table, codes, start, end: {code: [(start, end)] for code in codes},
    )
    monkeypatch.setattr(tushare_client, "upsert_table", lambda table, df, keys: len(df))
    monkeypatch.setattr(tushare_client, "append_update_log", lambda *args: None)
    monkeypatch.setattr(tushare_client, "record_sync_progress", lambda *args: None)

    result = tushare_client.fetch_financials(
        "20240101",
        "20241231",
        tables=("fina_indicator", "income"),
    )

    assert [call["ts_code"] for call in fake_pro.calls["fina_indicator"]] == [
        "000001.SZ",
        "000002.SZ",
    ]
    assert [call["ts_code"] for call in fake_pro.calls["income"]] == [
        "000001.SZ",
        "000002.SZ",
    ]
    assert fake_pro.calls["balancesheet"] == []
    assert fake_pro.calls["cashflow"] == []
    assert result["active_total"] == 4
    assert result["fina_indicator"] == 2
    assert result["income"] == 2
    assert result["balancesheet"] == 0
    assert result["cashflow"] == 0


def test_fetch_frame_with_retry_waits_on_rate_limit(monkeypatch):
    delays = []
    calls = {"count": 0}

    def fake_sleep(seconds):
        delays.append(seconds)

    def fetcher():
        calls["count"] += 1
        if calls["count"] == 1:
            raise Exception("抱歉，您访问接口(fina_indicator)频率超限(200次/分钟)")
        return pd.DataFrame([{"value": 1}])

    monkeypatch.setattr(tushare_client, "sleep", fake_sleep)

    df, error = tushare_client._fetch_frame_with_retry(
        fetcher, "fina_indicator", "000001.SZ", None, 0, 1, retries=2
    )

    assert error is None
    assert df.loc[0, "value"] == 1
    assert delays == [tushare_client.TUSHARE_RATE_LIMIT_RETRY_DELAY_SECONDS]
