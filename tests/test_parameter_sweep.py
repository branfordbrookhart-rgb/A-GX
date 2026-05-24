from __future__ import annotations

from dataclasses import replace

import pandas as pd
from pandas.testing import assert_frame_equal
import pytest

from strategy_tool.models import BacktestParams, BacktestResult, CostModel, DataBundle, QualityThresholds
from strategy_tool.parameter_sweep import (
    ParameterSweepError,
    _params_key,
    build_parameter_grid,
    build_range_values,
    build_rolling_date_scenarios,
    rank_summary,
    run_parameter_sweep,
)


def test_build_parameter_grid_uses_base_when_lists_are_empty():
    base = _base_params()

    result = build_parameter_grid(base)

    assert result == [base]


def test_build_parameter_grid_builds_cartesian_product():
    base = _base_params()
    result = build_parameter_grid(
        base,
        x_values=[30.0, 40.0],
        take_profit_values=[10.0],
        stop_loss_values=[None, 20.0],
        liquidity_amount_yuan_values=[10_000_000.0],
        buy_ma_window_values=[None, 5],
        date_scenarios=[
            {
                "observation_start": "20230101",
                "observation_end": "20230331",
                "buy_start": "20230401",
                "buy_end": "20230531",
                "trade_end": "20230630",
            },
            {
                "observation_start": "20240101",
                "observation_end": "20240331",
                "buy_start": "20240401",
                "buy_end": "20240531",
                "trade_end": "20240630",
            },
        ],
    )

    assert len(result) == 16
    assert {item.x_pct for item in result} == {30.0, 40.0}
    assert {item.stop_loss_pct for item in result} == {None, 20.0}
    assert {item.buy_ma_window for item in result} == {None, 5}
    assert {item.trade_end for item in result} == {"20230630", "20240630"}


def test_build_parameter_grid_keeps_different_ma_windows_distinct():
    base = _base_params()

    result = build_parameter_grid(base, buy_ma_window_values=[None, 5, 10])

    assert [item.buy_ma_window for item in result] == [None, 5, 10]


def test_build_parameter_grid_keeps_different_sell_confirmation_settings_distinct():
    enabled = _base_params()
    disabled = BacktestParams(
        observation_start=enabled.observation_start,
        observation_end=enabled.observation_end,
        buy_start=enabled.buy_start,
        buy_end=enabled.buy_end,
        trade_end=enabled.trade_end,
        x_pct=enabled.x_pct,
        take_profit_pct=enabled.take_profit_pct,
        stop_loss_pct=enabled.stop_loss_pct,
        liquidity_amount_yuan=enabled.liquidity_amount_yuan,
        use_sell_confirmation=False,
        sell_confirmation_ma_window=10,
        sell_confirmation_pullback_pct=10,
    )
    enabled = BacktestParams(
        observation_start=enabled.observation_start,
        observation_end=enabled.observation_end,
        buy_start=enabled.buy_start,
        buy_end=enabled.buy_end,
        trade_end=enabled.trade_end,
        x_pct=enabled.x_pct,
        take_profit_pct=enabled.take_profit_pct,
        stop_loss_pct=enabled.stop_loss_pct,
        liquidity_amount_yuan=enabled.liquidity_amount_yuan,
        use_sell_confirmation=True,
        sell_confirmation_ma_window=10,
        sell_confirmation_pullback_pct=10,
    )

    assert disabled != enabled
    assert _params_key(disabled) != _params_key(enabled)
    assert len({disabled, enabled}) == 2


def test_build_parameter_grid_rejects_too_many_combinations():
    with pytest.raises(ParameterSweepError, match="超过上限"):
        build_parameter_grid(
            _base_params(),
            x_values=[1, 2, 3],
            take_profit_values=[1, 2, 3],
            stop_loss_values=[1, 2, 3],
            liquidity_amount_yuan_values=[1, 2, 3],
            buy_ma_window_values=[None, 5],
            date_scenarios=[
                {
                    "observation_start": "20230101",
                    "observation_end": "20230331",
                    "buy_start": "20230401",
                    "buy_end": "20230531",
                    "trade_end": "20230630",
                }
            ],
            max_combinations=10,
        )


def test_rank_summary_sorts_by_requested_metric():
    summary = pd.DataFrame(
        [
            {"run_id": 1, "annualized_return": 0.1, "max_capital_return": 0.3},
            {"run_id": 2, "annualized_return": 0.5, "max_capital_return": 0.2},
            {"run_id": 3, "annualized_return": 0.2, "max_capital_return": 0.6},
        ]
    )

    by_annual = rank_summary(summary, "annualized_return", top_n=2)
    by_capital = rank_summary(summary, "max_capital_return", top_n=2)

    assert by_annual["run_id"].tolist() == [2, 3]
    assert by_capital["run_id"].tolist() == [3, 1]


def test_build_range_values_includes_endpoint_when_step_lands_on_it():
    result = build_range_values(10, 20, 5, "x")

    assert result == [10.0, 15.0, 20.0]


def test_build_range_values_rejects_bad_range_and_step():
    with pytest.raises(ParameterSweepError, match="结束值不能小于开始值"):
        build_range_values(20, 10, 5, "x")
    with pytest.raises(ParameterSweepError, match="步长必须大于 0"):
        build_range_values(10, 20, 0, "x")


def test_build_rolling_date_scenarios_rolls_one_year_at_a_time():
    result = build_rolling_date_scenarios("20150101", "20250101", 2, 2, 1)

    assert len(result) == 9
    assert result[0] == {
        "observation_start": "20150101",
        "observation_end": "20170101",
        "buy_start": "20170101",
        "buy_end": "20190101",
        "trade_end": "20200101",
    }
    assert result[-1]["observation_start"] == "20230101"
    assert result[-1]["observation_end"] == "20250101"


def test_build_rolling_date_scenarios_matches_example_windows():
    result = build_rolling_date_scenarios("20150101", "20200101", 2, 2, 1)

    assert [
        (
            item["observation_start"],
            item["observation_end"],
            item["buy_start"],
            item["buy_end"],
            item["trade_end"],
        )
        for item in result
    ] == [
        ("20150101", "20170101", "20170101", "20190101", "20200101"),
        ("20160101", "20180101", "20180101", "20200101", "20210101"),
        ("20170101", "20190101", "20190101", "20210101", "20220101"),
        ("20180101", "20200101", "20200101", "20220101", "20230101"),
    ]


def test_parameter_sweep_parallel_execution_matches_serial_result_and_reports_progress():
    base = _runnable_params()
    params_list = [base, replace(base, x_pct=75.0)]
    events = []
    arguments = (_sweep_bundle(), params_list, QualityThresholds(), CostModel())

    serial_summary, serial_results = run_parameter_sweep(*arguments, process_count=1)
    parallel_summary, parallel_results = run_parameter_sweep(
        *arguments,
        progress=events.append,
        process_count=2,
    )

    assert_frame_equal(parallel_summary, serial_summary)
    assert list(parallel_results) == list(serial_results) == [1, 2]
    for run_id in serial_results:
        assert_frame_equal(parallel_results[run_id].trades, serial_results[run_id].trades)
        assert parallel_results[run_id].metrics == serial_results[run_id].metrics
    assert events[-1]["completed"] == events[-1]["total"] == 2


@pytest.mark.parametrize("process_count", [0, 5])
def test_parameter_sweep_rejects_invalid_process_count(process_count):
    with pytest.raises(ValueError, match="process_count"):
        run_parameter_sweep(
            _sweep_bundle(),
            [_runnable_params()],
            QualityThresholds(),
            CostModel(),
            process_count=process_count,
        )


def _base_params() -> BacktestParams:
    return BacktestParams(
        observation_start="20230101",
        observation_end="20230331",
        buy_start="20230401",
        buy_end="20230531",
        trade_end="20230630",
        x_pct=70,
        take_profit_pct=20,
        stop_loss_pct=None,
        liquidity_amount_yuan=30_000_000,
    )


def _runnable_params() -> BacktestParams:
    return BacktestParams(
        observation_start="20230102",
        observation_end="20230103",
        buy_start="20230104",
        buy_end="20230105",
        trade_end="20230109",
        x_pct=70,
        take_profit_pct=20,
        liquidity_amount_yuan=0,
        use_liquidity_filter=False,
        use_quality_filter=False,
    )


def _sweep_bundle() -> DataBundle:
    closes = [10, 20, 14, 17, 18, 19]
    dates = pd.bdate_range("2023-01-02", periods=len(closes))
    prices = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": date.strftime("%Y%m%d"),
                "open": float(close),
                "high": float(close),
                "low": float(close),
                "close": float(close),
                "pre_close": float(close),
                "vol": 100000,
                "amount": 50000,
                "adj_factor": 1,
                "up_limit": float(close) * 1.1,
                "down_limit": float(close) * 0.9,
            }
            for date, close in zip(dates, closes)
        ]
    )
    return DataBundle(
        prices=prices,
        stock_basic=pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "name": "参数样本",
                    "industry": "软件服务",
                    "market": "主板",
                    "list_date": "20000101",
                    "list_status": "L",
                }
            ]
        ),
        daily_basic=pd.DataFrame(),
        fina_indicator=pd.DataFrame(),
        income=pd.DataFrame(),
        balancesheet=pd.DataFrame(),
        cashflow=pd.DataFrame(),
    )
