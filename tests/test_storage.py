from __future__ import annotations

import pandas as pd

from strategy_tool import storage


def test_upsert_aligns_missing_columns_to_existing_table(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    full_prices = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": "20240102",
                "open": 10.0,
                "high": 11.0,
                "low": 9.5,
                "close": 10.5,
                "pre_close": 10.0,
                "change": 0.5,
                "pct_chg": 5.0,
                "vol": 1000.0,
                "amount": 10000.0,
                "adj_factor": 1.1,
                "up_limit": 11.0,
                "down_limit": 9.0,
            }
        ]
    )
    prices_without_limits = full_prices.drop(columns=["up_limit", "down_limit"]).assign(
        close=10.8
    )

    storage.upsert_table("prices", full_prices, ["ts_code", "trade_date"])
    storage.upsert_table("prices", prices_without_limits, ["ts_code", "trade_date"])

    result = storage.read_table("prices")

    assert list(result.columns) == list(full_prices.columns)
    assert len(result) == 1
    assert result.loc[0, "close"] == 10.8
    assert pd.isna(result.loc[0, "up_limit"])
    assert pd.isna(result.loc[0, "down_limit"])


def test_upsert_adds_new_columns_to_existing_table(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    base_prices = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": "20240102",
                "open": 10.0,
                "high": 11.0,
                "low": 9.5,
                "close": 10.5,
                "pre_close": 10.0,
                "change": 0.5,
                "pct_chg": 5.0,
                "vol": 1000.0,
                "amount": 10000.0,
                "adj_factor": 1.1,
            }
        ]
    )
    prices_with_limits = base_prices.assign(up_limit=11.0, down_limit=9.0)

    storage.upsert_table("prices", base_prices, ["ts_code", "trade_date"])
    storage.upsert_table("prices", prices_with_limits, ["ts_code", "trade_date"])

    result = storage.read_table("prices")

    assert list(result.columns) == list(prices_with_limits.columns)
    assert len(result) == 1
    assert result.loc[0, "up_limit"] == 11.0
    assert result.loc[0, "down_limit"] == 9.0


def test_read_table_can_select_existing_columns(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    prices = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": "20240102",
                "open": 10.0,
                "close": 10.5,
            }
        ]
    )
    storage.upsert_table("prices", prices, ["ts_code", "trade_date"])

    result = storage.read_table("prices", columns=("ts_code", "close", "missing_col"))

    assert result.to_dict("records") == [{"ts_code": "000001.SZ", "close": 10.5}]


def test_load_bundle_skips_unused_financial_tables_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    prices = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": "20240102",
                "open": 10.0,
                "high": 11.0,
                "low": 9.5,
                "close": 10.5,
                "pre_close": 10.0,
                "amount": 10000.0,
                "adj_factor": 1.0,
                "up_limit": 11.5,
                "down_limit": 9.5,
                "unused_price_col": "drop me",
            }
        ]
    )
    daily_basic = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": "20240102",
                "pe_ttm": 12.0,
                "pb": 1.2,
                "extra": "drop me",
            }
        ]
    )
    balancesheet = pd.DataFrame([{"ts_code": "000001.SZ", "ann_date": "20240101"}])
    cashflow = pd.DataFrame([{"ts_code": "000001.SZ", "ann_date": "20240101"}])
    storage.upsert_table("prices", prices, ["ts_code", "trade_date"])
    storage.upsert_table("daily_basic", daily_basic, ["ts_code", "trade_date"])
    storage.upsert_table("balancesheet", balancesheet, ["ts_code", "ann_date"])
    storage.upsert_table("cashflow", cashflow, ["ts_code", "ann_date"])

    bundle = storage.load_bundle("20240101", "20240131")

    assert "unused_price_col" not in bundle.prices.columns
    assert "extra" not in bundle.daily_basic.columns
    assert bundle.balancesheet.empty
    assert bundle.cashflow.empty


def test_load_bundle_does_not_attach_global_latest_adj_factor(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    prices = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": "20240102",
                "close": 10.0,
                "adj_factor": 2.0,
            },
            {
                "ts_code": "000001.SZ",
                "trade_date": "20240131",
                "close": 9.0,
                "adj_factor": 2.0,
            },
            {
                "ts_code": "000001.SZ",
                "trade_date": "20240229",
                "close": 8.0,
                "adj_factor": 4.0,
            },
        ]
    )
    storage.upsert_table("prices", prices, ["ts_code", "trade_date"])

    bundle = storage.load_bundle("20240101", "20240131")

    assert bundle.prices["trade_date"].tolist() == ["20240102", "20240131"]
    assert "latest_adj_factor" not in bundle.prices.columns


def test_load_bundle_includes_delist_date_and_historical_names(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    storage.upsert_table(
        "stock_basic",
        pd.DataFrame(
            [{"ts_code": "000001.SZ", "name": "A", "list_date": "20200101", "delist_date": "20240103"}]
        ),
        ["ts_code"],
    )
    storage.upsert_table(
        "namechange",
        pd.DataFrame(
            [{"ts_code": "000001.SZ", "name": "*ST A", "start_date": "20240101", "end_date": "20240103"}]
        ),
        ["ts_code", "start_date", "name"],
    )
    storage.record_sync_progress("namechange", "000001.SZ", "20240101", "20240131", 1)

    bundle = storage.load_bundle("20240101", "20240131")

    assert bundle.stock_basic.loc[0, "delist_date"] == "20240103"
    assert bundle.namechange.loc[0, "name"] == "*ST A"
    assert bundle.historical_name_complete


def test_load_bundle_marks_completed_empty_namechange_sync_as_covered(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    storage.upsert_table(
        "stock_basic",
        pd.DataFrame([{"ts_code": "000001.SZ", "list_date": "20200101"}]),
        ["ts_code"],
    )
    storage.record_sync_progress("namechange", "000001.SZ", "20240101", "20240131", 0)

    bundle = storage.load_bundle("20240101", "20240131")

    assert bundle.namechange.empty
    assert bundle.historical_name_complete


def test_load_bundle_marks_partial_namechange_sync_as_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    storage.upsert_table(
        "stock_basic",
        pd.DataFrame(
            [
                {"ts_code": "000001.SZ", "list_date": "20200101"},
                {"ts_code": "000002.SZ", "list_date": "20200101"},
            ]
        ),
        ["ts_code"],
    )
    storage.record_sync_progress("namechange", "000001.SZ", "20240101", "20240131", 1)

    bundle = storage.load_bundle("20240101", "20240131")

    assert not bundle.historical_name_complete


def test_annual_status_reports_historical_name_sync_state(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    storage.upsert_table(
        "namechange",
        pd.DataFrame([{"ts_code": "000001.SZ", "name": "A", "start_date": "20240101"}]),
        ["ts_code", "start_date", "name"],
    )
    storage.append_update_log("namechange", "20240101", "20240131", 1)

    report = storage.annual_data_status_report()

    assert report["namechange"]["status"] == "完成"
    assert report["namechange"]["row_count"] == 1


def test_coverage_does_not_expect_rows_after_stock_delists(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    storage.upsert_table(
        "trade_cal",
        pd.DataFrame(
            [
                {"exchange": "SSE", "cal_date": "20240102", "is_open": "1"},
                {"exchange": "SSE", "cal_date": "20240103", "is_open": "1"},
            ]
        ),
        ["exchange", "cal_date"],
    )
    storage.upsert_table(
        "stock_basic",
        pd.DataFrame(
            [
                {"ts_code": "000001.SZ", "list_date": "20200101"},
                {"ts_code": "000002.SZ", "list_date": "20200101", "delist_date": "20240102"},
            ]
        ),
        ["ts_code"],
    )
    daily_rows = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20240102", "close": 10.0},
            {"ts_code": "000002.SZ", "trade_date": "20240102", "close": 9.0},
            {"ts_code": "000001.SZ", "trade_date": "20240103", "close": 10.1},
        ]
    )
    storage.upsert_table("prices", daily_rows, ["ts_code", "trade_date"])
    storage.upsert_table("daily_basic", daily_rows, ["ts_code", "trade_date"])

    report = storage.data_coverage_report("20240102", "20240103")

    assert report["summary"]["完整度估算"].tolist() == ["100.0%", "100.0%"]
    assert report["incomplete_dates"].empty


def test_missing_sync_intervals_merges_successful_ranges(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    storage.record_sync_progress("income", "000001.SZ", "20240101", "20240131", 2)
    storage.record_sync_progress("income", "000001.SZ", "20240201", "20240228", 2)
    storage.record_sync_progress("income", "000001.SZ", "20240310", "20240331", 2)
    storage.record_sync_progress("income", "000002.SZ", "20240101", "20240331", 2)

    result = storage.missing_sync_intervals(
        "income",
        ["000001.SZ", "000002.SZ", "000003.SZ"],
        "20240101",
        "20240331",
    )

    assert result["000001.SZ"] == [("20240229", "20240309")]
    assert "000002.SZ" not in result
    assert result["000003.SZ"] == [("20240101", "20240331")]


def test_missing_sync_intervals_treats_financial_zero_row_incomplete_as_covered(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    storage.record_sync_progress(
        "income",
        "000001.SZ",
        "20240501",
        "20240501",
        0,
        status="incomplete",
        error="接口返回 0 行，未视为完成",
    )

    result = storage.missing_sync_intervals(
        "income",
        ["000001.SZ"],
        "20240501",
        "20240501",
    )

    assert result == {}


def test_data_coverage_report_flags_incomplete_dates(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    trade_cal = pd.DataFrame(
        [
            {"exchange": "SSE", "cal_date": "20240102", "is_open": "1"},
            {"exchange": "SSE", "cal_date": "20240103", "is_open": "1"},
            {"exchange": "SSE", "cal_date": "20240104", "is_open": "1"},
        ]
    )
    stock_basic = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "name": "A", "list_date": "20200101"},
            {"ts_code": "000002.SZ", "name": "B", "list_date": "20200101"},
        ]
    )
    prices = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20240102", "close": 10.0},
            {"ts_code": "000001.SZ", "trade_date": "20240103", "close": 10.1},
            {"ts_code": "000001.SZ", "trade_date": "20240104", "close": 10.2},
        ]
    )
    daily_basic = prices[prices["trade_date"] != "20240104"].copy()

    storage.upsert_table("trade_cal", trade_cal, ["exchange", "cal_date"])
    storage.upsert_table("stock_basic", stock_basic, ["ts_code"])
    storage.upsert_table("prices", prices, ["ts_code", "trade_date"])
    storage.upsert_table("daily_basic", daily_basic, ["ts_code", "trade_date"])

    report = storage.data_coverage_report("20240102", "20240104")

    assert report["summary"].loc[0, "完整度估算"] == "50.0%"
    assert report["missing_dates"]["缺失日期"].tolist() == ["20240104"]
    assert report["incomplete_dates"]["日期"].tolist() == [
        "20240102",
        "20240103",
        "20240104",
        "20240102",
        "20240103",
    ]


def test_upsert_widens_integer_column_for_float_financial_values(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    storage.init_db()
    with storage._duckdb() as con:
        con.execute(
            """
            CREATE TABLE fina_indicator (
                ts_code VARCHAR,
                ann_date VARCHAR,
                end_date VARCHAR,
                gross_margin INTEGER
            )
            """
        )
    incoming = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "ann_date": "20240430",
                "end_date": "20231231",
                "gross_margin": 2645566305.17,
            }
        ]
    )

    storage.upsert_table(
        "fina_indicator", incoming, ["ts_code", "ann_date", "end_date"]
    )
    result = storage.read_table("fina_indicator")

    assert result.loc[0, "gross_margin"] == 2645566305.17


def test_annual_data_status_report_builds_sorted_year_ratios(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    trade_cal = _trade_cal_rows("20230101", "20231231", ["20230103", "20231229"])
    trade_cal = pd.concat(
        [
            trade_cal,
            _trade_cal_rows("20240101", "20240630", ["20240603", "20240604"]),
        ],
        ignore_index=True,
    )
    stock_basic = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "name": "A", "list_date": "20200101"},
            {"ts_code": "000002.SZ", "name": "B", "list_date": "20240601"},
        ]
    )
    prices = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20230103", "close": 10.0},
            {"ts_code": "399001.SZ", "trade_date": "20230103", "close": 10.1},
            {"ts_code": "000001.SZ", "trade_date": "20231229", "close": 10.2},
            {"ts_code": "399001.SZ", "trade_date": "20231229", "close": 10.3},
            {"ts_code": "000001.SZ", "trade_date": "20240603", "close": 10.4},
            {"ts_code": "000002.SZ", "trade_date": "20240603", "close": 10.5},
            {"ts_code": "000001.SZ", "trade_date": "20240604", "close": 10.6},
        ]
    )
    daily_basic = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20230103", "turnover_rate": 1.0},
            {"ts_code": "000001.SZ", "trade_date": "20231229", "turnover_rate": 1.1},
        ]
    )

    storage.upsert_table("trade_cal", trade_cal, ["exchange", "cal_date"])
    storage.upsert_table("stock_basic", stock_basic, ["ts_code"])
    storage.upsert_table("prices", prices, ["ts_code", "trade_date"])
    storage.upsert_table("daily_basic", daily_basic, ["ts_code", "trade_date"])
    storage.append_update_log("stock_basic", "", "", len(stock_basic))
    storage.append_update_log("trade_cal", "20230101", "20240630", len(trade_cal))
    storage.append_update_log("prices", "20230101", "20240604", len(prices))
    storage.append_update_log("daily_basic", "20230101", "20231229", len(daily_basic))
    storage.record_sync_progress("fina_indicator", "000001.SZ", "20230101", "20231231", 1)
    storage.record_sync_progress("fina_indicator", "000001.SZ", "20240101", "20241231", 1)
    storage.record_sync_progress("income", "000001.SZ", "20230101", "20231231", 1)
    storage.record_sync_progress("income", "000001.SZ", "20240101", "20241231", 1)

    report = storage.annual_data_status_report()
    details = report["details"]

    assert report["stock_basic"]["status"] == "完成"
    assert report["stock_basic"]["stock_count"] == 2
    assert "基础信息" not in details["item"].tolist()
    assert details["year"].tolist()[:4] == [2023, 2024, 2023, 2024]

    by_key = {
        (row["item"], row["year"]): row
        for row in details.to_dict("records")
    }
    assert by_key[("交易日历", 2023)]["ratio"] == 1.0
    assert round(by_key[("交易日历", 2024)]["ratio"], 4) == round(182 / 366, 4)
    assert by_key[("日线数据", 2023)]["ratio"] == 1.0
    assert by_key[("日线数据", 2023)]["display_text"] == "2/2天"
    assert by_key[("日线数据", 2024)]["ratio"] == 1.0
    assert by_key[("日线数据", 2024)]["display_text"] == "2/2天"
    assert by_key[("每日指标", 2023)]["ratio"] == 1.0
    assert by_key[("每日指标", 2023)]["display_text"] == "2/2天"
    assert by_key[("每日指标", 2024)]["ratio"] == 0.0
    assert by_key[("每日指标", 2024)]["display_text"] == "0/2天"
    assert by_key[("财务指标", 2023)]["ratio"] == 1.0
    assert by_key[("财务指标", 2024)]["ratio"] == 0.5
    assert by_key[("资产负债表", 2024)]["display_text"] == "0%"


def test_annual_data_status_report_handles_empty_time_series_and_missing_sync_progress(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    stock_basic = pd.DataFrame(
        [{"ts_code": "000001.SZ", "name": "A", "list_date": "20200101"}]
    )
    storage.upsert_table("stock_basic", stock_basic, ["ts_code"])
    storage.append_update_log("stock_basic", "", "", len(stock_basic))

    report = storage.annual_data_status_report()

    assert report["stock_basic"]["status"] == "完成"
    assert report["stock_basic"]["stock_count"] == 1
    assert report["details"].empty


def test_completed_price_codes_from_existing_data_detects_middle_gap(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    trade_cal = pd.DataFrame(
        [
            {"exchange": "SSE", "cal_date": "20240102", "is_open": "1"},
            {"exchange": "SSE", "cal_date": "20240103", "is_open": "1"},
            {"exchange": "SSE", "cal_date": "20240104", "is_open": "1"},
        ]
    )
    stock_basic = pd.DataFrame([{"ts_code": "000001.SZ", "name": "A", "list_date": "20200101"}])
    prices = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20240102", "close": 10.0},
            {"ts_code": "000001.SZ", "trade_date": "20240104", "close": 10.2},
        ]
    )
    storage.upsert_table("trade_cal", trade_cal, ["exchange", "cal_date"])
    storage.upsert_table("stock_basic", stock_basic, ["ts_code"])
    storage.upsert_table("prices", prices, ["ts_code", "trade_date"])

    completed = storage.completed_price_codes_from_existing_data("20240102", "20240104")

    assert completed == set()


def test_completed_daily_basic_dates_from_existing_data_requires_expected_stock_count(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    trade_cal = pd.DataFrame(
        [
            {"exchange": "SSE", "cal_date": "20240102", "is_open": "1"},
            {"exchange": "SSE", "cal_date": "20240103", "is_open": "1"},
        ]
    )
    stock_basic = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "name": "A", "list_date": "20200101"},
            {"ts_code": "000002.SZ", "name": "B", "list_date": "20200101"},
        ]
    )
    daily_basic = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20240102", "turnover_rate": 1.0},
            {"ts_code": "000001.SZ", "trade_date": "20240103", "turnover_rate": 1.0},
            {"ts_code": "000002.SZ", "trade_date": "20240103", "turnover_rate": 1.0},
        ]
    )
    storage.upsert_table("trade_cal", trade_cal, ["exchange", "cal_date"])
    storage.upsert_table("stock_basic", stock_basic, ["ts_code"])
    storage.upsert_table("daily_basic", daily_basic, ["ts_code", "trade_date"])

    completed = storage.completed_daily_basic_dates_from_existing_data("20240102", "20240103")

    assert completed == {"20240103"}


def test_annual_data_status_report_index_coverage_ignores_zero_row_success_records(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    trade_cal = pd.DataFrame(
        [
            {"exchange": "SSE", "cal_date": "20180102", "is_open": "1"},
            {"exchange": "SSE", "cal_date": "20180103", "is_open": "1"},
        ]
    )
    index_prices = pd.DataFrame(
        [
            {"ts_code": code, "trade_date": trade_date, "close": 100.0}
            for code in storage.BENCHMARK_INDEXES.keys()
            for trade_date in ["20180102", "20180103"]
        ]
    )
    storage.upsert_table("trade_cal", trade_cal, ["exchange", "cal_date"])
    storage.upsert_table("index_prices", index_prices, ["ts_code", "trade_date"])
    for code in storage.BENCHMARK_INDEXES.keys():
        storage.record_sync_progress("index_prices", code, "20180101", "20180131", 0, status="success")
    storage.append_update_log("index_prices", "20180101", "20180131", len(index_prices))

    report = storage.annual_data_status_report()
    row = report["details"][
        (report["details"]["item"] == "指数行情") & (report["details"]["year"] == 2018)
    ].iloc[0]

    assert row["ratio"] == 1.0
    assert row["display_text"] == "100%"


def test_annual_data_status_report_daily_rows_use_open_date_coverage_text(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    trade_cal = pd.DataFrame(
        [
            {"exchange": "SSE", "cal_date": "20180102", "is_open": "1"},
            {"exchange": "SSE", "cal_date": "20180103", "is_open": "1"},
        ]
    )
    stock_basic = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "name": "A", "list_date": "20100101"},
            {"ts_code": "000002.SZ", "name": "B", "list_date": "20100101"},
        ]
    )
    prices = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20180102", "close": 10.0},
            {"ts_code": "000002.SZ", "trade_date": "20180102", "close": 10.1},
            {"ts_code": "000001.SZ", "trade_date": "20180103", "close": 10.2},
        ]
    )
    storage.upsert_table("trade_cal", trade_cal, ["exchange", "cal_date"])
    storage.upsert_table("stock_basic", stock_basic, ["ts_code"])
    storage.upsert_table("prices", prices, ["ts_code", "trade_date"])
    storage.append_update_log("prices", "20180101", "20180131", len(prices))

    report = storage.annual_data_status_report()
    row = report["details"][
        (report["details"]["item"] == "日线数据") & (report["details"]["year"] == 2018)
    ].iloc[0]

    assert row["ratio"] == 1.0
    assert row["display_text"] == "2/2天"
    assert row["status"] == "完成"


def test_backtest_readiness_report_marks_complete_range_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    _seed_complete_daily_data()
    for code in ["000001.SZ", "000002.SZ"]:
        storage.record_sync_progress("prices", code, "20240102", "20240104", 3)
        storage.record_sync_progress("fina_indicator", code, "20240102", "20240104", 0)
    for trade_date in ["20240102", "20240103", "20240104"]:
        storage.record_sync_progress("daily_basic", trade_date, "20240102", "20240104", 2)

    report = storage.backtest_readiness_report("20240102", "20240104")
    statuses = dict(zip(report["required"]["数据"], report["required"]["状态"]))

    assert report["overall_status"] == "可回测"
    assert statuses["日线数据"] == "完成"
    assert statuses["每日指标"] == "完成"
    assert statuses["财务指标"] == "完成"


def test_backtest_readiness_report_ignores_future_listed_stocks_for_price_sync(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    trade_cal = pd.DataFrame(
        [
            {"exchange": "SSE", "cal_date": "20240102", "is_open": "1"},
            {"exchange": "SSE", "cal_date": "20240103", "is_open": "1"},
        ]
    )
    stock_basic = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "name": "A", "list_date": "20200101"},
            {"ts_code": "000002.SZ", "name": "B", "list_date": "20240103"},
            {"ts_code": "000003.SZ", "name": "C", "list_date": "20250101"},
        ]
    )
    prices = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20240102", "close": 10.0},
            {"ts_code": "000001.SZ", "trade_date": "20240103", "close": 10.2},
            {"ts_code": "000002.SZ", "trade_date": "20240103", "close": 8.8},
        ]
    )
    daily_basic = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20240102", "turnover_rate": 1.0},
            {"ts_code": "000001.SZ", "trade_date": "20240103", "turnover_rate": 1.1},
            {"ts_code": "000002.SZ", "trade_date": "20240103", "turnover_rate": 0.9},
        ]
    )
    fina_indicator = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "ann_date": "20240131", "end_date": "20231231", "roe": 10.0},
            {"ts_code": "000002.SZ", "ann_date": "20240131", "end_date": "20231231", "roe": 9.0},
            {"ts_code": "000003.SZ", "ann_date": "20250131", "end_date": "20241231", "roe": 8.0},
        ]
    )

    storage.upsert_table("trade_cal", trade_cal, ["exchange", "cal_date"])
    storage.upsert_table("stock_basic", stock_basic, ["ts_code"])
    storage.upsert_table("prices", prices, ["ts_code", "trade_date"])
    storage.upsert_table("daily_basic", daily_basic, ["ts_code", "trade_date"])
    storage.upsert_table("fina_indicator", fina_indicator, ["ts_code", "ann_date", "end_date"])
    storage.record_sync_progress("prices", "000001.SZ", "20240102", "20240103", 2)
    storage.record_sync_progress("prices", "000002.SZ", "20240102", "20240103", 1)
    for trade_date, row_count in [("20240102", 1), ("20240103", 2)]:
        storage.record_sync_progress("daily_basic", trade_date, "20240102", "20240103", row_count)
    for code in ["000001.SZ", "000002.SZ", "000003.SZ"]:
        storage.record_sync_progress("fina_indicator", code, "20240102", "20240103", 1)

    report = storage.backtest_readiness_report("20240102", "20240103")
    price_row = report["required"][report["required"]["数据"] == "日线数据"].iloc[0]

    assert report["overall_status"] == "可回测"
    assert price_row["状态"] == "完成"
    assert "同步记录 2/2" in price_row["完成度"]


def test_backtest_readiness_report_flags_failed_financial_item(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    _seed_complete_daily_data()
    storage.record_sync_progress("prices", "000001.SZ", "20240102", "20240104", 3)
    storage.record_sync_progress("prices", "000002.SZ", "20240102", "20240104", 3)
    for trade_date in ["20240102", "20240103", "20240104"]:
        storage.record_sync_progress("daily_basic", trade_date, "20240102", "20240104", 2)
    storage.record_sync_progress("fina_indicator", "000001.SZ", "20240102", "20240104", 0)
    storage.record_sync_progress(
        "fina_indicator",
        "000002.SZ",
        "20240102",
        "20240104",
        0,
        status="failed",
        error="rate limit",
    )

    report = storage.backtest_readiness_report("20240102", "20240104")
    financial = report["required"][
        report["required"]["数据"] == "财务指标"
    ].iloc[0]

    assert report["overall_status"] == "需补齐"
    assert financial["状态"] == "需补齐"
    assert "失败股票 1" in financial["缺口/风险"]


def test_backtest_readiness_does_not_expect_financials_for_pre_range_delisted_stock(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    _seed_complete_daily_data()
    storage.upsert_table(
        "stock_basic",
        pd.DataFrame(
            [{"ts_code": "000099.SZ", "name": "退市样本", "list_date": "20200101", "delist_date": "20231231"}]
        ),
        ["ts_code"],
    )
    for code in ["000001.SZ", "000002.SZ"]:
        storage.record_sync_progress("prices", code, "20240102", "20240104", 3)
        storage.record_sync_progress("fina_indicator", code, "20240102", "20240104", 1)
    for trade_date in ["20240102", "20240103", "20240104"]:
        storage.record_sync_progress("daily_basic", trade_date, "20240102", "20240104", 2)

    report = storage.backtest_readiness_report("20240102", "20240104")
    financial = report["required"][report["required"]["数据"] == "财务指标"].iloc[0]

    assert "同步记录 2/2" in financial["完成度"]


def test_backtest_readiness_report_marks_legacy_data_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    _seed_complete_daily_data()
    storage.upsert_table(
        "fina_indicator",
        pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "ann_date": "20240131",
                    "end_date": "20231231",
                    "roe": 10.0,
                },
                {
                    "ts_code": "000002.SZ",
                    "ann_date": "20240131",
                    "end_date": "20231231",
                    "roe": 8.0,
                },
            ]
        ),
        ["ts_code", "ann_date", "end_date"],
    )

    report = storage.backtest_readiness_report("20240102", "20240104")

    assert report["overall_status"] == "无法确认"
    assert "无法确认" in report["required"]["状态"].tolist()


def test_benchmark_report_compares_strategy_with_index_range(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    storage.upsert_table(
        "index_prices",
        pd.DataFrame(
            [
                {"ts_code": "000001.SH", "trade_date": "20240102", "close": 100.0},
                {"ts_code": "000001.SH", "trade_date": "20240105", "close": 120.0},
            ]
        ),
        ["ts_code", "trade_date"],
    )

    report = storage.benchmark_report(
        "20240101",
        "20240106",
        strategy_return=0.25,
        indexes={"000001.SH": "上证指数"},
    )

    assert report.loc[0, "起始日期"] == "20240102"
    assert report.loc[0, "结束日期"] == "20240105"
    assert round(report.loc[0, "区间涨幅"], 4) == 0.2
    assert round(report.loc[0, "超额收益"], 4) == 0.05
    assert report.loc[0, "是否跑赢"] == "是"


def _seed_complete_daily_data() -> None:
    trade_cal = pd.DataFrame(
        [
            {"exchange": "SSE", "cal_date": "20240102", "is_open": "1"},
            {"exchange": "SSE", "cal_date": "20240103", "is_open": "1"},
            {"exchange": "SSE", "cal_date": "20240104", "is_open": "1"},
        ]
    )
    stock_basic = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "name": "A", "list_date": "20200101"},
            {"ts_code": "000002.SZ", "name": "B", "list_date": "20200101"},
        ]
    )
    rows = [
        {"ts_code": code, "trade_date": trade_date, "close": 10.0}
        for code in ["000001.SZ", "000002.SZ"]
        for trade_date in ["20240102", "20240103", "20240104"]
    ]
    prices = pd.DataFrame(rows)
    daily_basic = pd.DataFrame(
        [dict(row, turnover_rate=1.0) for row in rows]
    )

    storage.upsert_table("trade_cal", trade_cal, ["exchange", "cal_date"])
    storage.upsert_table("stock_basic", stock_basic, ["ts_code"])
    storage.upsert_table("prices", prices, ["ts_code", "trade_date"])
    storage.upsert_table("daily_basic", daily_basic, ["ts_code", "trade_date"])


def _trade_cal_rows(start_date: str, end_date: str, open_dates: list[str]) -> pd.DataFrame:
    dates = pd.date_range(start=pd.to_datetime(start_date), end=pd.to_datetime(end_date), freq="D")
    open_date_set = set(open_dates)
    return pd.DataFrame(
        [
            {
                "exchange": "SSE",
                "cal_date": trade_date.strftime("%Y%m%d"),
                "is_open": "1" if trade_date.strftime("%Y%m%d") in open_date_set else "0",
            }
            for trade_date in dates
        ]
    )
