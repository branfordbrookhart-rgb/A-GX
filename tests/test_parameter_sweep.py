from __future__ import annotations

import pandas as pd
import pytest

from strategy_tool.models import BacktestParams, BacktestResult
from strategy_tool.parameter_sweep import (
    ParameterSweepError,
    build_parameter_grid,
    build_range_values,
    build_rolling_date_scenarios,
    parse_date_scenarios,
    parse_float_list,
    rank_summary,
)


def test_parse_float_list_dedupes_and_accepts_none_token():
    result = parse_float_list("30, 40, 30, 无", "止损", allow_none=True)

    assert result == [30.0, 40.0, None]


def test_parse_float_list_rejects_invalid_value():
    with pytest.raises(ParameterSweepError, match="无法识别"):
        parse_float_list("30,bad", "x")


def test_parse_date_scenarios_normalizes_lines():
    result = parse_date_scenarios(
        "2023-01-01,2023-03-31,2023-04-01,2023-05-31,2023-06-30\n"
        "2024/01/01,2024/03/31,2024/04/01,2024/05/31,2024/06/30"
    )

    assert result == [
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
    ]


def test_parse_date_scenarios_rejects_bad_column_count():
    with pytest.raises(ParameterSweepError, match="需要 5 个日期"):
        parse_date_scenarios("2023-01-01,2023-03-31")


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

    assert len(result) == 8
    assert {item.x_pct for item in result} == {30.0, 40.0}
    assert {item.stop_loss_pct for item in result} == {None, 20.0}
    assert {item.trade_end for item in result} == {"20230630", "20240630"}


def test_build_parameter_grid_rejects_too_many_combinations():
    with pytest.raises(ParameterSweepError, match="超过上限"):
        build_parameter_grid(
            _base_params(),
            x_values=[1, 2, 3],
            take_profit_values=[1, 2, 3],
            stop_loss_values=[1, 2, 3],
            liquidity_amount_yuan_values=[1, 2, 3],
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
