from __future__ import annotations

from io import BytesIO

import pandas as pd
import pytest
from openpyxl import load_workbook

from strategy_tool import storage
from strategy_tool import exports
from strategy_tool.exports import build_excel_report, build_sweep_excel_report
from strategy_tool.models import BacktestParams, BacktestResult, CycleTradingParams


def test_excel_report_includes_benchmark_sheet(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.duckdb")
    storage.upsert_table(
        "index_prices",
        pd.DataFrame(
            [
                {"ts_code": "000300.SH", "trade_date": "20240102", "close": 100.0},
                {"ts_code": "000300.SH", "trade_date": "20240105", "close": 120.0},
            ]
        ),
        ["ts_code", "trade_date"],
    )
    result = BacktestResult(
        layer="full",
        layer_label="完整止盈止损",
        trades=pd.DataFrame(),
        signals=pd.DataFrame(),
        funnel=pd.DataFrame(),
        logs=pd.DataFrame(),
        metrics={"max_capital_return": 0.25},
        equity_curve=pd.DataFrame(),
    )
    params = BacktestParams(
        observation_start="20240101",
        observation_end="20240101",
        buy_start="20240101",
        buy_end="20240105",
        trade_end="20240106",
    )

    workbook = load_workbook(BytesIO(build_excel_report(result, params=params)))

    assert "基准对比" in workbook.sheetnames
    rows = list(workbook["基准对比"].iter_rows(values_only=True))
    assert rows[0][:4] == ("基准", "代码", "起始日期", "起始点位")
    assert rows[1][1] == "000300.SH"
    assert round(rows[1][6], 4) == 0.2
    assert round(rows[1][9], 4) == 0.05


def test_excel_report_warns_when_index_chart_generation_fails(monkeypatch):
    def raise_boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(exports, "index_daily_prices", raise_boom)
    result = _result("000001.SZ", 0.15)
    params = _params("20240101")

    with pytest.warns(RuntimeWarning, match="生成指数走势工作表失败"):
        workbook = load_workbook(BytesIO(build_excel_report(result, params=params)))

    assert "基准对比" in workbook.sheetnames


def test_excel_report_accepts_cycle_trading_params(monkeypatch):
    monkeypatch.setattr(exports, "benchmark_report", lambda *_args, **_kwargs: pd.DataFrame())
    monkeypatch.setattr(exports, "index_daily_prices", lambda *_args, **_kwargs: pd.DataFrame())
    params = CycleTradingParams(
        buy_start="20240104",
        buy_end="20240131",
        trade_end="20240229",
        observation_years=3,
    )

    workbook = load_workbook(BytesIO(build_excel_report(_result("000001.SZ", 0.10), params=params)))

    assert "基准对比" in workbook.sheetnames


def test_excel_report_exports_dynamic_eligibility_methodology_and_audit_columns(monkeypatch):
    monkeypatch.setattr(exports, "benchmark_report", lambda *_args, **_kwargs: pd.DataFrame())
    monkeypatch.setattr(exports, "index_daily_prices", lambda *_args, **_kwargs: pd.DataFrame())
    result = _result("000001.SZ", 0.10)
    result.trades["listing_eligible_date"] = "20240103"
    result.trades["status_check_date"] = "20240201"
    result.trades["historical_name"] = "历史名称"
    result.methodology = {"historical_name_complete": False}

    workbook = load_workbook(BytesIO(build_excel_report(result, params=_params("20240101"))))

    assert "回测口径" in workbook.sheetnames
    method_values = [row[1] for row in workbook["回测口径"].iter_rows(values_only=True) if row[1]]
    assert any("动态判断" in str(value) for value in method_values)
    assert any("前视偏差" in str(value) for value in method_values)
    headers = [cell.value for cell in workbook["交易明细"][1]]
    assert "上市资格生效日" in headers
    assert "状态判定日" in headers
    assert "买入时历史名称" in headers


def test_sweep_excel_report_exports_all_combination_details(monkeypatch):
    monkeypatch.setattr(
        exports,
        "benchmark_report",
        lambda *_args, **_kwargs: pd.DataFrame([{"基准": "沪深300", "代码": "000300.SH"}]),
    )
    params_by_id = {
        1: _params("20240101", x_pct=50),
        2: _params("20240102", x_pct=60),
    }
    results = {
        1: _result("000001.SZ", 0.10),
        2: _result("000002.SZ", 0.20),
    }
    summary = pd.DataFrame(
        [
            {
                "run_id": 1,
                "参数组合": "#1",
                "x_pct": 50,
                "take_profit_pct": 20,
                "stop_loss_pct": None,
                "liquidity_amount_yuan": 30_000_000,
                "annualized_return": 0.10,
                "max_capital_return": 0.12,
            },
            {
                "run_id": 2,
                "参数组合": "#2",
                "x_pct": 60,
                "take_profit_pct": 25,
                "stop_loss_pct": 10,
                "liquidity_amount_yuan": 50_000_000,
                "annualized_return": 0.20,
                "max_capital_return": 0.18,
            },
        ]
    )

    workbook = load_workbook(
        BytesIO(
            build_sweep_excel_report(
                summary,
                results[1],
                params_by_id[1],
                all_results=results,
                params_by_id=params_by_id,
            )
        )
    )

    for sheet_name in ["全部信号漏斗", "全部交易明细", "全部剔除日志", "全部收益曲线", "全部基准对比"]:
        assert sheet_name in workbook.sheetnames
        rows = list(workbook[sheet_name].iter_rows(values_only=True))
        assert rows[0][:2] == ("序号", "参数组合")
        assert {row[0] for row in rows[1:]} == {1, 2}
    assert "所选核心指标" not in workbook.sheetnames
    assert "所选信号漏斗" not in workbook.sheetnames
    assert "所选交易明细" not in workbook.sheetnames
    assert "所选剔除日志" not in workbook.sheetnames
    assert "所选收益曲线" not in workbook.sheetnames
    assert "所选基准对比" not in workbook.sheetnames
    assert "回测口径" in workbook.sheetnames


def test_sweep_excel_report_ranking_headers_are_chinese():
    summary = pd.DataFrame(
        [
            {
                "run_id": 1,
                "参数组合": "#1",
                "x_pct": 50,
                "take_profit_pct": 20,
                "stop_loss_pct": None,
                "liquidity_amount_yuan": 30_000_000,
                "annualized_return": 0.10,
                "max_capital_return": 0.12,
            }
        ]
    )
    result = _result("000001.SZ", 0.10)

    workbook = load_workbook(BytesIO(build_sweep_excel_report(summary, result, _params("20240101"))))

    headers = [cell.value for cell in workbook["参数排行"][1]]
    assert "序号" in headers
    assert "x%" in headers
    assert "账户年化收益率" in headers
    assert "run_id" not in headers
    assert "x_pct" not in headers
    assert "annualized_return" not in headers


def test_excel_report_trade_detail_excludes_signal_wait_days():
    result = _result("000001.SZ", 0.10)
    result.trades["signal_wait_days"] = 2

    workbook = load_workbook(BytesIO(build_excel_report(result, params=_params("20240101"))))

    headers = [cell.value for cell in workbook["交易明细"][1]]
    assert "信号期时长" not in headers


def test_sweep_excel_report_includes_ma_window_context():
    params_by_id = {
        1: _params("20240101", x_pct=50, buy_ma_window=None),
        2: _params(
            "20240102",
            x_pct=60,
            buy_ma_window=5,
            use_sell_confirmation=True,
            sell_confirmation_ma_window=10,
            sell_confirmation_pullback_pct=10,
        ),
    }
    results = {
        1: _result("000001.SZ", 0.10),
        2: _result("000002.SZ", 0.20),
    }
    summary = pd.DataFrame(
        [
            {
                "run_id": 1,
                "参数组合": "#1",
                "x_pct": 50,
                "take_profit_pct": 20,
                "stop_loss_pct": None,
                "liquidity_amount_yuan": 30_000_000,
                "buy_ma_window": None,
                "use_sell_confirmation": False,
                "sell_confirmation_ma_window": 10,
                "sell_confirmation_pullback_pct": 10,
                "annualized_return": 0.10,
                "max_capital_return": 0.12,
            },
            {
                "run_id": 2,
                "参数组合": "#2",
                "x_pct": 60,
                "take_profit_pct": 25,
                "stop_loss_pct": 10,
                "liquidity_amount_yuan": 50_000_000,
                "buy_ma_window": 5,
                "use_sell_confirmation": True,
                "sell_confirmation_ma_window": 10,
                "sell_confirmation_pullback_pct": 10,
                "annualized_return": 0.20,
                "max_capital_return": 0.18,
            },
        ]
    )

    workbook = load_workbook(
        BytesIO(
            build_sweep_excel_report(
                summary,
                results[1],
                params_by_id[1],
                all_results=results,
                params_by_id=params_by_id,
            )
        )
    )

    ranking_headers = [cell.value for cell in workbook["参数排行"][1]]
    trade_headers = [cell.value for cell in workbook["全部交易明细"][1]]
    trade_rows = list(workbook["全部交易明细"].iter_rows(values_only=True))
    ma_index = trade_headers.index("均线确认")
    sell_confirmation_index = trade_headers.index("卖出确认")

    assert "均线确认" in ranking_headers
    assert "卖出确认" in ranking_headers
    assert "卖出确认MA" in ranking_headers
    assert "卖出回落%" in ranking_headers
    assert "均线确认" in trade_headers
    assert "卖出确认" in trade_headers
    assert {row[ma_index] for row in trade_rows[1:]} == {"关闭", "MA5"}
    assert {row[sell_confirmation_index] for row in trade_rows[1:]} == {"关闭", "开启"}


def test_sweep_excel_report_handles_trade_ma_column_without_duplicate_context():
    params_by_id = {
        1: _params("20240101", x_pct=50, buy_ma_window=5),
    }
    result = _result("000001.SZ", 0.10)
    result.trades["buy_ma_window"] = 5
    summary = pd.DataFrame(
        [
            {
                "run_id": 1,
                "参数组合": "#1",
                "x_pct": 50,
                "take_profit_pct": 20,
                "stop_loss_pct": None,
                "liquidity_amount_yuan": 30_000_000,
                "buy_ma_window": 5,
                "annualized_return": 0.10,
                "max_capital_return": 0.12,
            }
        ]
    )

    workbook = load_workbook(
        BytesIO(
            build_sweep_excel_report(
                summary,
                result,
                params_by_id[1],
                all_results={1: result},
                params_by_id=params_by_id,
            )
        )
    )

    headers = [cell.value for cell in workbook["全部交易明细"][1]]
    assert headers.count("均线确认") == 1


def _params(
    observation_start: str,
    x_pct: float = 50,
    buy_ma_window: int | None = None,
    use_sell_confirmation: bool = False,
    sell_confirmation_ma_window: int = 10,
    sell_confirmation_pullback_pct: float = 10.0,
) -> BacktestParams:
    return BacktestParams(
        observation_start=observation_start,
        observation_end="20240131",
        buy_start="20240201",
        buy_end="20240229",
        trade_end="20240331",
        x_pct=x_pct,
        buy_ma_window=buy_ma_window,
        use_sell_confirmation=use_sell_confirmation,
        sell_confirmation_ma_window=sell_confirmation_ma_window,
        sell_confirmation_pullback_pct=sell_confirmation_pullback_pct,
    )


def _result(ts_code: str, annualized_return: float) -> BacktestResult:
    return BacktestResult(
        layer="full",
        layer_label="完整止盈止损",
        trades=pd.DataFrame([{"ts_code": ts_code, "name": "测试股票", "net_return": 0.1}]),
        signals=pd.DataFrame(),
        funnel=pd.DataFrame([{"stage": "候选", "count": 1}]),
        logs=pd.DataFrame([{"ts_code": ts_code, "stage": "流动性", "reason": "测试"}]),
        metrics={
            "annualized_return": annualized_return,
            "max_capital_return": annualized_return,
        },
        equity_curve=pd.DataFrame([{"date": "20240301", "net_pnl": 100.0}]),
    )
