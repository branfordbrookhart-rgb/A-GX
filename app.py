from __future__ import annotations

from datetime import date
from time import monotonic
from typing import Any, Dict

import altair as alt
import pandas as pd
import streamlit as st

from strategy_tool.calculations import annualized_return
from strategy_tool.backtest import run_backtest, run_decomposition
from strategy_tool.cycle_trading import run_cycle_trading
from strategy_tool.config import (
    DB_PATH,
    clear_sync_pause,
    ensure_app_dirs,
    get_tushare_token,
    is_sync_paused,
    request_sync_pause,
    save_tushare_token,
)
from data_sync.sync_financial_incremental import sync_financial_incremental
from strategy_tool.display import (
    EQUITY_COLUMN_LABELS,
    FUNNEL_COLUMN_LABELS,
    LOG_COLUMN_LABELS,
    METRIC_LABELS,
    STATUS_COLUMN_LABELS,
    TRADE_COLUMN_LABELS,
    metrics_to_chinese,
    rename_columns,
    table_label,
)
from strategy_tool.exports import (
    build_excel_report,
    build_sweep_excel_report,
    dataframe_to_csv_bytes,
)
from strategy_tool.models import BacktestParams, CostModel, CycleTradingParams, QualityThresholds
from strategy_tool.parameter_sweep import (
    MAX_SWEEP_COMBINATIONS,
    ParameterSweepError,
    build_parameter_grid,
    build_range_values,
    build_rolling_date_scenarios,
    rank_summary,
    run_parameter_sweep,
    sweep_date_range,
)
from strategy_tool.storage import (
    annual_data_status_report,
    benchmark_report,
    index_daily_prices,
    load_bundle,
)
from strategy_tool.sync_progress import SyncEtaClock, estimate_remaining, progress_counts
from strategy_tool.tushare_client import (
    fetch_daily_bundle,
    fetch_financials,
    fetch_index_prices,
    fetch_stock_basic,
    fetch_stock_namechanges,
    fetch_trade_cal,
)


st.set_page_config(
    page_title="A股质量成长回撤策略工具",
    page_icon="A",
    layout="wide",
)
st.markdown(
    """
    <style>
    [data-testid="stSidebar"] {
        min-width: 520px;
        max-width: 520px;
    }
    [data-testid="stSidebar"] [data-testid="stVerticalBlock"] {
        gap: 0.65rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


APP_MIN_DATE = date(1990, 1, 1)
RUN_MODES = ["单次回测", "循环交易", "自动寻优"]
BUY_MA_OPTIONS = ["关闭", "MA5", "MA10", "MA30"]


def main() -> None:
    st.title("A股质量成长回撤策略工具")
    st.caption("质量成长反转 · 日线底库 · 信号漏斗 · 策略拆解")

    tabs = st.tabs(["回测", "指数行情", "数据管理", "设置"])
    with tabs[0]:
        render_backtest_page()
    with tabs[1]:
        render_index_page()
    with tabs[2]:
        render_data_page()
    with tabs[3]:
        render_settings_page()


def resolve_base_parameter_values(
    run_mode: str,
    *,
    use_stop: bool,
    stop_loss_pct: float | None,
    liquidity_amount: float,
    sweep_inputs: Dict[str, Any],
) -> tuple[float | None, float]:
    resolved_stop_loss_pct = stop_loss_pct if use_stop else None
    resolved_liquidity_amount = float(liquidity_amount)
    if run_mode != "自动寻优":
        return resolved_stop_loss_pct, resolved_liquidity_amount

    base_use_stop = bool(sweep_inputs.get("base_use_stop"))
    base_stop_loss_pct = sweep_inputs.get("base_stop_loss_pct")
    base_liquidity_amount_wan = sweep_inputs.get("base_liquidity_amount_wan")
    resolved_stop_loss_pct = (
        float(base_stop_loss_pct)
        if base_use_stop and base_stop_loss_pct is not None
        else None
    )
    if base_liquidity_amount_wan is not None:
        resolved_liquidity_amount = float(base_liquidity_amount_wan)
    return resolved_stop_loss_pct, resolved_liquidity_amount


def render_backtest_page() -> None:
    with st.sidebar:
        st.header("回测参数")
        st.caption("上市满 250 天按候选买入日动态判断。")
        run_mode = st.selectbox("回测模式", RUN_MODES)
        process_count = 1
        if run_mode in ("循环交易", "自动寻优"):
            process_count = int(
                st.selectbox(
                    "并行进程数",
                    options=[1, 2, 3, 4],
                    index=1,
                    key=f"{run_mode}_process_count",
                )
            )
            if run_mode == "自动寻优":
                st.caption("自动寻优使用多进程时，每个进程都会持有区间数据；长区间建议从 1 或 2 开始。")
        latest_date = date.today()
        year_start = date(latest_date.year, 1, 1)
        use_stop = False
        stop_loss_pct = None
        liquidity_amount = 3000.0
        buy_ma_window = None
        entry_confirm_mode = "strict"
        observation_years = 3
        cooling_days = 20
        max_trades_per_stock = 99
        max_trades_per_stock_per_year = 99
        use_sell_confirmation = False
        sell_confirmation_ma_window = 10
        sell_confirmation_pullback_pct = 10.0
        if run_mode == "自动寻优":
            observation_start = year_start
            observation_end = year_start
            buy_start = year_start
            buy_end = year_start
            trade_end = latest_date
            x_pct = 30.0
            take_profit_pct = 60.0
        elif run_mode == "循环交易":
            observation_start = year_start
            observation_end = year_start
            st.caption("买入窗口")
            buy_col1, buy_col2 = st.columns(2)
            buy_start = _date_input(buy_col1, "买入期开始", year_start, key="cycle_buy_start")
            buy_end = _date_input(buy_col2, "买入期结束", year_start, key="cycle_buy_end")
            trade_end = _date_input("交易截止日", latest_date, key="cycle_trade_end")
            x_pct = st.slider("回撤触发 x%", 5.0, 100.0, 70.0, 5.0, key="cycle_x_pct")
            observation_years = int(
                st.number_input(
                    "滚动观察窗口（年）",
                    min_value=1,
                    max_value=20,
                    value=3,
                    step=1,
                    key="cycle_observation_years",
                )
            )
            buy_ma_window = _ma_label_to_window(
                st.selectbox(
                    "买入均线确认",
                    options=["关闭", "MA5", "MA10", "MA30"],
                    key="cycle_buy_ma_window",
                )
            )
            if buy_ma_window is not None:
                entry_confirm_mode = {
                    "严格": "strict",
                    "宽松": "loose",
                }[
                    st.radio(
                        "买入确认模式",
                        options=["严格", "宽松"],
                        horizontal=True,
                        key="cycle_entry_confirm_mode",
                    )
                ]
            cycle_col1, cycle_col2, cycle_col3 = st.columns(3)
            cooling_days = int(
                cycle_col1.number_input(
                    "冷却期（交易日）",
                    min_value=0,
                    value=20,
                    step=1,
                    key="cycle_cooling_days",
                )
            )
            max_trades_per_stock = int(
                cycle_col2.number_input(
                    "单股最多轮次",
                    min_value=1,
                    value=99,
                    step=1,
                    key="cycle_max_trades_per_stock",
                )
            )
            max_trades_per_stock_per_year = int(
                cycle_col3.number_input(
                    "单股每年最多轮次",
                    min_value=1,
                    value=99,
                    step=1,
                    key="cycle_max_trades_per_stock_per_year",
                )
            )
            take_profit_pct = st.slider("止盈 y1%", 5.0, 100.0, 60.0, 5.0, key="cycle_take_profit_pct")
            use_sell_confirmation = st.checkbox("启用止盈后卖出确认", value=False, key="cycle_use_sell_confirmation")
            if use_sell_confirmation:
                sell_col1, sell_col2 = st.columns(2)
                sell_confirmation_ma_window = int(
                    sell_col1.number_input(
                        "MA天数",
                        min_value=1,
                        value=10,
                        step=1,
                        key="cycle_sell_confirmation_ma_window",
                    )
                )
                sell_confirmation_pullback_pct = float(
                    sell_col2.number_input(
                        "回落比例%",
                        min_value=0.1,
                        max_value=100.0,
                        value=10.0,
                        step=1.0,
                        key="cycle_sell_confirmation_pullback_pct",
                    )
                )
            use_stop = st.checkbox("启用止损 y2%", value=False, key="cycle_use_stop")
            stop_loss_pct = (
                st.slider("止损 y2%", 5.0, 80.0, 20.0, 5.0, key="cycle_stop_loss_pct")
                if use_stop
                else None
            )
            liquidity_amount = st.number_input(
                "近60日平均成交额阈值（万元）",
                min_value=0.0,
                value=3000.0,
                step=500.0,
                key="cycle_liquidity_amount",
            )
        else:
            st.caption("观察期")
            obs_col1, obs_col2 = st.columns(2)
            observation_start = _date_input(
                obs_col1, "观察期开始", year_start, key="observation_start"
            )
            observation_end = _date_input(
                obs_col2, "观察期结束", year_start, key="observation_end"
            )
            st.caption("买入期")
            buy_col1, buy_col2 = st.columns(2)
            buy_start = _date_input(buy_col1, "买入期开始", year_start, key="buy_start")
            buy_end = _date_input(buy_col2, "买入期结束", year_start, key="buy_end")
            trade_end = _date_input("交易截止日", latest_date, key="trade_end")
            x_pct = st.slider("回撤触发 x%", 5.0, 100.0, 30.0, 5.0)
            buy_ma_window = _ma_label_to_window(
                st.selectbox("均线确认", options=["关闭", "MA5", "MA10", "MA30"])
            )
            take_profit_pct = st.slider("止盈 y1%", 5.0, 100.0, 60.0, 5.0)
            use_sell_confirmation = st.checkbox("启用止盈后卖出确认", value=False)
            if use_sell_confirmation:
                sell_col1, sell_col2 = st.columns(2)
                sell_confirmation_ma_window = int(
                    sell_col1.number_input(
                        "MA天数",
                        min_value=1,
                        value=10,
                        step=1,
                        key="sell_confirmation_ma_window",
                    )
                )
                sell_confirmation_pullback_pct = float(
                    sell_col2.number_input(
                        "回落比例%",
                        min_value=0.1,
                        max_value=100.0,
                        value=10.0,
                        step=1.0,
                        key="sell_confirmation_pullback_pct",
                    )
                )
            use_stop = st.checkbox("启用止损 y2%", value=False)
            stop_loss_pct = (
                st.slider("止损 y2%", 5.0, 80.0, 20.0, 5.0)
                if use_stop
                else None
            )
            liquidity_amount = st.number_input(
                "近60日平均成交额阈值（万元）",
                min_value=0.0,
                value=3000.0,
                step=500.0,
            )
        run_decomposition_analysis = False
        if run_mode == "单次回测":
            run_decomposition_analysis = st.checkbox(
                "同时生成策略拆解分析",
                value=False,
                help="主回测始终按完整策略运行；勾选后会额外计算价格、流动性、质量等分层结果。",
            )
        sweep_inputs = {}
        if run_mode == "自动寻优":
            sweep_inputs = render_optimization_controls()
            observation_start = sweep_inputs.get("rolling_start", _date_value(year_start))
            observation_end = sweep_inputs.get("rolling_end", _date_value(year_start))
            buy_start = observation_start
            buy_end = observation_start
            trade_end = observation_end
            x_pct = float(sweep_inputs.get("x_fixed_value") or x_pct)
            take_profit_pct = float(
                sweep_inputs.get("take_profit_fixed_value") or take_profit_pct
            )
            buy_ma_window = _ma_label_to_window(
                sweep_inputs.get("buy_ma_fixed_value") or "关闭"
            )
            use_sell_confirmation = bool(sweep_inputs.get("base_use_sell_confirmation"))
            sell_confirmation_ma_window = int(
                sweep_inputs.get("base_sell_confirmation_ma_window") or 10
            )
            sell_confirmation_pullback_pct = float(
                sweep_inputs.get("base_sell_confirmation_pullback_pct") or 10.0
            )
        stop_loss_pct, liquidity_amount = resolve_base_parameter_values(
            run_mode,
            use_stop=use_stop,
            stop_loss_pct=stop_loss_pct,
            liquidity_amount=liquidity_amount,
            sweep_inputs=sweep_inputs,
        )
        thresholds = render_filter_controls()
        st.header("交易成本")
        commission_rate = st.number_input("佣金率", value=0.00025, format="%.6f")
        stamp_duty_rate = st.number_input("印花税率", value=0.0005, format="%.6f")
        slippage_bps = st.number_input("滑点 bps", value=5.0, step=1.0)
        run_button_label = {
            "单次回测": "运行回测",
            "循环交易": "运行循环交易",
            "自动寻优": "运行自动寻优",
        }[run_mode]
        run_clicked = st.button(run_button_label, type="primary", use_container_width=True)

    if run_mode == "循环交易":
        params = CycleTradingParams(
            buy_start=_date_value(buy_start),
            buy_end=_date_value(buy_end),
            trade_end=_date_value(trade_end),
            x_pct=x_pct,
            observation_years=observation_years,
            buy_ma_window=buy_ma_window,
            entry_confirm_mode=entry_confirm_mode,
            cooling_days=cooling_days,
            max_trades_per_stock=max_trades_per_stock,
            max_trades_per_stock_per_year=max_trades_per_stock_per_year,
            take_profit_pct=take_profit_pct,
            stop_loss_pct=stop_loss_pct,
            liquidity_amount_yuan=liquidity_amount * 10_000,
            use_sell_confirmation=use_sell_confirmation,
            sell_confirmation_ma_window=sell_confirmation_ma_window,
            sell_confirmation_pullback_pct=sell_confirmation_pullback_pct,
        )
    else:
        params = BacktestParams(
            observation_start=_date_value(observation_start),
            observation_end=_date_value(observation_end),
            buy_start=_date_value(buy_start),
            buy_end=_date_value(buy_end),
            trade_end=_date_value(trade_end),
            x_pct=x_pct,
            take_profit_pct=take_profit_pct,
            stop_loss_pct=stop_loss_pct,
            liquidity_amount_yuan=liquidity_amount * 10_000,
            buy_ma_window=buy_ma_window,
            use_sell_confirmation=use_sell_confirmation,
            sell_confirmation_ma_window=sell_confirmation_ma_window,
            sell_confirmation_pullback_pct=sell_confirmation_pullback_pct,
        )
    cost_model = CostModel(
        commission_rate=commission_rate,
        stamp_duty_rate=stamp_duty_rate,
        slippage_bps=slippage_bps,
    )

    if run_clicked:
        progress_bar = st.progress(0.0, text="准备运行回测...")
        status = st.empty()
        metric_cols = st.columns(3)
        elapsed_metric = metric_cols[0].empty()
        remaining_metric = metric_cols[1].empty()
        stage_metric = metric_cols[2].empty()
        started_at = monotonic()

        def render_backtest_progress(event: Dict[str, Any]) -> None:
            now = monotonic()
            total = float(event.get("total") or 1)
            completed = float(event.get("completed") or 0)
            sub_completed = event.get("sub_completed")
            sub_total = event.get("sub_total")
            effective_completed = completed
            sub_text = ""
            if sub_completed is not None and sub_total:
                effective_completed = completed + min(
                    max(float(sub_completed) / float(sub_total), 0.0), 1.0
                )
                sub_text = f" · {int(sub_completed)}/{int(sub_total)}"
            progress_value = min(max(effective_completed / total, 0.0), 1.0)
            elapsed = now - started_at
            remaining = estimate_remaining(elapsed, effective_completed, total)
            phase_label = str(event.get("phase_label") or "回测中")
            item = event.get("item")
            item_text = f" · 当前 {item}" if item else ""

            progress_bar.progress(
                progress_value,
                text=f"{phase_label}{sub_text}",
            )
            status.info(
                f"{phase_label}{sub_text}{item_text}；"
                f"已用 {_format_duration(elapsed)}；"
                f"预计剩余 {_format_duration(remaining)}"
            )
            elapsed_metric.metric("已用时间", _format_duration(elapsed))
            remaining_metric.metric("预计剩余", _format_duration(remaining))
            stage_metric.metric("阶段进度", f"{int(min(completed, total))}/{int(total)}")

        try:
            if run_mode == "单次回测":
                bundle = _load_data_for_params(params)
                result = run_backtest(
                    bundle,
                    params,
                    thresholds,
                    cost_model,
                    layer="full",
                    progress=render_backtest_progress,
                )
                decomposition = None
                if run_decomposition_analysis:
                    render_backtest_progress(
                        {
                            "phase_label": "策略拆解分析",
                            "completed": 0,
                            "total": 1,
                        }
                    )
                    decomposition = run_decomposition(
                        bundle,
                        params,
                        thresholds,
                        cost_model,
                        progress=render_backtest_progress,
                    )
                progress_bar.progress(1.0, text="回测完成")
                st.session_state["single_result"] = result
                st.session_state["single_decomposition"] = decomposition
                st.session_state["single_params"] = params
                st.session_state["active_backtest_mode"] = run_mode
            elif run_mode == "循环交易":
                bundle = _load_data_for_params(params)
                result = run_cycle_trading(
                    bundle,
                    params,
                    thresholds,
                    cost_model,
                    progress=render_backtest_progress,
                    process_count=process_count,
                )
                progress_bar.progress(1.0, text="循环交易完成")
                st.session_state["single_result"] = result
                st.session_state["single_decomposition"] = None
                st.session_state["single_params"] = params
                st.session_state["active_backtest_mode"] = run_mode
            else:
                params_list = _build_optimization_params(params, sweep_inputs)
                start, end = sweep_date_range(params_list)
                start = min(_bundle_start_for_params(item) for item in params_list)
                bundle = load_bundle(start, end)
                summary, results = run_parameter_sweep(
                    bundle,
                    params_list,
                    thresholds,
                    cost_model,
                    progress=render_backtest_progress,
                    process_count=process_count,
                )
                params_by_id = {
                    index: item for index, item in enumerate(params_list, start=1)
                }
                progress_bar.progress(1.0, text="寻优完成")
                st.session_state["sweep_summary"] = summary
                st.session_state["sweep_results"] = results
                st.session_state["sweep_params"] = params_by_id
                st.session_state["selected_sweep_id"] = int(summary.iloc[0]["run_id"]) if not summary.empty else None
                st.session_state["active_backtest_mode"] = run_mode
                top_n = int(sweep_inputs.get("top_n") or 20)
                if run_mode == "自动寻优":
                    st.session_state["optimization_summary_by_annual"] = rank_summary(
                        summary,
                        "annualized_return",
                        top_n=top_n,
                    )
                    st.session_state["optimization_summary_by_capital"] = rank_summary(
                        summary,
                        "max_capital_return",
                        top_n=top_n,
                    )
                st.success(f"已完成 {len(params_by_id)} 组参数回测。")
        except ParameterSweepError as exc:
            progress_bar.empty()
            st.error(str(exc))
        except Exception as exc:
            progress_bar.empty()
            st.error(f"回测失败：{exc}")

    active_mode = st.session_state.get("active_backtest_mode")
    if active_mode in ("单次回测", "循环交易"):
        result = st.session_state.get("single_result")
        decomposition = st.session_state.get("single_decomposition")
        saved_params = st.session_state.get("single_params")
        if result is not None:
            render_results(result, decomposition, saved_params)
            return
    if active_mode == "自动寻优":
        render_sweep_results()
        return

    st.info("设置参数后点击运行。回测统一使用本地 DuckDB 数据。")


def render_optimization_controls() -> Dict[str, Any]:
    with st.expander("自动寻优参数设置", expanded=True):
        st.caption("每个条件可固定为当前基准值，也可改为范围寻优；范围按起点、终点、步长生成组合。")
        st.caption("日期按年份滚动：每年向后平移一次，价格观察期结束不超过滚动结束边界。")
        date_col1, date_col2 = st.columns(2)
        rolling_start = _date_input(
            date_col1,
            "滚动起始日期",
            date(2015, 1, 1),
            key="optimization_rolling_start",
        )
        rolling_end = _date_input(
            date_col2,
            "滚动结束边界",
            date(2026, 1, 1),
            key="optimization_rolling_end",
        )
        span_col1, span_col2, span_col3 = st.columns([1.25, 1.0, 1.0])
        observation_years = span_col1.number_input(
            "价格观察期跨度（年）",
            min_value=1,
            max_value=20,
            value=2,
            step=1,
            key="optimization_observation_years",
        )
        buy_years = span_col2.number_input(
            "买入期跨度（年）",
            min_value=1,
            max_value=20,
            value=1,
            step=1,
            key="optimization_buy_years",
        )
        trade_years = span_col3.number_input(
            "交易期跨度（年）",
            min_value=1,
            max_value=20,
            value=1,
            step=1,
            key="optimization_trade_years",
        )
        x_mode, x_fixed, x_start, x_end, x_step = _optimization_value_control(
            "回撤触发 x%",
            "optimization_x",
            5.0,
            100.0,
            30.0,
            20.0,
            100.0,
            5.0,
        )
        take_mode, take_fixed, take_start, take_end, take_step = _optimization_value_control(
            "止盈 y1%",
            "optimization_take_profit",
            5.0,
            100.0,
            60.0,
            20.0,
            100.0,
            5.0,
        )
        stop_mode = st.radio(
            "止损 y2%",
            options=["固定当前设置", "范围寻优"],
            horizontal=True,
            key="optimization_stop_mode",
        )
        include_no_stop = True
        stop_start = 10.0
        stop_end = 30.0
        stop_step = 5.0
        if stop_mode == "范围寻优":
            include_no_stop = st.checkbox(
                "包含不启用止损",
                value=True,
                key="optimization_stop_include_none",
            )
            stop_col1, stop_col2, stop_col3 = st.columns(3)
            stop_start = stop_col1.number_input(
                "止损起点%",
                min_value=5.0,
                max_value=80.0,
                value=10.0,
                step=5.0,
                key="optimization_stop_start",
            )
            stop_end = stop_col2.number_input(
                "止损终点%",
                min_value=5.0,
                max_value=80.0,
                value=30.0,
                step=5.0,
                key="optimization_stop_end",
            )
            stop_step = stop_col3.number_input(
                "止损步长%",
                min_value=0.1,
                value=5.0,
                step=1.0,
                key="optimization_stop_step",
            )
        liquidity_mode, liquidity_start, liquidity_end, liquidity_step = _range_control(
            "成交额阈值（万元）",
            "optimization_liquidity",
            0.0,
            100_000.0,
            1000.0,
            5000.0,
            1000.0,
        )
        buy_ma_mode = st.radio(
            "均线确认",
            options=["固定当前值", "组合寻优"],
            horizontal=True,
            key="optimization_buy_ma_mode",
        )
        if buy_ma_mode == "固定当前值":
            buy_ma_fixed_value = st.selectbox(
                "均线确认固定值",
                options=BUY_MA_OPTIONS,
                key="optimization_buy_ma_fixed",
            )
            buy_ma_values = []
        else:
            buy_ma_fixed_value = "关闭"
            buy_ma_values = st.multiselect(
                "均线确认组合",
                options=BUY_MA_OPTIONS,
                default=BUY_MA_OPTIONS,
                key="optimization_buy_ma_values",
            )
        st.caption("当前基准设置")
        base_use_stop = st.checkbox(
            "启用止损 y2%",
            value=False,
            key="optimization_base_use_stop",
        )
        base_stop_loss_pct = (
            st.slider(
                "止损 y2%",
                5.0,
                80.0,
                20.0,
                5.0,
                key="optimization_base_stop_loss_pct",
            )
            if base_use_stop
            else None
        )
        base_use_sell_confirmation = st.checkbox(
            "启用止盈后卖出确认",
            value=False,
            key="optimization_base_use_sell_confirmation",
        )
        base_sell_confirmation_ma_window = 10
        base_sell_confirmation_pullback_pct = 10.0
        if base_use_sell_confirmation:
            sell_col1, sell_col2 = st.columns(2)
            base_sell_confirmation_ma_window = int(
                sell_col1.number_input(
                    "卖出确认MA天数",
                    min_value=1,
                    value=10,
                    step=1,
                    key="optimization_base_sell_confirmation_ma_window",
                )
            )
            base_sell_confirmation_pullback_pct = float(
                sell_col2.number_input(
                    "卖出确认回落比例%",
                    min_value=0.1,
                    max_value=100.0,
                    value=10.0,
                    step=1.0,
                    key="optimization_base_sell_confirmation_pullback_pct",
                )
            )
        base_liquidity_amount_wan = st.number_input(
            "近60日平均成交额阈值（万元）",
            min_value=0.0,
            value=3000.0,
            step=500.0,
            key="optimization_base_liquidity_amount_wan",
        )
        top_n = st.number_input("Top N", min_value=1, max_value=100, value=20, step=1)
        st.caption(f"单次最多运行 {MAX_SWEEP_COMBINATIONS} 组组合。")
    return {
        "optimization_grid": True,
        "base_use_stop": base_use_stop,
        "base_stop_loss_pct": base_stop_loss_pct,
        "base_use_sell_confirmation": base_use_sell_confirmation,
        "base_sell_confirmation_ma_window": base_sell_confirmation_ma_window,
        "base_sell_confirmation_pullback_pct": base_sell_confirmation_pullback_pct,
        "base_liquidity_amount_wan": float(base_liquidity_amount_wan),
        "rolling_start": _date_value(rolling_start),
        "rolling_end": _date_value(rolling_end),
        "observation_years": int(observation_years),
        "buy_years": int(buy_years),
        "trade_years": int(trade_years),
        "x_mode": x_mode,
        "x_fixed_value": x_fixed,
        "x_start": x_start,
        "x_end": x_end,
        "x_step": x_step,
        "take_profit_mode": take_mode,
        "take_profit_fixed_value": take_fixed,
        "take_profit_start": take_start,
        "take_profit_end": take_end,
        "take_profit_step": take_step,
        "stop_loss_mode": stop_mode,
        "stop_loss_include_none": include_no_stop,
        "stop_loss_start": stop_start,
        "stop_loss_end": stop_end,
        "stop_loss_step": stop_step,
        "liquidity_mode": liquidity_mode,
        "liquidity_start": liquidity_start,
        "liquidity_end": liquidity_end,
        "liquidity_step": liquidity_step,
        "buy_ma_mode": buy_ma_mode,
        "buy_ma_fixed_value": buy_ma_fixed_value,
        "buy_ma_values": buy_ma_values,
        "top_n": int(top_n),
    }


def _optimization_value_control(
    label: str,
    key_prefix: str,
    min_value: float,
    max_value: float,
    fixed_default: float,
    default_start: float,
    default_end: float,
    default_step: float,
) -> tuple[str, float, float, float, float]:
    mode = st.radio(
        label,
        options=["固定当前值", "范围寻优"],
        horizontal=True,
        key=f"{key_prefix}_mode",
    )
    fixed_value = fixed_default
    start = default_start
    end = default_end
    step = default_step
    if mode == "固定当前值":
        fixed_value = st.slider(
            f"{label}固定值",
            min_value,
            max_value,
            fixed_default,
            default_step,
            key=f"{key_prefix}_fixed",
        )
    else:
        col1, col2, col3 = st.columns(3)
        start = col1.number_input(
            f"{label}起点",
            min_value=min_value,
            max_value=max_value,
            value=default_start,
            step=default_step,
            key=f"{key_prefix}_start",
        )
        end = col2.number_input(
            f"{label}终点",
            min_value=min_value,
            max_value=max_value,
            value=default_end,
            step=default_step,
            key=f"{key_prefix}_end",
        )
        step = col3.number_input(
            f"{label}步长",
            min_value=0.1,
            value=default_step,
            step=default_step,
            key=f"{key_prefix}_step",
        )
    return mode, float(fixed_value), float(start), float(end), float(step)


def _range_control(
    label: str,
    key_prefix: str,
    min_value: float,
    max_value: float,
    default_start: float,
    default_end: float,
    default_step: float,
) -> tuple[str, float, float, float]:
    mode = st.radio(
        label,
        options=["固定当前值", "范围寻优"],
        horizontal=True,
        key=f"{key_prefix}_mode",
    )
    start = default_start
    end = default_end
    step = default_step
    if mode == "范围寻优":
        col1, col2, col3 = st.columns(3)
        start = col1.number_input(
            f"{label}起点",
            min_value=min_value,
            max_value=max_value,
            value=default_start,
            step=default_step,
            key=f"{key_prefix}_start",
        )
        end = col2.number_input(
            f"{label}终点",
            min_value=min_value,
            max_value=max_value,
            value=default_end,
            step=default_step,
            key=f"{key_prefix}_end",
        )
        step = col3.number_input(
            f"{label}步长",
            min_value=0.1,
            value=default_step,
            step=default_step,
            key=f"{key_prefix}_step",
        )
    return mode, float(start), float(end), float(step)


def _build_optimization_params(
    base_params: BacktestParams,
    sweep_inputs: Dict[str, Any],
) -> list[BacktestParams]:
    x_values = []
    if sweep_inputs.get("x_mode") == "范围寻优":
        x_values = build_range_values(
            float(sweep_inputs.get("x_start") or 0),
            float(sweep_inputs.get("x_end") or 0),
            float(sweep_inputs.get("x_step") or 0),
            "回撤触发 x%",
            min_value=0,
        )
    take_profit_values = []
    if sweep_inputs.get("take_profit_mode") == "范围寻优":
        take_profit_values = build_range_values(
            float(sweep_inputs.get("take_profit_start") or 0),
            float(sweep_inputs.get("take_profit_end") or 0),
            float(sweep_inputs.get("take_profit_step") or 0),
            "止盈 y1%",
            min_value=0,
        )
    stop_loss_values = []
    if sweep_inputs.get("stop_loss_mode") == "范围寻优":
        stop_loss_values = build_range_values(
            float(sweep_inputs.get("stop_loss_start") or 0),
            float(sweep_inputs.get("stop_loss_end") or 0),
            float(sweep_inputs.get("stop_loss_step") or 0),
            "止损 y2%",
            min_value=0,
        )
        if sweep_inputs.get("stop_loss_include_none"):
            stop_loss_values = [None, *stop_loss_values]
    liquidity_values = []
    if sweep_inputs.get("liquidity_mode") == "范围寻优":
        liquidity_values_wan = build_range_values(
            float(sweep_inputs.get("liquidity_start") or 0),
            float(sweep_inputs.get("liquidity_end") or 0),
            float(sweep_inputs.get("liquidity_step") or 0),
            "成交额阈值",
            min_value=0,
        )
        liquidity_values = [value * 10_000 for value in liquidity_values_wan]
    buy_ma_values = []
    if sweep_inputs.get("buy_ma_mode") == "组合寻优":
        buy_ma_values = [
            _ma_label_to_window(label)
            for label in (sweep_inputs.get("buy_ma_values") or [])
        ]
    date_scenarios = build_rolling_date_scenarios(
        str(sweep_inputs.get("rolling_start") or base_params.observation_start),
        str(sweep_inputs.get("rolling_end") or base_params.observation_end),
        int(sweep_inputs.get("observation_years") or 1),
        int(sweep_inputs.get("buy_years") or 1),
        int(sweep_inputs.get("trade_years") or 1),
    )
    return build_parameter_grid(
        base_params,
        x_values=x_values,
        take_profit_values=take_profit_values,
        stop_loss_values=stop_loss_values,
        liquidity_amount_yuan_values=liquidity_values,
        buy_ma_window_values=buy_ma_values,
        date_scenarios=date_scenarios,
        max_combinations=MAX_SWEEP_COMBINATIONS,
    )


def render_sweep_results() -> None:
    summary = st.session_state.get("sweep_summary")
    results = st.session_state.get("sweep_results") or {}
    params_by_id = st.session_state.get("sweep_params") or {}
    if summary is None or summary.empty:
        st.info("暂无寻优结果。")
        return

    st.subheader("自动寻优排行")
    annual_tab, capital_tab, all_tab = st.tabs(["按年化收益", "按最大资金收益", "全部组合"])
    with annual_tab:
        st.dataframe(
            _format_sweep_summary(
                st.session_state.get("optimization_summary_by_annual", pd.DataFrame())
            ),
            use_container_width=True,
            hide_index=True,
        )
    with capital_tab:
        st.dataframe(
            _format_sweep_summary(
                st.session_state.get("optimization_summary_by_capital", pd.DataFrame())
            ),
            use_container_width=True,
            hide_index=True,
        )
    with all_tab:
        st.dataframe(_format_sweep_summary(summary), use_container_width=True, hide_index=True)

    run_options = [
        (int(row["run_id"]), _sweep_option_label(row))
        for row in summary.to_dict("records")
    ]
    selected_id = st.selectbox(
        "查看参数组合明细",
        options=[item[0] for item in run_options],
        format_func=lambda value: dict(run_options).get(value, f"#{value}"),
        key="selected_sweep_id",
    )
    selected_result = results.get(int(selected_id))
    selected_params = params_by_id.get(int(selected_id))
    if selected_result is None or selected_params is None:
        st.warning("未找到所选参数组合的明细。")
        return

    st.subheader("所选组合明细")
    _render_sweep_index_comparison(selected_result, selected_params)
    render_results(
        selected_result,
        None,
        selected_params,
        sweep_summary=summary,
        sweep_results=results,
        sweep_params=params_by_id,
    )


def _render_sweep_index_comparison(result, params: BacktestParams) -> None:
    strategy_annual = float(result.metrics.get("annualized_return", 0.0))
    try:
        report = benchmark_report(params.buy_start, params.trade_end, strategy_annual)
    except Exception:
        return
    if report.empty:
        return
    st.caption(
        f"年化收益 vs 指数年化涨幅（{_display_date(params.buy_start)} 至 {_display_date(params.trade_end)}）"
    )
    comp_rows = []
    for _, row in report.iterrows():
        idx_annual = float(row["年化涨幅"])
        diff = strategy_annual - idx_annual
        comp_rows.append(
            {
                "指数": str(row["基准"]),
                "指数年化": _pct(idx_annual),
                "策略年化": _pct(strategy_annual),
                "差额": _pct(diff),
                "跑赢": "是" if diff > 0 else "否",
            }
        )
    st.dataframe(
        pd.DataFrame(comp_rows),
        use_container_width=True,
        hide_index=True,
    )


def _format_sweep_summary(summary: pd.DataFrame) -> pd.DataFrame:
    if summary is None or summary.empty:
        return pd.DataFrame()
    display = summary.copy()
    labels = {
        "run_id": "序号",
        "观察期开始": "观察期开始",
        "观察期结束": "观察期结束",
        "买入期开始": "买入期开始",
        "买入期结束": "买入期结束",
        "交易截止日": "交易截止日",
        "x_pct": "x%",
        "take_profit_pct": "止盈%",
        "stop_loss_pct": "止损%",
        "liquidity_amount_yuan": "成交额阈值",
        "buy_ma_window": "均线确认",
        "use_sell_confirmation": "卖出确认",
        "sell_confirmation_ma_window": "卖出确认MA",
        "sell_confirmation_pullback_pct": "卖出回落%",
        "trade_count": "交易数",
        "total_pnl": "总净收益",
        "max_capital_used": "最大资金占用",
        "max_capital_return": "最大资金收益率",
        "annualized_return": "账户年化收益率",
        "win_rate": "胜率",
        "profit_loss_ratio": "盈亏比",
        "max_drawdown": "最大回撤",
    }
    keep = [column for column in labels if column in display.columns]
    display = display[keep].rename(columns=labels)
    for column in ["观察期开始", "观察期结束", "买入期开始", "买入期结束", "交易截止日"]:
        if column in display.columns:
            display[column] = display[column].map(lambda value: _display_date(value) if value else "")
    for column in ["x%", "止盈%"]:
        if column in display.columns:
            display[column] = display[column].map(lambda value: "" if pd.isna(value) else f"{float(value):.1f}")
    if "止损%" in display.columns:
        display["止损%"] = display["止损%"].map(
            lambda value: "无" if value is None or pd.isna(value) else f"{float(value):.1f}"
        )
    if "成交额阈值" in display.columns:
        display["成交额阈值"] = display["成交额阈值"].map(
            lambda value: "" if pd.isna(value) else f"{float(value) / 10_000:,.0f}万"
        )
    if "均线确认" in display.columns:
        display["均线确认"] = display["均线确认"].map(_ma_window_label)
    if "卖出确认" in display.columns:
        display["卖出确认"] = display["卖出确认"].map(
            lambda value: "开启" if bool(value) else "关闭"
        )
    if "卖出确认MA" in display.columns:
        display["卖出确认MA"] = display["卖出确认MA"].map(
            lambda value: "" if pd.isna(value) else f"MA{int(value)}"
        )
    if "卖出回落%" in display.columns:
        display["卖出回落%"] = display["卖出回落%"].map(
            lambda value: "" if pd.isna(value) else f"{float(value):.1f}"
        )
    for column in ["交易数"]:
        if column in display.columns:
            display[column] = display[column].map(lambda value: f"{float(value):.0f}")
    for column in ["总净收益", "最大资金占用"]:
        if column in display.columns:
            display[column] = display[column].map(_money)
    for column in ["最大资金收益率", "账户年化收益率", "胜率", "最大回撤"]:
        if column in display.columns:
            display[column] = display[column].map(_pct)
    if "盈亏比" in display.columns:
        display["盈亏比"] = display["盈亏比"].map(
            lambda value: "" if pd.isna(value) else f"{float(value):.2f}"
        )
    return display


def _sweep_option_label(row: Dict[str, Any]) -> str:
    stop_loss = row.get("stop_loss_pct")
    stop_text = "无" if stop_loss is None or pd.isna(stop_loss) else f"{float(stop_loss):.1f}%"
    ma_text = _ma_window_label(row.get("buy_ma_window"))
    sell_confirmation_text = "开启" if bool(row.get("use_sell_confirmation")) else "关闭"
    return (
        f"#{int(row['run_id'])} · "
        f"x={float(row.get('x_pct', 0)):.1f}% · "
        f"均线={ma_text} · "
        f"卖出确认={sell_confirmation_text} · "
        f"止盈={float(row.get('take_profit_pct', 0)):.1f}% · "
        f"止损={stop_text} · "
        f"年化={_pct(float(row.get('annualized_return') or 0))} · "
        f"最大资金={_pct(float(row.get('max_capital_return') or 0))}"
    )


def render_filter_controls() -> QualityThresholds:
    with st.expander("质量成长筛选", expanded=False):
        use_min_roe, min_roe = _quality_threshold_control(
            st,
            "最低 ROE%",
            "quality_min_roe",
            value=1.0,
            step=1.0,
        )
        use_min_revenue_yoy, min_revenue_yoy = _quality_threshold_control(
            st,
            "最低营收同比%",
            "quality_min_revenue_yoy",
            value=-20.0,
            step=5.0,
        )
        use_min_profit_yoy, min_profit_yoy = _quality_threshold_control(
            st,
            "最低利润同比%",
            "quality_min_profit_yoy",
            value=-30.0,
            step=5.0,
        )
        use_max_debt, max_debt = _quality_threshold_control(
            st,
            "最高资产负债率%",
            "quality_max_debt",
            value=80.0,
            step=5.0,
        )
        use_min_ocf, min_ocf = _quality_threshold_control(
            st,
            "最低现金流/利润",
            "quality_min_ocf",
            value=-0.3,
            step=0.1,
        )
        col6, col7 = st.columns(2)
        require_fin = col6.checkbox("必须有已公告财务数据", value=True)
        exclude_loss = col7.checkbox(
            "剔除亏损公司",
            value=True,
            help="优先按归母净利润判断；缺少利润表时使用 EPS 兜底。",
        )
    return QualityThresholds(
        min_roe=min_roe,
        min_revenue_yoy=min_revenue_yoy,
        min_profit_yoy=min_profit_yoy,
        max_debt_to_assets=max_debt,
        min_ocf_to_profit=min_ocf,
        use_min_roe=use_min_roe,
        use_min_revenue_yoy=use_min_revenue_yoy,
        use_min_profit_yoy=use_min_profit_yoy,
        use_max_debt_to_assets=use_max_debt,
        use_min_ocf_to_profit=use_min_ocf,
        exclude_loss_companies=exclude_loss,
        require_financial_snapshot=require_fin,
    )


def _quality_threshold_control(
    container,
    label: str,
    key_prefix: str,
    *,
    value: float,
    step: float,
) -> tuple[bool, float]:
    check_col, value_col = container.columns([0.58, 0.42])
    enabled = check_col.checkbox(label, value=True, key=f"{key_prefix}_enabled")
    threshold = value_col.number_input(
        f"{label}阈值",
        value=value,
        step=step,
        key=f"{key_prefix}_value",
        disabled=not enabled,
        label_visibility="collapsed",
    )
    return bool(enabled), float(threshold)


def render_results(
    result,
    decomposition: Dict | None,
    params: BacktestParams | None,
    sweep_summary: pd.DataFrame | None = None,
    sweep_results: Dict[int, Any] | None = None,
    sweep_params: Dict[int, BacktestParams] | None = None,
) -> None:
    metrics = result.metrics
    primary_cols = st.columns(5)
    primary_cols[0].metric("总净收益", _money(metrics.get("total_pnl", 0.0)))
    primary_cols[1].metric("最大资金占用", _money(metrics.get("max_capital_used", 0.0)))
    primary_cols[2].metric(
        "最大资金收益率",
        _pct(metrics.get("max_capital_return", 0.0)),
    )
    primary_cols[3].metric("账户年化收益率", _pct(metrics.get("annualized_return", 0.0)))
    primary_cols[4].metric("交易数", f"{metrics.get('trade_count', 0.0):.0f}")

    secondary_cols = st.columns(5)
    secondary_cols[0].metric("累计买入金额", _money(metrics.get("total_buy_cost", 0.0)))
    secondary_cols[1].metric("交易费用合计", _money(metrics.get("total_fee", 0.0)))
    secondary_cols[2].metric("未平仓数量", f"{metrics.get('open_count', 0.0):.0f}")
    secondary_cols[3].metric("胜率", _pct(metrics.get("win_rate", 0.0)))
    secondary_cols[4].metric("盈亏比", f"{metrics.get('profit_loss_ratio', 0.0):.2f}")
    st.caption(
        "总净收益包含已卖出交易和未平仓持仓的盯市收益；"
        "交易费用包含佣金、印花税和过户费；滑点已经体现在买入价和卖出/盯市价中。"
    )

    result_tabs = st.tabs(["信号漏斗", "基准对比", "策略拆解", "交易明细", "复盘分析", "指数走势", "导出"])
    with result_tabs[0]:
        st.subheader("信号漏斗")
        if getattr(result, "layer", "") == "cycle":
            st.caption("循环交易：资格阶段及以前按股票数统计；触发及以后按循环信号尝试/成交次数统计，后续数量可能大于股票数。")
        if not bool((getattr(result, "methodology", {}) or {}).get("historical_name_complete", False)):
            st.warning("历史名称未同步，ST 筛选将使用当前名称，长期回测存在前视偏差。")
        funnel = result.funnel.copy()
        if "阶段通过率" in funnel.columns:
            funnel["阶段通过率"] = funnel["阶段通过率"].map(_pct)
        funnel = rename_columns(funnel, FUNNEL_COLUMN_LABELS)
        st.dataframe(funnel, use_container_width=True, hide_index=True)
        if not result.logs.empty:
            st.subheader("剔除日志")
            st.dataframe(
                rename_columns(result.logs, LOG_COLUMN_LABELS),
                use_container_width=True,
                hide_index=True,
            )
    with result_tabs[1]:
        render_benchmark_comparison(result, params)
    with result_tabs[2]:
        render_decomposition(decomposition)
    with result_tabs[3]:
        render_trades(result)
    with result_tabs[4]:
        render_analysis(result)
    with result_tabs[5]:
        render_index_trend(params)
    with result_tabs[6]:
        render_exports(
            result,
            decomposition,
            params,
            sweep_summary=sweep_summary,
            sweep_results=sweep_results,
            sweep_params=sweep_params,
        )


def render_benchmark_comparison(result, params: BacktestParams | None) -> None:
    st.subheader("基准对比")
    if params is None:
        st.info("重新运行一次回测后，可以按本次参数自动生成基准对比。")
        return

    strategy_return = float(result.metrics.get("max_capital_return", 0.0))
    strategy_annual = float(result.metrics.get("annualized_return", 0.0))
    col1, col2, col3 = st.columns(3)
    col1.metric("策略区间收益率", _pct(strategy_return))
    col2.metric("策略年化收益率", _pct(strategy_annual))
    col3.metric(
        "对比区间",
        f"{_display_date(params.buy_start)} 至 {_display_date(params.trade_end)}",
    )
    st.caption(
        "基准对比使用买入期开始至交易截止日；指数起点取开始日后第一个有行情的交易日，"
        "终点取截止日前最后一个有行情的交易日。"
    )

    try:
        report = benchmark_report(params.buy_start, params.trade_end, strategy_return)
    except Exception as exc:
        st.warning(f"读取指数行情失败：{exc}")
        report = pd.DataFrame()
    if report.empty:
        st.info("本地还没有可用指数行情。请到“数据管理”页点击“同步指数行情”。")
    else:
        st.dataframe(
            _format_benchmark_display(report),
            use_container_width=True,
            hide_index=True,
        )

    with st.expander("手工基准（例如同花顺全A）", expanded=False):
        manual_name = st.text_input("基准名称", value="同花顺全A")
        point_col1, point_col2 = st.columns(2)
        start_point = point_col1.number_input("起始点位", min_value=0.0, value=0.0)
        end_point = point_col2.number_input("结束点位", min_value=0.0, value=0.0)
        if start_point > 0 and end_point > 0:
            manual_return = end_point / start_point - 1
            manual_annual = annualized_return(
                manual_return, params.buy_start, params.trade_end
            )
            manual_excess = strategy_return - manual_return
            manual = pd.DataFrame(
                [
                    {
                        "基准": manual_name,
                        "起始日期": _display_date(params.buy_start),
                        "起始点位": start_point,
                        "结束日期": _display_date(params.trade_end),
                        "结束点位": end_point,
                        "区间涨幅": manual_return,
                        "年化涨幅": manual_annual,
                        "策略区间收益": strategy_return,
                        "超额收益": manual_excess,
                        "是否跑赢": "是" if manual_excess > 0 else "否",
                    }
                ]
            )
            st.dataframe(
                _format_benchmark_display(manual),
                use_container_width=True,
                hide_index=True,
            )


def render_decomposition(decomposition: Dict | None) -> None:
    if not decomposition:
        st.info("暂无策略拆解结果。")
        return
    rows = []
    for layer, item in decomposition.items():
        row = {"层级": item.layer_label}
        row.update(metrics_to_chinese(item.metrics))
        rows.append(row)
    df = pd.DataFrame(rows)
    desired_columns = [
        "层级",
        "交易数",
        "总净收益",
        "最大资金占用",
        "最大资金收益率",
        "资金加权收益率",
        "等权单笔收益率",
        "胜率",
        "最大回撤",
    ]
    display = df[[column for column in desired_columns if column in df.columns]].copy()
    for column in ["最大资金收益率", "资金加权收益率", "等权单笔收益率", "胜率", "最大回撤"]:
        if column in display.columns:
            display[column] = display[column].map(_pct)
    for column in ["总净收益", "最大资金占用"]:
        if column in display.columns:
            display[column] = display[column].map(_money)
    st.dataframe(display, use_container_width=True, hide_index=True)


def render_trades(result) -> None:
    if result.trades.empty:
        st.warning("没有符合条件的交易。")
        return
    st.dataframe(
        _format_trade_display(result.trades),
        use_container_width=True,
        hide_index=True,
    )


def render_analysis(result) -> None:
    trades = result.trades
    if trades.empty:
        st.info("暂无交易可分析。")
        return
    col1, col2 = st.columns(2)
    industry = (
        trades.groupby("industry", dropna=False)
        .agg(交易数=("ts_code", "count"), 平均收益=("net_return", "mean"), 净收益=("net_pnl", "sum"))
        .reset_index()
        .rename(columns={"industry": "行业"})
        .sort_values("净收益", ascending=False)
    )
    industry["平均收益"] = industry["平均收益"].map(_pct)
    industry["净收益"] = industry["净收益"].map(_money)
    col1.subheader("行业统计")
    col1.dataframe(industry, use_container_width=True, hide_index=True)

    winners = trades.sort_values("net_pnl", ascending=False).head(10)
    losers = trades.sort_values("net_pnl", ascending=True).head(10)
    col2.subheader("典型赢家")
    col2.dataframe(
        _format_trade_display(
            winners[["ts_code", "name", "net_return", "net_pnl", "exit_reason"]]
        ),
        hide_index=True,
    )
    st.subheader("典型输家")
    st.dataframe(
        _format_trade_display(
            losers[["ts_code", "name", "net_return", "net_pnl", "exit_reason"]]
        ),
        hide_index=True,
    )


_MONTH_LABEL_EXPR = (
    "replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace("
    "replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace("
    "datum.label, "
    "'January','1月'),'February','2月'),'March','3月'),'April','4月'),"
    "'May','5月'),'June','6月'),'July','7月'),'August','8月'),"
    "'September','9月'),'October','10月'),'November','11月'),'December','12月'"
    "), "
    "'Jan','1月'),'Feb','2月'),'Mar','3月'),'Apr','4月'),"
    "'May','5月'),'Jun','6月'),'Jul','7月'),'Aug','8月'),"
    "'Sep','9月'),'Oct','10月'),'Nov','11月'),'Dec','12月'"
    ")"
)


def _index_chart(df_index: pd.DataFrame, index_name: str) -> alt.Chart:
    df_long = df_index.reset_index().melt(
        id_vars="trade_date", var_name="指数", value_name="收盘价"
    )
    df_long = df_long.dropna(subset=["收盘价"])
    return (
        alt.Chart(df_long)
        .mark_line()
        .encode(
            alt.X(
                "trade_date:T",
                axis=alt.Axis(title=None, labelExpr=_MONTH_LABEL_EXPR),
            ),
            alt.Y(
                "收盘价:Q",
                scale=alt.Scale(zero=True),
                axis=alt.Axis(title="收盘点位"),
            ),
        )
        .properties(height=280)
        .interactive(bind_y=False)
    )


def render_index_trend(params: BacktestParams | None) -> None:
    st.subheader("指数走势")
    if params is None:
        st.info("重新运行一次回测后，可以查看指数走势。")
        return
    start = params.observation_start
    end = params.trade_end
    st.caption(
        f"观察期起始 {_display_date(start)} 至交易截止 {_display_date(end)}，使用真实历史收盘点位"
    )
    try:
        df = index_daily_prices(start, end, normalize=False)
    except Exception as exc:
        st.warning(f"读取指数行情失败：{exc}")
        return
    if df.empty:
        st.info("本地还没有可用指数行情。请到“数据管理”页点击“同步指数行情”。")
        return

    index_names = list(df.columns)
    for i in range(0, len(index_names), 2):
        col1, col2 = st.columns(2)
        name_a = index_names[i]
        chart_df_a = df[[name_a]].dropna()
        col1.caption(name_a)
        col1.altair_chart(_index_chart(chart_df_a, name_a), use_container_width=True)
        if i + 1 < len(index_names):
            name_b = index_names[i + 1]
            chart_df_b = df[[name_b]].dropna()
            col2.caption(name_b)
            col2.altair_chart(_index_chart(chart_df_b, name_b), use_container_width=True)


def render_exports(
    result,
    decomposition: Dict | None,
    params: BacktestParams | None,
    sweep_summary: pd.DataFrame | None = None,
    sweep_results: Dict[int, Any] | None = None,
    sweep_params: Dict[int, BacktestParams] | None = None,
) -> None:
    col1, col2 = st.columns(2)
    col1.download_button(
        "下载交易明细 CSV",
        data=dataframe_to_csv_bytes(rename_columns(result.trades, TRADE_COLUMN_LABELS)),
        file_name="交易明细.csv",
        mime="text/csv",
        use_container_width=True,
    )
    col2.download_button(
        "下载Excel报告",
        data=(
            build_sweep_excel_report(
                sweep_summary,
                result,
                params,
                all_results=sweep_results,
                params_by_id=sweep_params,
            )
            if sweep_summary is not None
            else build_excel_report(result, decomposition, params)
        ),
        file_name="回测报告.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True,
    )


def render_index_page() -> None:
    st.subheader("指数行情一览")
    col1, col2 = st.columns(2)
    today = date.today()
    default_start = date(2020, 1, 1)
    index_start = _date_input(col1, "起始日期", default_start, key="index_view_start")
    index_end = _date_input(col2, "结束日期", today, key="index_view_end")
    start = _date_value(index_start)
    end = _date_value(index_end)

    try:
        df = index_daily_prices(start, end, normalize=False)
    except Exception as exc:
        st.warning(f"读取指数行情失败：{exc}")
        return
    if df.empty:
        st.info("本地还没有可用指数行情。请到“数据管理”页点击“同步指数行情”。")
        return

    index_names = list(df.columns)
    for i in range(0, len(index_names), 2):
        col1, col2 = st.columns(2)
        name_a = index_names[i]
        chart_df_a = df[[name_a]].dropna()
        col1.caption(name_a)
        col1.altair_chart(_index_chart(chart_df_a, name_a), use_container_width=True)
        if i + 1 < len(index_names):
            name_b = index_names[i + 1]
            chart_df_b = df[[name_b]].dropna()
            col2.caption(name_b)
            col2.altair_chart(_index_chart(chart_df_b, name_b), use_container_width=True)


def render_data_page() -> None:
    st.subheader("本地数据状态")
    try:
        status_report = annual_data_status_report()
        _render_stock_basic_status(status_report["stock_basic"])
        _render_namechange_status(status_report.get("namechange", {}))
        details = status_report["details"]
        if details.empty:
            st.info("还没有足够的本地时间序列数据生成年度下载状态矩阵。请先同步交易日历、日线或财务数据。")
        else:
            st.caption("基础信息单独展示；下表仅统计按年份评估的时间型数据。日线数据和每日指标按开市日覆盖显示。")
            display_matrix, status_matrix = _annual_status_matrices(details)
            st.dataframe(
                _style_annual_status_matrix(display_matrix, status_matrix),
                use_container_width=True,
                hide_index=True,
            )
    except Exception as exc:
        st.warning(f"读取数据库状态失败：{exc}")

    st.subheader("同步 Tushare 数据")
    st.info("第一次建议先同步 1-2 年数据测试，例如 2023-01-01 到 2024-12-31；确认能跑通后再补齐 2010 年至今。")
    col1, col2 = st.columns(2)
    year_start = date(date.today().year, 1, 1)
    start_date = _date_input(col1, "同步开始日期", year_start, key="sync_start")
    end_date = _date_input(col2, "同步结束日期", year_start, key="sync_end")
    sync_start = _date_value(start_date)
    sync_end = _date_value(end_date)
    disclosure_query_days = _inclusive_date_count(sync_start, sync_end)
    estimated_disclosure_requests = disclosure_query_days * 2
    if not get_tushare_token():
        st.warning("请先在设置页保存 Tushare token。")

    pause_col1, pause_col2 = st.columns(2)
    if pause_col1.button("请求暂停同步", use_container_width=True):
        request_sync_pause()
        st.warning("已请求暂停。当前请求完成后会停住；点击“继续同步”后恢复。")
    if pause_col2.button("继续同步", use_container_width=True):
        clear_sync_pause()
        st.success("已继续同步。")
    if is_sync_paused():
        st.warning("同步暂停请求已生效。正在运行的任务会在当前接口请求结束后暂停。")

    st.caption("核心财务增量 = 财务指标 + 利润表 + 现金流量表；资产负债表仅在显式勾选时同步。")
    if disclosure_query_days > 30:
        st.warning(
            "本次 disclosure_date 查询区间较长，预计请求次数为："
            f"天数 × 2，即 {disclosure_query_days} 天 × 2 = {estimated_disclosure_requests}。"
            "系统将自动限速，耗时可能较长。"
        )
        if estimated_disclosure_requests > 180:
            st.info("预计请求次数超过 180，系统会慢速顺序执行，不并发请求。")
    include_balancesheet = st.checkbox("增量同步时同时包含资产负债表", value=False)
    confirm_large_incremental = st.checkbox("确认执行超过 1000 项的大型增量任务", value=False)

    c1, c2, c3, c4, c5 = st.columns(5)
    if c1.button("同步基础信息", use_container_width=True):
        _run_sync("基础信息", lambda: fetch_stock_basic())
    if c2.button("同步交易日历", use_container_width=True):
        _run_sync("交易日历", lambda: fetch_trade_cal(sync_start, sync_end))
    if c3.button("同步历史名称", use_container_width=True):
        _run_sync("历史名称", lambda: fetch_stock_namechanges(sync_start, sync_end))
    if c4.button("同步日线数据", use_container_width=True):
        _run_daily_sync(sync_start, sync_end)
    if c5.button("同步指数行情", use_container_width=True):
        _run_index_sync(sync_start, sync_end)

    st.warning(
        "历史财务全量补齐会按全市场股票逐个下载财务表，耗时很长，只适合初始化数据库或历史补全，"
        "不适合每日模拟盘更新。"
    )
    f1, f2 = st.columns(2)
    if f1.button("按披露日期增量同步核心财务", use_container_width=True):
        _run_financial_incremental_sync(
            sync_start,
            sync_end,
            include_balancesheet=include_balancesheet,
            confirm_large_task=confirm_large_incremental,
        )
    if f2.button("历史财务全量补齐", use_container_width=True):
        _run_financial_sync(
            sync_start,
            sync_end,
            label="历史财务全量补齐",
        )


    st.caption(
        "命令行同步：`.venv/bin/python scripts/sync_data.py --start 20100101 --end 20260515 --module all`"
    )


def render_settings_page() -> None:
    st.subheader("Tushare Token")
    current = get_tushare_token()
    if current:
        st.success("已保存 Tushare token。本地配置文件不会提交到代码仓库。")
    token = st.text_input("输入或更新 token", type="password")
    if st.button("保存 Token"):
        if token.strip():
            save_tushare_token(token)
            st.success("Token 已保存到本地配置。")
        else:
            st.warning("请输入 token。")


def _run_sync(label: str, func) -> None:
    try:
        with st.spinner(f"正在同步{label}..."):
            result = func()
        st.success(f"{label}同步完成：{result}")
    except Exception as exc:
        st.error(f"{label}同步失败：{exc}")


def _run_daily_sync(start_date: str, end_date: str) -> None:
    clear_sync_pause()
    progress_bar = st.progress(0.0, text="准备同步日线数据...")
    status = st.empty()
    metric_cols = st.columns(7)
    completed_metric = metric_cols[0].empty()
    active_metric = metric_cols[1].empty()
    elapsed_metric = metric_cols[2].empty()
    remaining_metric = metric_cols[3].empty()
    rows_metric = metric_cols[4].empty()
    skipped_metric = metric_cols[5].empty()
    failed_metric = metric_cols[6].empty()
    eta_clock = SyncEtaClock()
    last_render_at = 0.0

    def render_progress(event: Dict[str, Any], force: bool = False) -> None:
        nonlocal last_render_at
        now = monotonic()
        if not force and event.get("phase") not in {"prepare", "aggregate", "done"}:
            if now - last_render_at < 0.25:
                return
        last_render_at = now

        counts = progress_counts(event, ("skipped_prices", "skipped_daily_basic"))
        total = counts["total"]
        completed = counts["completed"]
        active_total = counts["active_total"]
        active_completed = counts["active_completed"]
        progress_value = completed / total if total else 0.0
        progress_value = min(max(progress_value, 0.0), 1.0)
        elapsed = eta_clock.elapsed(event, now)
        remaining = estimate_remaining(elapsed, active_completed, active_total)
        total_estimate = elapsed + remaining if remaining is not None else None
        phase_label = str(event.get("phase_label") or "同步中")
        phase_completed = event.get("phase_completed")
        phase_total = event.get("phase_total")
        phase_progress = (
            f"{phase_completed}/{phase_total}"
            if phase_completed is not None and phase_total is not None
            else f"{completed}/{total}" if total else "准备中"
        )
        current_item = event.get("item")
        current_text = f"；当前：{current_item}" if current_item else ""
        retry_text = ""
        if event.get("action") == "retry":
            retry_text = (
                f"；第 {event.get('retry_attempt')}/{event.get('retry_total')} 次重试"
                f"；等待 {_format_duration(event.get('retry_delay'))}"
            )
        if event.get("action") == "paused":
            retry_text = "；等待继续同步"

        progress_bar.progress(
            progress_value,
            text=(
                f"{phase_label} · 总进度 {completed}/{total or '?'} · "
                f"待补缺任务 {active_completed}/{active_total}"
            ),
        )
        status.info(
            f"{phase_label}：{phase_progress}{current_text}{retry_text}；"
            f"下载用时 {_format_duration(elapsed)}；"
            f"预计剩余 {_format_duration(remaining)}；"
            f"预计总耗时 {_format_duration(total_estimate)}"
        )
        completed_metric.metric("总进度", f"{completed}/{total or '?'}")
        active_metric.metric("待补缺任务", f"{active_completed}/{active_total}")
        elapsed_metric.metric("下载用时", _format_duration(elapsed))
        remaining_metric.metric("预计剩余", _format_duration(remaining))
        rows_metric.metric(
            "已写入行",
            f"日线 {int(event.get('prices') or 0)} / 指标 {int(event.get('daily_basic') or 0)}",
        )
        skipped_metric.metric(
            "已跳过",
            f"股票 {int(event.get('skipped_prices') or 0)} / 日期 {int(event.get('skipped_daily_basic') or 0)}",
        )
        failed_metric.metric("失败请求", int(event.get("failed_requests") or 0))

    try:
        result = fetch_daily_bundle(start_date, end_date, progress=render_progress)
        progress_bar.progress(1.0, text="日线数据同步完成")
        _render_sync_result_summary(
            "日线数据同步完成",
            result,
            remaining_total=result.get("remaining_total"),
            detail=(
                f"本轮新增写入 日线 {int(result.get('prices') or 0)} 行 / "
                f"指标 {int(result.get('daily_basic') or 0)} 行；"
                f"自动跳过 股票 {int(result.get('skipped_prices') or 0)} / "
                f"日期 {int(result.get('skipped_daily_basic') or 0)}"
            ),
        )
        if result.get("failed_requests"):
            st.warning(
                "本轮同步有部分请求连续重试后仍失败；已成功写入的数据保留，可稍后再次同步同一日期范围补齐。"
            )
            error_samples = result.get("error_samples") or []
            if error_samples:
                st.dataframe(
                    pd.DataFrame({"错误样例": error_samples}),
                    use_container_width=True,
                    hide_index=True,
                )
    except Exception as exc:
        st.error(f"日线数据同步失败：{exc}")


def _run_financial_sync(
    start_date: str,
    end_date: str,
    tables: tuple[str, ...] | None = None,
    label: str = "财务数据",
) -> None:
    clear_sync_pause()
    progress_bar = st.progress(0.0, text=f"准备同步{label}...")
    status = st.empty()
    metric_cols = st.columns(6)
    completed_metric = metric_cols[0].empty()
    active_metric = metric_cols[1].empty()
    elapsed_metric = metric_cols[2].empty()
    remaining_metric = metric_cols[3].empty()
    rows_metric = metric_cols[4].empty()
    failed_metric = metric_cols[5].empty()
    eta_clock = SyncEtaClock()
    last_render_at = 0.0

    def render_progress(event: Dict[str, Any]) -> None:
        nonlocal last_render_at
        now = monotonic()
        if event.get("action") not in {"skipped", "completed"} and now - last_render_at < 0.5:
            return
        last_render_at = now

        counts = progress_counts(event, ("skipped_items",))
        total = counts["total"]
        completed = counts["completed"]
        active_total = counts["active_total"]
        active_completed = counts["active_completed"]
        progress_value = completed / total if total else 0.0
        progress_value = min(max(progress_value, 0.0), 1.0)
        elapsed = eta_clock.elapsed(event, now)
        remaining = estimate_remaining(elapsed, active_completed, active_total)
        phase_label = str(event.get("phase_label") or "财务数据")
        current_item = event.get("item")
        current_text = f"；当前：{current_item}" if current_item else ""
        action_text = ""
        if event.get("action") == "retry":
            action_text = (
                f"；第 {event.get('retry_attempt')}/{event.get('retry_total')} 次重试"
                f"；等待 {_format_duration(event.get('retry_delay'))}"
            )
        if event.get("action") == "paused":
            action_text = "；等待继续同步"

        progress_bar.progress(
            progress_value,
            text=(
                f"{phase_label} · 总进度 {completed}/{total or '?'} · "
                f"待补缺任务 {active_completed}/{active_total}"
            ),
        )
        status.info(
            f"{phase_label}{current_text}{action_text}；"
            f"下载用时 {_format_duration(elapsed)}；"
            f"预计剩余 {_format_duration(remaining)}"
        )
        completed_metric.metric("总进度", f"{completed}/{total or '?'}")
        active_metric.metric("待补缺任务", f"{active_completed}/{active_total}")
        elapsed_metric.metric("下载用时", _format_duration(elapsed))
        remaining_metric.metric("预计剩余", _format_duration(remaining))
        rows_metric.metric(
            "已写入行",
            (
                f"指标 {int(event.get('fina_indicator') or 0)} / "
                f"利润 {int(event.get('income') or 0)} / "
                f"资产 {int(event.get('balancesheet') or 0)} / "
                f"现金流 {int(event.get('cashflow') or 0)}"
            ),
        )
        failed_metric.metric(
            "跳过/失败",
            f"{int(event.get('skipped_items') or 0)} / {int(event.get('failed_requests') or 0)}",
        )

    try:
        result = fetch_financials(start_date, end_date, progress=render_progress, tables=tables)
        progress_bar.progress(1.0, text=f"{label}同步完成")
        _render_sync_result_summary(
            f"{label}同步完成",
            result,
            remaining_total=result.get("remaining_total"),
            detail=(
                f"本轮新增写入 指标 {int(result.get('fina_indicator') or 0)} / "
                f"利润 {int(result.get('income') or 0)} / "
                f"资产 {int(result.get('balancesheet') or 0)} / "
                f"现金流 {int(result.get('cashflow') or 0)}；"
                f"自动跳过 {int(result.get('skipped_items') or 0)} 项"
            ),
        )
        if result.get("failed_requests"):
            st.warning(f"本轮{label}同步有部分请求失败；稍后再次同步同一日期范围会自动补失败项。")
            error_samples = result.get("error_samples") or []
            if error_samples:
                st.dataframe(
                    pd.DataFrame({"错误样例": error_samples}),
                    use_container_width=True,
                    hide_index=True,
                )
    except Exception as exc:
        st.error(f"{label}同步失败：{exc}")


def _run_financial_incremental_sync(
    start_date: str,
    end_date: str,
    include_balancesheet: bool = False,
    confirm_large_task: bool = False,
) -> None:
    progress_bar = st.progress(0.0, text="准备按披露日期同步核心财务...")
    status = st.empty()
    metric_cols = st.columns(6)
    disclosure_metric = metric_cols[0].empty()
    stock_metric = metric_cols[1].empty()
    task_metric = metric_cols[2].empty()
    success_metric = metric_cols[3].empty()
    skipped_metric = metric_cols[4].empty()
    failed_metric = metric_cols[5].empty()

    def render_progress(event: Dict[str, Any]) -> None:
        total = int(event.get("tasks_total") or event.get("total") or 0)
        completed = int(event.get("tasks_completed") or event.get("completed") or 0)
        progress_value = completed / total if total else 0.0
        progress_value = min(max(progress_value, 0.0), 1.0)
        phase = str(event.get("phase") or "sync")
        message = str(event.get("message") or "")
        item = event.get("item")
        item_text = f"；当前：{item}" if item else ""

        progress_bar.progress(
            progress_value,
            text=f"按披露日期增量同步核心财务 · {completed}/{total}",
        )
        status.info(
            f"{phase}{item_text}；{message}".rstrip("；")
        )
        disclosure_metric.metric("披露记录", int(event.get("disclosures") or 0))
        stock_metric.metric("去重股票", int(event.get("unique_stocks") or 0))
        task_metric.metric("待更新任务", total)
        success_metric.metric("已成功", int(event.get("tasks_success") or 0))
        skipped_metric.metric("已跳过", int(event.get("tasks_skipped") or 0))
        failed_metric.metric("失败", int(event.get("tasks_failed") or 0))

    try:
        ensure_app_dirs()
        import duckdb

        with duckdb.connect(str(DB_PATH)) as conn:
            result = sync_financial_incremental(
                conn,
                start_date=start_date,
                end_date=end_date,
                include_balancesheet=include_balancesheet,
                progress=render_progress,
                confirm_large_task=confirm_large_task,
            )
        render_progress(result)
        _render_financial_disclosure_debug(result)
        status_value = result.get("status")
        if status_value == "empty":
            st.info("该区间未查询到披露记录，请检查 disclosure_date 查询参数。")
        elif status_value in {"blocked_large_task", "blocked_full_market_like"}:
            st.error(str(result.get("message") or "增量同步已停止。"))
        elif status_value == "paused":
            st.warning("同步已暂停。")
        else:
            progress_bar.progress(1.0, text="按披露日期增量同步核心财务完成")
            _render_sync_result_summary(
                "按披露日期增量同步核心财务完成",
                result,
                detail=(
                    f"披露记录 {int(result.get('disclosures') or 0)}；"
                    f"去重股票 {int(result.get('unique_stocks') or 0)}；"
                    f"待更新任务 {int(result.get('tasks_total') or 0)}；"
                    f"成功 {int(result.get('tasks_success') or 0)} / "
                    f"跳过 {int(result.get('tasks_skipped') or 0)} / "
                    f"失败 {int(result.get('tasks_failed') or 0)}"
                ),
            )
    except Exception as exc:
        st.error(f"按披露日期增量同步核心财务失败：{exc}")


def _render_financial_disclosure_debug(result: Dict[str, Any]) -> None:
    debug = result.get("disclosure_debug")
    if not isinstance(debug, dict):
        return
    with st.expander("disclosure_date 调试输出", expanded=True):
        st.caption(
            f"查询日期区间：{debug.get('query_start_date') or result.get('start_date')} - "
            f"{debug.get('query_end_date') or result.get('end_date')}"
        )
        metric_cols = st.columns(4)
        metric_cols[0].metric("查询天数", int(debug.get("query_days") or 0))
        metric_cols[1].metric("总请求次数", int(debug.get("total_requests") or 0))
        metric_cols[2].metric("实际命中记录数", int(debug.get("raw_hit_records") or 0))
        metric_cols[3].metric("最终任务数", int(debug.get("final_tasks_total") or result.get("tasks_total") or 0))
        detail_cols = st.columns(4)
        detail_cols[0].metric("actual_date 请求次数", int(debug.get("actual_date_requests") or 0))
        detail_cols[1].metric("ann_date 请求次数", int(debug.get("ann_date_requests") or 0))
        detail_cols[2].metric("actual_date 查询命中", int(debug.get("actual_date_hits") or 0))
        detail_cols[3].metric("去重披露记录", int(debug.get("unique_disclosures") or 0))
        st.caption(f"ann_date 查询命中：{int(debug.get('ann_date_hits') or 0)}；缓存命中：{int(debug.get('cache_hits') or 0)}")

        fallback_periods = debug.get("fallback_report_periods") or []
        if fallback_periods:
            st.caption(f"兜底报告期：{', '.join(str(value) for value in fallback_periods)}")

        sample_records = debug.get("sample_records") or []
        if sample_records:
            st.caption("前20条披露记录")
            st.dataframe(
                pd.DataFrame(sample_records, columns=["ts_code", "end_date", "ann_date", "actual_date"]),
                use_container_width=True,
                hide_index=True,
            )


def _run_index_sync(start_date: str, end_date: str) -> None:
    try:
        with st.spinner("正在同步指数行情..."):
            result = fetch_index_prices(start_date, end_date)
        _render_sync_result_summary(
            "指数行情同步完成",
            result,
            remaining_total=result.get("remaining_total"),
            detail=(
                f"本轮新增写入 {int(result.get('index_prices') or 0)} 行；"
                f"自动跳过 {int(result.get('skipped_items') or 0)} 个指数代码"
            ),
        )
        error_samples = result.get("error_samples") or []
        if error_samples:
            st.dataframe(
                pd.DataFrame({"错误样例": error_samples}),
                use_container_width=True,
                hide_index=True,
            )
    except Exception as exc:
        st.error(f"指数行情同步失败：{exc}")



def _render_stock_basic_status(summary: Dict[str, Any]) -> None:
    status_col, count_col, updated_col = st.columns(3)
    status_col.metric("基础信息状态", summary.get("status") or "未同步")
    count_col.metric("股票数量", int(summary.get("stock_count") or 0))
    updated_col.metric("最近同步", summary.get("latest_update") or "未同步")


def _render_namechange_status(summary: Dict[str, Any]) -> None:
    status_col, count_col, updated_col = st.columns(3)
    status_col.metric("历史名称状态", summary.get("status") or "未同步")
    count_col.metric("历史名称记录", int(summary.get("row_count") or 0))
    updated_col.metric("最近同步", summary.get("latest_update") or "未同步")


def _annual_status_matrices(details: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    ordered_items = details["item"].drop_duplicates().tolist()
    ordered_years = sorted(details["year"].astype(int).unique().tolist())
    display_matrix = details.pivot(index="item", columns="year", values="display_text")
    status_matrix = details.pivot(index="item", columns="year", values="status")
    display_matrix = display_matrix.reindex(index=ordered_items, columns=ordered_years)
    status_matrix = status_matrix.reindex(index=ordered_items, columns=ordered_years).fillna("")
    display_matrix = display_matrix.reset_index().rename(columns={"item": "下载项目"})
    display_matrix.columns = [
        "下载项目" if column == "下载项目" else str(column)
        for column in display_matrix.columns
    ]
    status_matrix = status_matrix.reset_index(drop=True)
    status_matrix.columns = [str(column) for column in status_matrix.columns]
    return display_matrix, status_matrix


def _style_annual_status_matrix(
    display_matrix: pd.DataFrame,
    status_matrix: pd.DataFrame,
):
    styles = pd.DataFrame("", index=display_matrix.index, columns=display_matrix.columns)
    palette = {
        "完成": "background-color: #e8f5e9; color: #1b5e20; font-weight: 600;",
        "部分": "background-color: #fff3e0; color: #e65100; font-weight: 600;",
        "未同步": "background-color: #ffebee; color: #b71c1c; font-weight: 600;",
    }
    styles["下载项目"] = "font-weight: 600;"
    for column in status_matrix.columns:
        if column not in styles.columns:
            continue
        styles[column] = status_matrix[column].map(lambda value: palette.get(value, ""))
    return (
        display_matrix.style.apply(lambda _: styles, axis=None)
        .set_properties(subset=["下载项目"], **{"text-align": "left"})
        .set_properties(
            subset=[column for column in display_matrix.columns if column != "下载项目"],
            **{"text-align": "center"},
        )
    )


def _render_sync_result_summary(
    title: str,
    result: Dict[str, Any],
    remaining_total: Any = None,
    detail: str = "",
) -> None:
    remaining = int(remaining_total or 0)
    failed_requests = int(result.get("failed_requests") or 0)
    if remaining > 0:
        st.warning(f"{title}，仍需补齐 {remaining} 项。")
    elif failed_requests > 0:
        st.warning(f"{title}，但仍有 {failed_requests} 次失败请求需要稍后补齐。")
    else:
        st.success(f"{title}。")
    if detail:
        st.info(f"{detail}；剩余缺口 {remaining} 项")


def _format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "估算中"
    seconds = max(0, int(round(seconds)))
    minutes, second = divmod(seconds, 60)
    if minutes == 0:
        return f"{second}秒"
    hours, minute = divmod(minutes, 60)
    if hours == 0:
        return f"{minute}分{second:02d}秒"
    return f"{hours}小时{minute:02d}分"


def _load_data_for_params(params: BacktestParams):
    start = _bundle_start_for_params(params)
    end = params.trade_end
    return load_bundle(start, end)


def _bundle_start_for_params(params: BacktestParams) -> str:
    if hasattr(params, "observation_start"):
        start = min(params.observation_start, params.buy_start)
    else:
        parsed = pd.to_datetime(params.buy_start) - pd.Timedelta(
            days=int(getattr(params, "observation_years", 3)) * 365
        )
        start = max(parsed.date(), APP_MIN_DATE).strftime("%Y%m%d")
    ma_windows = []
    if params.buy_ma_window:
        ma_windows.append(int(params.buy_ma_window))
    if params.use_sell_confirmation and params.sell_confirmation_ma_window:
        ma_windows.append(int(params.sell_confirmation_ma_window))
    if ma_windows:
        parsed = pd.to_datetime(start) - pd.Timedelta(days=max(ma_windows) * 3)
        start = max(parsed.date(), APP_MIN_DATE).strftime("%Y%m%d")
    return start


def _date_input(container_or_label, label_or_value, value=None, key: str | None = None):
    if value is None:
        container = st
        label = container_or_label
        default_value = label_or_value
    else:
        container = container_or_label
        label = label_or_value
        default_value = value
    default_value = _clamp_date(default_value)
    base_key = key or label
    max_date = date.today()
    return container.date_input(
        label,
        value=default_value,
        min_value=APP_MIN_DATE,
        max_value=max_date,
        key=base_key,
        format="YYYY-MM-DD",
        width="stretch",
    )


def _clamp_date(value) -> date:
    parsed = pd.to_datetime(value).date()
    return min(max(parsed, APP_MIN_DATE), date.today())


def _date_value(value) -> str:
    return pd.to_datetime(value).strftime("%Y%m%d")


def _inclusive_date_count(start: str, end: str) -> int:
    start_date = pd.to_datetime(start, format="%Y%m%d")
    end_date = pd.to_datetime(end, format="%Y%m%d")
    return max(0, int((end_date - start_date).days) + 1)


def _display_date(value: str) -> str:
    return pd.to_datetime(value).strftime("%Y-%m-%d")


def _ma_label_to_window(label: object) -> int | None:
    text = "" if label is None or pd.isna(label) else str(label)
    if text == "关闭":
        return None
    if text.startswith("MA"):
        return int(text.replace("MA", "", 1))
    return None


def _ma_window_label(value: object) -> str:
    if value is None or pd.isna(value):
        return "关闭"
    return f"MA{int(value)}"


def _format_trade_display(trades: pd.DataFrame) -> pd.DataFrame:
    display = rename_columns(trades, TRADE_COLUMN_LABELS)
    percent_columns = ["毛收益率", "净收益率", "交易收益率"]
    price_columns = [
        "观察期最高价",
        "滚动观察高",
        "回撤触发价",
        "买入价",
        "实际买入价",
        "买入日均线",
        "卖出/盯市价",
        "实际卖出价",
    ]
    money_columns = [
        "买入金额",
        "卖出/盯市金额",
        "买入费用",
        "卖出费用",
        "毛收益",
        "净收益",
        "交易收益",
        "近60日均成交额",
    ]
    for column in percent_columns:
        if column in display.columns:
            display[column] = display[column].map(_pct)
    for column in price_columns:
        if column in display.columns:
            display[column] = display[column].map(_number2)
    for column in money_columns:
        if column in display.columns:
            display[column] = display[column].map(_money)
    if "是否未平仓" in display.columns:
        display["是否未平仓"] = display["是否未平仓"].map(lambda value: "是" if bool(value) else "否")
    if "均线确认" in display.columns:
        display["均线确认"] = display["均线确认"].map(_ma_window_label)
    return display


def _format_benchmark_display(report: pd.DataFrame) -> pd.DataFrame:
    display = report.copy()
    for column in ["起始点位", "结束点位"]:
        if column in display.columns:
            display[column] = display[column].map(_number2)
    for column in ["区间涨幅", "年化涨幅", "策略区间收益", "超额收益"]:
        if column in display.columns:
            display[column] = display[column].map(_pct)
    for column in ["起始日期", "结束日期"]:
        if column in display.columns:
            display[column] = display[column].map(
                lambda value: _display_date(value) if value else ""
            )
    return display


def _pct(value: float) -> str:
    if value is None or pd.isna(value):
        return ""
    return f"{value * 100:.2f}%"


def _money(value: float) -> str:
    if value is None or pd.isna(value):
        return ""
    return f"{float(value):,.0f}"


def _number2(value: float) -> str:
    if value is None or pd.isna(value):
        return ""
    return f"{float(value):,.2f}"


if __name__ == "__main__":
    main()
