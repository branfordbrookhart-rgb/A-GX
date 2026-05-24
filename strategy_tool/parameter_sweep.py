from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from typing import Callable, Iterable, Optional

import pandas as pd

from .backtest import run_backtest
from .models import BacktestParams, BacktestResult, CostModel, DataBundle, QualityThresholds


MAX_SWEEP_COMBINATIONS = 200
ProgressCallback = Callable[[dict], None]
_SWEEP_WORKER_DATA: Optional[DataBundle] = None
_SWEEP_WORKER_THRESHOLDS: Optional[QualityThresholds] = None
_SWEEP_WORKER_COST_MODEL: Optional[CostModel] = None


class ParameterSweepError(ValueError):
    """Raised when a parameter sweep configuration is invalid."""


def build_range_values(
    start: float,
    end: float,
    step: float,
    field_name: str,
    *,
    min_value: Optional[float] = None,
) -> list[float]:
    try:
        start_value = float(start)
        end_value = float(end)
        step_value = float(step)
    except (TypeError, ValueError) as exc:
        raise ParameterSweepError(f"{field_name} 范围包含无法识别的数值。") from exc
    if step_value <= 0:
        raise ParameterSweepError(f"{field_name} 步长必须大于 0。")
    if end_value < start_value:
        raise ParameterSweepError(f"{field_name} 范围结束值不能小于开始值。")
    if min_value is not None and start_value < min_value:
        raise ParameterSweepError(f"{field_name} 不能小于 {min_value:g}。")

    values: list[float] = []
    current = start_value
    tolerance = step_value / 1_000_000
    while current <= end_value + tolerance:
        value = min(current, end_value)
        rounded = round(value, 10)
        if not values or rounded != values[-1]:
            values.append(rounded)
        current += step_value
    return values


def build_rolling_date_scenarios(
    start_date: str,
    end_date: str,
    observation_years: int,
    buy_years: int,
    trade_years: int,
) -> list[dict[str, str]]:
    start = _parse_date(start_date, "滚动起始日期")
    end = _parse_date(end_date, "滚动结束边界")
    observation_years = _positive_int(observation_years, "价格观察期跨度")
    buy_years = _positive_int(buy_years, "买入期跨度")
    trade_years = _positive_int(trade_years, "交易期跨度")
    if start > end:
        raise ParameterSweepError("滚动起始日期不能晚于滚动结束边界。")

    scenarios: list[dict[str, str]] = []
    cursor = start
    while True:
        observation_end = _add_years(cursor, observation_years)
        if observation_end > end:
            break
        buy_start = observation_end
        buy_end = _add_years(buy_start, buy_years)
        trade_end = _add_years(buy_end, trade_years)
        scenarios.append(
            {
                "observation_start": cursor.strftime("%Y%m%d"),
                "observation_end": observation_end.strftime("%Y%m%d"),
                "buy_start": buy_start.strftime("%Y%m%d"),
                "buy_end": buy_end.strftime("%Y%m%d"),
                "trade_end": trade_end.strftime("%Y%m%d"),
            }
        )
        cursor = _add_years(cursor, 1)
    if not scenarios:
        raise ParameterSweepError("滚动日期范围内没有可运行的日期组合；请缩短价格观察期跨度或扩大日期范围。")
    return scenarios


def build_parameter_grid(
    base_params: BacktestParams,
    *,
    x_values: Iterable[Optional[float]] = (),
    take_profit_values: Iterable[Optional[float]] = (),
    stop_loss_values: Iterable[Optional[float]] = (),
    liquidity_amount_yuan_values: Iterable[Optional[float]] = (),
    buy_ma_window_values: Iterable[Optional[int]] = (),
    date_scenarios: Iterable[dict[str, str]] = (),
    max_combinations: int = MAX_SWEEP_COMBINATIONS,
) -> list[BacktestParams]:
    x_items = _values_or_default(x_values, base_params.x_pct)
    take_items = _values_or_default(take_profit_values, base_params.take_profit_pct)
    stop_items = _values_or_default(stop_loss_values, base_params.stop_loss_pct)
    liquidity_items = _values_or_default(
        liquidity_amount_yuan_values,
        base_params.liquidity_amount_yuan,
    )
    ma_items = _values_or_default(buy_ma_window_values, base_params.buy_ma_window)
    date_items = list(date_scenarios) or [
        {
            "observation_start": base_params.observation_start,
            "observation_end": base_params.observation_end,
            "buy_start": base_params.buy_start,
            "buy_end": base_params.buy_end,
            "trade_end": base_params.trade_end,
        }
    ]
    total = (
        len(x_items)
        * len(take_items)
        * len(stop_items)
        * len(liquidity_items)
        * len(ma_items)
        * len(date_items)
    )
    if total > max_combinations:
        raise ParameterSweepError(
            f"参数组合共 {total} 组，超过上限 {max_combinations} 组；请缩小列表范围。"
        )
    params_list: list[BacktestParams] = []
    run_keys: set[tuple] = set()
    for dates in date_items:
        for x_pct in x_items:
            for take_profit_pct in take_items:
                for stop_loss_pct in stop_items:
                    for liquidity_amount_yuan in liquidity_items:
                        for buy_ma_window in ma_items:
                            params = replace(
                                base_params,
                                observation_start=dates["observation_start"],
                                observation_end=dates["observation_end"],
                                buy_start=dates["buy_start"],
                                buy_end=dates["buy_end"],
                                trade_end=dates["trade_end"],
                                x_pct=float(x_pct),
                                take_profit_pct=float(take_profit_pct),
                                stop_loss_pct=(
                                    None if stop_loss_pct is None else float(stop_loss_pct)
                                ),
                                liquidity_amount_yuan=float(liquidity_amount_yuan),
                                buy_ma_window=(
                                    None if buy_ma_window is None else int(buy_ma_window)
                                ),
                            )
                            key = _params_key(params)
                            if key in run_keys:
                                continue
                            run_keys.add(key)
                            params_list.append(params)
    return params_list


def run_parameter_sweep(
    data: DataBundle,
    params_list: list[BacktestParams],
    thresholds: QualityThresholds,
    cost_model: CostModel,
    *,
    progress: Optional[ProgressCallback] = None,
    start_run_id: int = 1,
    process_count: int = 1,
) -> tuple[pd.DataFrame, dict[int, BacktestResult]]:
    _validate_process_count(process_count)
    if process_count > 1:
        return _run_parameter_sweep_parallel(
            data,
            params_list,
            thresholds,
            cost_model,
            progress=progress,
            start_run_id=start_run_id,
            process_count=process_count,
        )

    rows = []
    results: dict[int, BacktestResult] = {}
    total = len(params_list)
    for offset, params in enumerate(params_list):
        run_id = start_run_id + offset
        _emit_progress(progress, "参数组合回测", offset, total, item=f"第 {run_id} 组")
        result = run_backtest(data, params, thresholds, cost_model, layer="full")
        results[run_id] = result
        rows.append(summarize_sweep_result(run_id, params, result))
        _emit_progress(progress, "参数组合回测", offset + 1, total, item=f"第 {run_id} 组")
    summary = pd.DataFrame(rows)
    return summary, results


def _run_parameter_sweep_parallel(
    data: DataBundle,
    params_list: list[BacktestParams],
    thresholds: QualityThresholds,
    cost_model: CostModel,
    *,
    progress: Optional[ProgressCallback],
    start_run_id: int,
    process_count: int,
) -> tuple[pd.DataFrame, dict[int, BacktestResult]]:
    total = len(params_list)
    rows_by_id: dict[int, dict[str, object]] = {}
    results: dict[int, BacktestResult] = {}
    _emit_progress(progress, "参数组合回测", 0, total)
    with ProcessPoolExecutor(
        max_workers=process_count,
        initializer=_initialize_sweep_worker,
        initargs=(data, thresholds, cost_model),
    ) as executor:
        futures = {
            executor.submit(_run_sweep_worker, start_run_id + offset, params): start_run_id + offset
            for offset, params in enumerate(params_list)
        }
        completed = 0
        for future in as_completed(futures):
            run_id, row, result = future.result()
            rows_by_id[run_id] = row
            results[run_id] = result
            completed += 1
            _emit_progress(progress, "参数组合回测", completed, total, item=f"第 {run_id} 组")
    ordered_ids = sorted(results)
    return pd.DataFrame([rows_by_id[run_id] for run_id in ordered_ids]), {
        run_id: results[run_id] for run_id in ordered_ids
    }


def _initialize_sweep_worker(
    data: DataBundle,
    thresholds: QualityThresholds,
    cost_model: CostModel,
) -> None:
    global _SWEEP_WORKER_DATA, _SWEEP_WORKER_THRESHOLDS, _SWEEP_WORKER_COST_MODEL
    _SWEEP_WORKER_DATA = data
    _SWEEP_WORKER_THRESHOLDS = thresholds
    _SWEEP_WORKER_COST_MODEL = cost_model


def _run_sweep_worker(
    run_id: int,
    params: BacktestParams,
) -> tuple[int, dict[str, object], BacktestResult]:
    if (
        _SWEEP_WORKER_DATA is None
        or _SWEEP_WORKER_THRESHOLDS is None
        or _SWEEP_WORKER_COST_MODEL is None
    ):
        raise RuntimeError("parameter sweep worker has not been initialized")
    result = run_backtest(
        _SWEEP_WORKER_DATA,
        params,
        _SWEEP_WORKER_THRESHOLDS,
        _SWEEP_WORKER_COST_MODEL,
        layer="full",
    )
    return run_id, summarize_sweep_result(run_id, params, result), result


def _validate_process_count(process_count: int) -> None:
    if process_count not in (1, 2, 3, 4):
        raise ValueError("process_count must be one of 1, 2, 3, 4")


def summarize_sweep_result(
    run_id: int,
    params: BacktestParams,
    result: BacktestResult,
) -> dict[str, object]:
    metrics = result.metrics
    return {
        "run_id": int(run_id),
        "参数组合": f"#{run_id}",
        "观察期开始": params.observation_start,
        "观察期结束": params.observation_end,
        "买入期开始": params.buy_start,
        "买入期结束": params.buy_end,
        "交易截止日": params.trade_end,
        "x_pct": params.x_pct,
        "take_profit_pct": params.take_profit_pct,
        "stop_loss_pct": params.stop_loss_pct,
        "liquidity_amount_yuan": params.liquidity_amount_yuan,
        "buy_ma_window": params.buy_ma_window,
        "use_sell_confirmation": params.use_sell_confirmation,
        "sell_confirmation_ma_window": params.sell_confirmation_ma_window,
        "sell_confirmation_pullback_pct": params.sell_confirmation_pullback_pct,
        "trade_count": metrics.get("trade_count", 0.0),
        "total_pnl": metrics.get("total_pnl", 0.0),
        "max_capital_used": metrics.get("max_capital_used", 0.0),
        "max_capital_return": metrics.get("max_capital_return", 0.0),
        "annualized_return": metrics.get("annualized_return", 0.0),
        "win_rate": metrics.get("win_rate", 0.0),
        "profit_loss_ratio": metrics.get("profit_loss_ratio", 0.0),
        "max_drawdown": metrics.get("max_drawdown", 0.0),
    }


def rank_summary(
    summary: pd.DataFrame,
    metric: str,
    *,
    top_n: int,
) -> pd.DataFrame:
    if summary is None or summary.empty:
        return pd.DataFrame()
    if metric not in summary.columns:
        raise ParameterSweepError(f"无法按不存在的指标排序：{metric}")
    return (
        summary.sort_values(metric, ascending=False)
        .head(max(1, int(top_n)))
        .reset_index(drop=True)
    )


def sweep_date_range(params_list: list[BacktestParams]) -> tuple[str, str]:
    if not params_list:
        raise ParameterSweepError("没有可运行的参数组合。")
    start = min(min(params.observation_start, params.buy_start) for params in params_list)
    end = max(params.trade_end for params in params_list)
    return start, end


def _values_or_default(values: Iterable[Optional[float]], default: Optional[float]) -> list[Optional[float]]:
    items = list(values)
    return items if items else [default]


def _parse_date(value: str, field_name: str) -> pd.Timestamp:
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        raise ParameterSweepError(f"{field_name} 包含无法识别的日期：{value}")
    return pd.Timestamp(parsed).normalize()


def _positive_int(value: int, field_name: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ParameterSweepError(f"{field_name} 必须是正整数。") from exc
    if number <= 0:
        raise ParameterSweepError(f"{field_name} 必须大于 0。")
    return number


def _add_years(value: pd.Timestamp, years: int) -> pd.Timestamp:
    return pd.Timestamp(value + pd.DateOffset(years=int(years))).normalize()


def _params_key(params: BacktestParams) -> tuple:
    return (
        params.observation_start,
        params.observation_end,
        params.buy_start,
        params.buy_end,
        params.trade_end,
        params.x_pct,
        params.take_profit_pct,
        params.stop_loss_pct,
        params.liquidity_amount_yuan,
        params.buy_ma_window,
        params.use_sell_confirmation,
        params.sell_confirmation_ma_window,
        params.sell_confirmation_pullback_pct,
    )


def _emit_progress(
    progress: Optional[ProgressCallback],
    phase_label: str,
    completed: int,
    total: int,
    *,
    item: Optional[str] = None,
) -> None:
    if not progress:
        return
    payload = {
        "phase_label": phase_label,
        "completed": completed,
        "total": total,
    }
    if item:
        payload["item"] = item
    progress(payload)
