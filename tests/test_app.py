import inspect

import app
from app import _format_sweep_summary, _sweep_option_label, resolve_base_parameter_values
import pandas as pd
from strategy_tool.parameter_sweep import ParameterSweepError


def test_resolve_base_parameter_values_keeps_single_run_sidebar_values():
    stop_loss_pct, liquidity_amount = resolve_base_parameter_values(
        run_mode="单次回测",
        use_stop=False,
        stop_loss_pct=None,
        liquidity_amount=3000.0,
        sweep_inputs={
            "base_use_stop": True,
            "base_stop_loss_pct": 15.0,
            "base_liquidity_amount_wan": 5000.0,
        },
    )

    assert stop_loss_pct is None
    assert liquidity_amount == 3000.0


def test_resolve_base_parameter_values_uses_optimization_panel_base_values():
    stop_loss_pct, liquidity_amount = resolve_base_parameter_values(
        run_mode="自动寻优",
        use_stop=False,
        stop_loss_pct=None,
        liquidity_amount=3000.0,
        sweep_inputs={
            "base_use_stop": True,
            "base_stop_loss_pct": 15.0,
            "base_liquidity_amount_wan": 5000.0,
        },
    )

    assert stop_loss_pct == 15.0
    assert liquidity_amount == 5000.0


def test_resolve_base_parameter_values_returns_none_when_optimization_stop_disabled():
    stop_loss_pct, liquidity_amount = resolve_base_parameter_values(
        run_mode="自动寻优",
        use_stop=True,
        stop_loss_pct=20.0,
        liquidity_amount=3000.0,
        sweep_inputs={
            "base_use_stop": False,
            "base_stop_loss_pct": 15.0,
            "base_liquidity_amount_wan": 5000.0,
        },
    )

    assert stop_loss_pct is None
    assert liquidity_amount == 5000.0


def test_optimization_base_settings_are_rendered_below_range_controls():
    source = inspect.getsource(app.render_optimization_controls)

    assert source.index('st.radio(\n            "止损 y2%"') < source.index(
        'st.caption("当前基准设置")'
    )
    assert source.index(
        'liquidity_mode, liquidity_start, liquidity_end, liquidity_step = _range_control('
    ) < source.index('st.caption("当前基准设置")')


def test_optimization_year_span_columns_use_a_wider_first_column():
    source = inspect.getsource(app.render_optimization_controls)

    assert 'st.columns([1.25, 1.0, 1.0])' in source


def test_single_run_renders_ma_confirmation_control_default_off():
    source = inspect.getsource(app.render_backtest_page)

    assert '"均线确认"' in source
    assert 'options=["关闭", "MA5", "MA10", "MA30"]' in source
    assert "buy_ma_window=buy_ma_window" in source


def test_single_run_renders_sell_confirmation_unit_default_off():
    source = inspect.getsource(app.render_backtest_page)

    assert '"启用止盈后卖出确认"' in source
    assert "use_sell_confirmation=use_sell_confirmation" in source
    assert "sell_confirmation_ma_window=sell_confirmation_ma_window" in source
    assert "sell_confirmation_pullback_pct=sell_confirmation_pullback_pct" in source


def test_cycle_trading_is_third_run_mode_and_uses_cycle_api():
    source = inspect.getsource(app.render_backtest_page)

    assert app.RUN_MODES == ["单次回测", "循环交易", "自动寻优"]
    assert "CycleTradingParams(" in source
    assert "run_cycle_trading(" in source
    assert '"买入确认模式"' in source
    assert '"冷却期（交易日）"' in source


def test_results_explain_dynamic_eligibility_and_cycle_funnel_units():
    backtest_source = inspect.getsource(app.render_backtest_page)
    results_source = inspect.getsource(app.render_results)

    assert "上市满 250 天按候选买入日动态判断" in backtest_source
    assert "资格阶段及以前按股票数统计" in results_source
    assert "历史名称未同步" in results_source


def test_data_page_exposes_historical_name_sync():
    source = inspect.getsource(app.render_data_page)

    assert "同步历史名称" in source
    assert "fetch_stock_namechanges" in source


def test_parallel_process_control_is_wired_to_cycle_and_optimization_only():
    source = inspect.getsource(app.render_backtest_page)

    assert '"并行进程数"' in source
    assert "options=[1, 2, 3, 4]" in source
    assert "index=1" in source
    assert source.count("process_count=process_count") == 2
    assert '"自动寻优使用多进程时' in source


def test_parameter_sweep_error_is_available_to_page_exception_handler():
    assert app.ParameterSweepError is ParameterSweepError


def test_optimization_renders_ma_range_controls():
    source = inspect.getsource(app.render_optimization_controls)

    assert '"均线确认"' in source
    assert 'options=["固定当前值", "组合寻优"]' in source
    assert '"buy_ma_mode": buy_ma_mode' in source
    assert '"buy_ma_values": buy_ma_values' in source


def test_sweep_summary_and_option_label_include_ma_window():
    summary = pd.DataFrame(
        [
            {
                "run_id": 1,
                "观察期开始": "20230101",
                "观察期结束": "20230331",
                "买入期开始": "20230401",
                "买入期结束": "20230531",
                "交易截止日": "20230630",
                "x_pct": 70,
                "take_profit_pct": 20,
                "stop_loss_pct": None,
                "liquidity_amount_yuan": 30_000_000,
                "buy_ma_window": 5,
                "use_sell_confirmation": True,
                "sell_confirmation_ma_window": 10,
                "sell_confirmation_pullback_pct": 10,
                "trade_count": 1,
                "annualized_return": 0.1,
                "max_capital_return": 0.2,
            }
        ]
    )

    formatted = _format_sweep_summary(summary)
    label = _sweep_option_label(summary.iloc[0].to_dict())

    assert formatted.iloc[0]["均线确认"] == "MA5"
    assert formatted.iloc[0]["卖出确认"] == "开启"
    assert formatted.iloc[0]["卖出确认MA"] == "MA10"
    assert formatted.iloc[0]["卖出回落%"] == "10.0"
    assert "均线=MA5" in label
    assert "卖出确认=开启" in label
