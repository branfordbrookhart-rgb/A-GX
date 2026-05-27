from __future__ import annotations

from io import BytesIO
import warnings
from typing import Dict, Mapping, Optional

import pandas as pd
from openpyxl.chart import LineChart, Reference
from openpyxl.utils import get_column_letter

from .display import (
    EQUITY_COLUMN_LABELS,
    FUNNEL_COLUMN_LABELS,
    LOG_COLUMN_LABELS,
    TRADE_COLUMN_LABELS,
    metrics_to_chinese,
    rename_columns,
)
from .models import BacktestResult
from .storage import benchmark_report, index_daily_prices


SWEEP_SUMMARY_COLUMN_LABELS = {
    "run_id": "序号",
    "参数组合": "参数组合",
    "观察期开始": "观察期开始",
    "观察期结束": "观察期结束",
    "买入期开始": "买入期开始",
    "买入期结束": "买入期结束",
    "交易截止日": "交易截止日",
    "x_pct": "x%",
    "take_profit_pct": "止盈%",
    "stop_loss_pct": "止损%",
    "liquidity_amount_yuan": "成交额阈值(元)",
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

SWEEP_CONTEXT_COLUMNS = [
    "序号",
    "参数组合",
    "观察期开始",
    "观察期结束",
    "买入期开始",
    "买入期结束",
    "交易截止日",
    "x%",
    "止盈%",
    "止损%",
    "成交额阈值(元)",
    "均线确认",
    "卖出确认",
    "卖出确认MA",
    "卖出回落%",
]

CYCLE_TRADE_COLUMNS = {
    "stock_trade_round",
    "is_repeat_trade",
    "buy_signal_date",
    "entry_confirm_date",
    "entry_confirm_mode",
    "actual_buy_date",
    "actual_buy_price",
    "actual_sell_date",
    "actual_sell_price",
    "sell_signal_date",
    "signal_wait_days",
    "previous_sell_date",
    "cooling_start_date",
    "cooling_end_date",
    "rolling_observation_high",
    "exit_type",
    "trade_return_pct",
    "trade_profit",
}


def dataframe_to_csv_bytes(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig")


def _write_index_chart_sheet(writer, raw_prices: pd.DataFrame) -> None:
    """将指数原始收盘价写入工作表并叠加折线图。"""
    sheet_name = "指数走势"
    raw_prices.to_excel(writer, sheet_name)
    ws = writer.sheets[sheet_name]
    num_rows = len(raw_prices) + 1
    num_cols = len(raw_prices.columns) + 1

    chart = LineChart()
    chart.title = "指数走势"
    chart.y_axis.title = "收盘点位"
    chart.x_axis.title = "日期"
    chart.style = 2
    chart.height = 15
    chart.width = 25

    data_ref = Reference(ws, min_col=2, max_col=num_cols, min_row=1, max_row=num_rows)
    cats_ref = Reference(ws, min_col=1, max_col=1, min_row=2, max_row=num_rows)
    chart.add_data(data_ref, titles_from_data=True)
    chart.set_categories(cats_ref)

    for s in chart.series:
        s.graphicalProperties.line.width = 25000

    chart_col = get_column_letter(num_cols + 2)
    ws.add_chart(chart, f"{chart_col}1")


def build_excel_report(
    result: BacktestResult,
    decomposition: Optional[Dict[str, BacktestResult]] = None,
    params=None,
) -> bytes:
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame([metrics_to_chinese(result.metrics)]).to_excel(
            writer, "核心指标", index=False
        )
        rename_columns(result.funnel, FUNNEL_COLUMN_LABELS).to_excel(
            writer, "信号漏斗", index=False
        )
        rename_columns(result.trades, _trade_column_labels_for_result(result)).to_excel(
            writer, "交易明细", index=False
        )
        rename_columns(result.logs, LOG_COLUMN_LABELS).to_excel(
            writer, "剔除日志", index=False
        )
        rename_columns(result.equity_curve, EQUITY_COLUMN_LABELS).to_excel(
            writer, "收益曲线", index=False
        )
        _methodology_frame(result, params).to_excel(writer, "回测口径", index=False)
        if params is not None:
            benchmark = benchmark_report(
                params.buy_start,
                params.trade_end,
                float(result.metrics.get("max_capital_return", 0.0)),
            )
            benchmark.to_excel(writer, "基准对比", index=False)
            _safe_write_index_chart_sheet(
                writer,
                params.observation_start,
                params.trade_end,
                "单次回测报告",
            )
        if decomposition:
            rows = [
                {"层级": item.layer_label, **metrics_to_chinese(item.metrics)}
                for item in decomposition.values()
            ]
            pd.DataFrame(rows).to_excel(writer, "策略拆解", index=False)
    return output.getvalue()


def _methodology_frame(result: BacktestResult, params=None) -> pd.DataFrame:
    methodology = getattr(result, "methodology", {}) or {}
    listing_days = methodology.get(
        "min_listing_days", getattr(params, "min_listing_days", 250)
    )
    has_history = bool(methodology.get("historical_name_complete", False))
    return pd.DataFrame(
        [
            {"项目": "上市资格规则", "说明": f"上市满 {listing_days} 天按候选买入日动态判断"},
            {
                "项目": "历史名称状态",
                "说明": (
                    "已同步历史名称，按信号日判断 ST/*ST/退"
                    if has_history
                    else "历史名称未同步，ST 筛选将使用当前名称，长期回测存在前视偏差"
                ),
            },
            {
                "项目": "信号漏斗口径",
                "说明": (
                    "资格阶段及以前按股票数统计；触发及以后按循环信号尝试/成交次数统计"
                    if getattr(result, "layer", "") == "cycle"
                    else "各阶段按候选股票或交易信号筛选结果统计"
                ),
            },
        ]
    )


def _trade_column_labels_for_result(result: BacktestResult) -> Mapping[str, str]:
    if getattr(result, "layer", "") == "cycle":
        return TRADE_COLUMN_LABELS
    return {
        key: value
        for key, value in TRADE_COLUMN_LABELS.items()
        if key not in CYCLE_TRADE_COLUMNS
    }


def build_sweep_excel_report(
    summary: pd.DataFrame,
    selected_result: BacktestResult,
    selected_params=None,
    all_results: Optional[Mapping[int, BacktestResult]] = None,
    params_by_id: Optional[Mapping[int, object]] = None,
) -> bytes:
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        _format_sweep_summary_for_excel(summary).to_excel(writer, "参数排行", index=False)
        _methodology_frame(selected_result, selected_params).to_excel(
            writer, "回测口径", index=False
        )
        if all_results and params_by_id:
            _combined_result_sheet(
                all_results,
                params_by_id,
                "funnel",
                FUNNEL_COLUMN_LABELS,
            ).to_excel(writer, "全部信号漏斗", index=False)
            _combined_result_sheet(
                all_results,
                params_by_id,
                "trades",
                TRADE_COLUMN_LABELS,
            ).to_excel(writer, "全部交易明细", index=False)
            _combined_result_sheet(
                all_results,
                params_by_id,
                "logs",
                LOG_COLUMN_LABELS,
            ).to_excel(writer, "全部剔除日志", index=False)
            _combined_result_sheet(
                all_results,
                params_by_id,
                "equity_curve",
                EQUITY_COLUMN_LABELS,
            ).to_excel(writer, "全部收益曲线", index=False)
            _combined_benchmark_sheet(all_results, params_by_id).to_excel(
                writer,
                "全部基准对比",
                index=False,
            )
        if selected_params is not None:
            _safe_write_index_chart_sheet(
                writer,
                selected_params.observation_start,
                selected_params.trade_end,
                "参数寻优报告",
            )
    return output.getvalue()


def _safe_write_index_chart_sheet(writer, start_date: str, end_date: str, context: str) -> None:
    try:
        raw_prices = index_daily_prices(start_date, end_date, normalize=False)
        if not raw_prices.empty:
            _write_index_chart_sheet(writer, raw_prices)
    except Exception as exc:
        warnings.warn(
            f"{context}生成指数走势工作表失败：{exc}",
            RuntimeWarning,
            stacklevel=2,
        )


def _format_sweep_summary_for_excel(summary: pd.DataFrame) -> pd.DataFrame:
    if summary is None or summary.empty:
        return pd.DataFrame(columns=list(SWEEP_SUMMARY_COLUMN_LABELS.values()))
    ordered_columns = [
        column for column in SWEEP_SUMMARY_COLUMN_LABELS if column in summary.columns
    ]
    display = summary[ordered_columns].rename(columns=SWEEP_SUMMARY_COLUMN_LABELS)
    if "止损%" in display.columns:
        display["止损%"] = display["止损%"].map(
            lambda value: "无" if value is None or pd.isna(value) else value
        )
    if "均线确认" in display.columns:
        display["均线确认"] = display["均线确认"].map(_ma_window_label)
    if "卖出确认" in display.columns:
        display["卖出确认"] = display["卖出确认"].map(_sell_confirmation_label)
    if "卖出确认MA" in display.columns:
        display["卖出确认MA"] = display["卖出确认MA"].map(_sell_confirmation_ma_label)
    return display


def _combined_result_sheet(
    all_results: Mapping[int, BacktestResult],
    params_by_id: Mapping[int, object],
    result_attr: str,
    labels: Mapping[str, str],
) -> pd.DataFrame:
    frames = []
    for run_id, result in sorted(all_results.items()):
        params = params_by_id.get(int(run_id))
        if params is None:
            continue
        detail = getattr(result, result_attr).copy()
        detail = rename_columns(detail, labels)
        frames.append(_with_context_columns(run_id, params, detail))
    if not frames:
        return pd.DataFrame(columns=SWEEP_CONTEXT_COLUMNS)
    return pd.concat(frames, ignore_index=True)


def _combined_benchmark_sheet(
    all_results: Mapping[int, BacktestResult],
    params_by_id: Mapping[int, object],
) -> pd.DataFrame:
    frames = []
    for run_id, result in sorted(all_results.items()):
        params = params_by_id.get(int(run_id))
        if params is None:
            continue
        try:
            benchmark = benchmark_report(
                params.buy_start,
                params.trade_end,
                float(result.metrics.get("max_capital_return", 0.0)),
            )
        except Exception:
            benchmark = pd.DataFrame()
        frames.append(_with_context_columns(run_id, params, benchmark))
    if not frames:
        return pd.DataFrame(columns=SWEEP_CONTEXT_COLUMNS)
    return pd.concat(frames, ignore_index=True)


def _with_context_columns(run_id: int, params, detail: pd.DataFrame) -> pd.DataFrame:
    context = _params_context(run_id, params)
    if detail is None or detail.empty:
        return pd.DataFrame([context])
    detail = detail.copy().reset_index(drop=True)
    for column, value in reversed(list(context.items())):
        if column in detail.columns:
            continue
        detail.insert(0, column, value)
    return detail


def _params_context(run_id: int, params) -> dict[str, object]:
    return {
        "序号": int(run_id),
        "参数组合": f"#{int(run_id)}",
        "观察期开始": params.observation_start,
        "观察期结束": params.observation_end,
        "买入期开始": params.buy_start,
        "买入期结束": params.buy_end,
        "交易截止日": params.trade_end,
        "x%": params.x_pct,
        "止盈%": params.take_profit_pct,
        "止损%": "无" if params.stop_loss_pct is None else params.stop_loss_pct,
        "成交额阈值(元)": params.liquidity_amount_yuan,
        "均线确认": _ma_window_label(getattr(params, "buy_ma_window", None)),
        "卖出确认": _sell_confirmation_label(getattr(params, "use_sell_confirmation", False)),
        "卖出确认MA": _sell_confirmation_ma_label(
            getattr(params, "sell_confirmation_ma_window", None)
        ),
        "卖出回落%": getattr(params, "sell_confirmation_pullback_pct", None),
    }


def _ma_window_label(value: object) -> str:
    if value is None or pd.isna(value):
        return "关闭"
    return f"MA{int(value)}"


def _sell_confirmation_label(value: object) -> str:
    return "开启" if bool(value) else "关闭"


def _sell_confirmation_ma_label(value: object) -> str:
    if value is None or pd.isna(value):
        return ""
    return f"MA{int(value)}"
