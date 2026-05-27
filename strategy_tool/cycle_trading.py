from __future__ import annotations

from collections import deque
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Dict, Optional

import pandas as pd

from .backtest import (
    ProgressCallback,
    _add_quality_snapshot,
    _add_point_in_time_eligibility,
    _apply_sequential_filters,
    _build_basic_universe,
    _build_qualification_universe,
    _build_equity_curve,
    _build_funnel,
    _build_logs,
    _date_str,
    _emit_backtest_progress,
    _latest_daily_basic_by_signal,
    _latest_records_by_signal,
    _normalize_financial_frame,
    _normalize_income_frame,
    _normalize_buy_ma_window,
    _normalize_sell_confirmation_ma_window,
    _compute_quality_score,
    _prepare_price_frame,
    _prepare_stock_basic,
    _summarize_trades,
    _trade_row,
)
from .models import (
    BacktestParams,
    BacktestResult,
    CostModel,
    CycleTradingParams,
    DataBundle,
    QualityThresholds,
)


def run_cycle_trading(
    data: DataBundle,
    params: CycleTradingParams,
    thresholds: Optional[QualityThresholds] = None,
    cost_model: Optional[CostModel] = None,
    progress: Optional[ProgressCallback] = None,
    process_count: int = 1,
) -> BacktestResult:
    thresholds = thresholds or QualityThresholds()
    cost_model = cost_model or CostModel()
    _validate_process_count(process_count)
    _validate_params(params)

    _emit_backtest_progress(progress, "整理行情数据", 0, 8)
    compat_params = _compat_backtest_params(params)
    prices = _prepare_price_frame(data.prices, compat_params)
    if prices.empty:
        return _cycle_result(
            pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), params, "没有价格数据",
            bool(data.historical_name_complete),
        )
    stock_basic = _prepare_stock_basic(data.stock_basic, prices)

    _emit_backtest_progress(progress, "基础股票池", 1, 8)
    universe_params = BacktestParams(
        observation_start=compat_params.observation_start,
        observation_end=compat_params.observation_end,
        buy_start=compat_params.buy_start,
        buy_end=compat_params.buy_end,
        trade_end=compat_params.trade_end,
        x_pct=compat_params.x_pct,
        take_profit_pct=compat_params.take_profit_pct,
        stop_loss_pct=compat_params.stop_loss_pct,
        min_listing_days=0,
        liquidity_window=compat_params.liquidity_window,
        liquidity_amount_yuan=compat_params.liquidity_amount_yuan,
        amount_unit=compat_params.amount_unit,
        exclude_st=compat_params.exclude_st,
        exclude_bj=compat_params.exclude_bj,
        use_liquidity_filter=compat_params.use_liquidity_filter,
        use_quality_filter=compat_params.use_quality_filter,
        buy_ma_window=compat_params.buy_ma_window,
        use_sell_confirmation=compat_params.use_sell_confirmation,
        sell_confirmation_ma_window=compat_params.sell_confirmation_ma_window,
        sell_confirmation_pullback_pct=compat_params.sell_confirmation_pullback_pct,
        limit_tolerance_pct=compat_params.limit_tolerance_pct,
        benchmark_codes=compat_params.benchmark_codes,
    )
    universe, basic_rejections = _build_basic_universe(stock_basic, prices, universe_params)
    static_basic_count = len(universe)
    qualified_universe, qualification_rejections = _build_qualification_universe(
        prices, universe, stock_basic, data.namechange, compat_params
    )
    rejections = pd.concat(
        [basic_rejections, qualification_rejections], ignore_index=True
    )
    if not qualified_universe:
        funnel = _build_funnel(
            int(stock_basic["ts_code"].nunique()) if "ts_code" in stock_basic else 0,
            static_basic_count,
            0,
            0,
            pd.DataFrame(),
            0,
        )
        result = _cycle_result(
            pd.DataFrame(), pd.DataFrame(), rejections, params, "",
            bool(data.historical_name_complete),
        )
        result.funnel = funnel
        return result
    universe = qualified_universe

    _emit_backtest_progress(progress, "循环状态机", 2, 8)
    trades: list[Dict[str, object]] = []
    signal_rows: list[pd.DataFrame] = []
    total = len(universe)
    if process_count == 1:
        quality_cache = _CycleQualityCache.from_data(data) if params.use_quality_filter else None
        price_groups = {
            str(ts_code): group.reset_index(drop=True)
            for ts_code, group in prices[prices["ts_code"].isin(universe)].groupby("ts_code", sort=False)
        }
        stock_info_by_code = {
            str(row["ts_code"]): row
            for row in stock_basic[stock_basic["ts_code"].isin(universe)].to_dict("records")
        }
        for index, ts_code in enumerate(universe, start=1):
            if index == 1 or index == total or index % 25 == 0:
                _emit_backtest_progress(
                    progress,
                    "循环状态机",
                    2,
                    8,
                    sub_completed=index,
                    sub_total=total,
                    item=ts_code,
                )
            stock_prices = price_groups.get(str(ts_code))
            if stock_prices is None or stock_prices.empty:
                continue
            stock_info = stock_info_by_code.get(str(ts_code))
            if stock_info is None:
                continue
            stock_trades, stock_signals = _run_stock_state_machine(
                stock_prices=stock_prices,
                stock_info=pd.Series(stock_info),
                all_prices=prices,
                data=data,
                params=params,
                thresholds=thresholds,
                cost_model=cost_model,
                quality_cache=quality_cache,
            )
            trades.extend(stock_trades)
            signal_rows.extend(stock_signals)
    else:
        results_by_code = _run_cycle_parallel(
            universe=universe,
            prices=prices,
            stock_basic=stock_basic,
            data=data,
            params=params,
            thresholds=thresholds,
            cost_model=cost_model,
            process_count=process_count,
            progress=progress,
        )
        for ts_code in universe:
            stock_trades, stock_signals = results_by_code.get(str(ts_code), ([], []))
            trades.extend(stock_trades)
            signal_rows.extend(stock_signals)

    signals = (
        pd.concat(signal_rows, ignore_index=True)
        if signal_rows
        else pd.DataFrame()
    )
    trades_df = pd.DataFrame(trades).sort_values(
        ["actual_buy_date", "ts_code", "stock_trade_round"],
        ignore_index=True,
    ) if trades else pd.DataFrame()
    all_count = int(stock_basic["ts_code"].nunique()) if "ts_code" in stock_basic else 0
    basic_count = len(universe)
    obs_count = _cycle_observation_stock_count(prices, universe, params)
    funnel = _build_funnel(all_count, static_basic_count, basic_count, obs_count, signals, len(trades_df))
    logs = _build_logs(signals, "full", rejections)
    equity_curve = _build_equity_curve(trades_df)
    metrics = _summarize_trades(trades_df, equity_curve, params)
    _emit_backtest_progress(progress, "结果汇总", 8, 8)
    return BacktestResult(
        layer="cycle",
        layer_label="循环交易",
        trades=trades_df,
        signals=signals,
        funnel=funnel,
        logs=logs,
        metrics=metrics,
        equity_curve=equity_curve,
        methodology={
            "historical_name_complete": bool(data.historical_name_complete),
            "dynamic_listing_eligibility": True,
            "min_listing_days": params.min_listing_days,
        },
    )


def _run_cycle_parallel(
    *,
    universe: list[str],
    prices: pd.DataFrame,
    stock_basic: pd.DataFrame,
    data: DataBundle,
    params: CycleTradingParams,
    thresholds: QualityThresholds,
    cost_model: CostModel,
    process_count: int,
    progress: Optional[ProgressCallback],
) -> dict[str, tuple[list[Dict[str, object]], list[pd.DataFrame]]]:
    batch_count = min(len(universe), process_count * 4)
    batches = [universe[index::batch_count] for index in range(batch_count)]
    tasks = [
        (
            batch,
            _cycle_batch_data(batch, prices, stock_basic, data),
            params,
            thresholds,
            cost_model,
        )
        for batch in batches
        if batch
    ]
    completed = 0
    results_by_code: dict[str, tuple[list[Dict[str, object]], list[pd.DataFrame]]] = {}
    with ProcessPoolExecutor(max_workers=process_count) as executor:
        futures = [executor.submit(_run_cycle_batch, *task) for task in tasks]
        for future in as_completed(futures):
            batch_results, processed_count = future.result()
            results_by_code.update(batch_results)
            completed += processed_count
            _emit_backtest_progress(
                progress,
                "循环状态机",
                2,
                8,
                sub_completed=completed,
                sub_total=len(universe),
                item="批次完成",
            )
    return results_by_code


def _cycle_batch_data(
    batch: list[str],
    prices: pd.DataFrame,
    stock_basic: pd.DataFrame,
    data: DataBundle,
) -> DataBundle:
    codes = set(batch)

    def subset(frame: pd.DataFrame) -> pd.DataFrame:
        if frame is None or frame.empty or "ts_code" not in frame.columns:
            return pd.DataFrame() if frame is None else frame.iloc[0:0].copy()
        return frame[frame["ts_code"].astype(str).isin(codes)].copy()

    return DataBundle(
        prices=subset(prices),
        stock_basic=subset(stock_basic),
        daily_basic=subset(data.daily_basic),
        fina_indicator=subset(data.fina_indicator),
        income=subset(data.income),
        balancesheet=pd.DataFrame(),
        cashflow=pd.DataFrame(),
        namechange=subset(data.namechange),
        historical_name_complete=data.historical_name_complete,
    )


def _run_cycle_batch(
    batch: list[str],
    data: DataBundle,
    params: CycleTradingParams,
    thresholds: QualityThresholds,
    cost_model: CostModel,
) -> tuple[dict[str, tuple[list[Dict[str, object]], list[pd.DataFrame]]], int]:
    quality_cache = _CycleQualityCache.from_data(data) if params.use_quality_filter else None
    price_groups = {
        str(ts_code): group.reset_index(drop=True)
        for ts_code, group in data.prices.groupby("ts_code", sort=False)
    }
    stock_info_by_code = {
        str(row["ts_code"]): row for row in data.stock_basic.to_dict("records")
    }
    results: dict[str, tuple[list[Dict[str, object]], list[pd.DataFrame]]] = {}
    for ts_code in batch:
        stock_prices = price_groups.get(str(ts_code))
        stock_info = stock_info_by_code.get(str(ts_code))
        if stock_prices is None or stock_prices.empty or stock_info is None:
            results[str(ts_code)] = ([], [])
            continue
        results[str(ts_code)] = _run_stock_state_machine(
            stock_prices=stock_prices,
            stock_info=pd.Series(stock_info),
            all_prices=data.prices,
            data=data,
            params=params,
            thresholds=thresholds,
            cost_model=cost_model,
            quality_cache=quality_cache,
        )
    return results, len(batch)


def _run_stock_state_machine(
    *,
    stock_prices: pd.DataFrame,
    stock_info: pd.Series,
    all_prices: pd.DataFrame,
    data: DataBundle,
    params: CycleTradingParams,
    thresholds: QualityThresholds,
    cost_model: CostModel,
    quality_cache: Optional["_CycleQualityCache"] = None,
) -> tuple[list[Dict[str, object]], list[pd.DataFrame]]:
    ma_window = _normalize_buy_ma_window(params.buy_ma_window)
    stock_prices = _add_cycle_price_features(stock_prices, params)
    stock_prices = _add_point_in_time_eligibility(
        stock_prices,
        pd.DataFrame([stock_info]),
        data.namechange,
        _compat_backtest_params(params),
        "trade_date",
    )

    trades: list[Dict[str, object]] = []
    signals: list[pd.DataFrame] = []
    trade_count = 0
    year_counts: dict[str, int] = {}
    previous_sell_date: Optional[str] = None
    previous_cooling_start: Optional[str] = None
    previous_cooling_end: Optional[str] = None
    eligibility_start_date = _stock_eligibility_start_date(stock_info, params)
    index = _first_index_on_or_after(stock_prices, params.buy_start)

    while index is not None and index < len(stock_prices):
        current = stock_prices.iloc[index]
        current_date = _date_str(current["trade_date"])
        if current_date > _date_str(params.buy_end):
            break
        if trade_count >= params.max_trades_per_stock:
            break
        if eligibility_start_date and current_date < eligibility_start_date:
            index += 1
            continue
        if not bool(current.get("eligibility_pass", False)):
            index += 1
            continue

        observation_high = current.get("rolling_observation_high")
        observation_high_date = current.get("rolling_observation_high_date")
        trigger_price = current.get("cycle_trigger_price")
        if pd.isna(observation_high) or pd.isna(trigger_price):
            index += 1
            continue
        if float(current["low_adj"]) > trigger_price:
            index += 1
            continue

        confirm_index = _confirmation_index(
            stock_prices,
            start_index=index,
            locked_trigger_price=trigger_price,
            params=params,
            ma_window=ma_window,
        )
        if confirm_index is None:
            break
        if not bool(stock_prices.iloc[confirm_index].get("eligibility_pass", False)):
            index = confirm_index + 1
            continue
        buy_index = confirm_index + 1
        if buy_index >= len(stock_prices):
            break
        buy_row = stock_prices.iloc[buy_index]
        actual_buy_date = _date_str(buy_row["trade_date"])
        if actual_buy_date > _date_str(params.buy_end):
            break
        buy_year = actual_buy_date[:4]
        if year_counts.get(buy_year, 0) >= params.max_trades_per_stock_per_year:
            index = buy_index + 1
            continue

        open_price = float(buy_row["open_adj"])
        low_price = float(buy_row["low_adj"])
        if open_price <= trigger_price:
            actual_buy_price = open_price
        elif low_price <= trigger_price:
            actual_buy_price = trigger_price
        else:
            index = buy_index + 1
            continue

        signal = _build_cycle_signal(
            stock_prices=stock_prices,
            stock_info=stock_info,
            touch_index=index,
            confirm_index=confirm_index,
            buy_index=buy_index,
            observation_high=observation_high,
            observation_high_date=observation_high_date,
            trigger_price=trigger_price,
            actual_buy_price=actual_buy_price,
            params=params,
        )
        filtered = _filter_cycle_signal(
            signal,
            all_prices,
            data,
            stock_prices.iloc[buy_index],
            params,
            thresholds,
            quality_cache,
        )
        signals.append(filtered)
        if filtered.empty:
            index = max(index + 1, confirm_index + 1)
            continue
        if not bool(filtered.iloc[0].get("cycle_trade_pass", False)):
            liquidity_jump_index = _next_liquidity_retry_index(
                stock_prices,
                start_index=confirm_index + 1,
                filtered=filtered.iloc[0],
                params=params,
            )
            if liquidity_jump_index is not None:
                if liquidity_jump_index < 0:
                    break
                index = max(liquidity_jump_index, confirm_index + 1)
                continue
            quality_jump_date = _next_quality_retry_date(filtered.iloc[0], params, quality_cache)
            if quality_jump_date is None:
                index = max(index + 1, confirm_index + 1)
            elif quality_jump_date == "":
                break
            else:
                next_index = _first_index_on_or_after(stock_prices, quality_jump_date)
                if next_index is None:
                    break
                index = max(next_index, confirm_index + 1)
            continue

        exit_info = _find_cycle_exit(
            stock_prices=stock_prices,
            buy_index=buy_index,
            buy_price=actual_buy_price,
            params=params,
        )
        trade_count += 1
        year_counts[buy_year] = year_counts.get(buy_year, 0) + 1
        trade_row = _cycle_trade_row(
            signal=filtered.iloc[0],
            buy_price=actual_buy_price,
            exit_info=exit_info,
            cost_model=cost_model,
            params=params,
            trade_round=trade_count,
            previous_sell_date=previous_sell_date,
            cooling_start_date=previous_cooling_start,
            cooling_end_date=previous_cooling_end,
        )
        trades.append(trade_row)

        if exit_info["is_open"]:
            break
        previous_sell_date = str(exit_info["exit_date"])
        previous_cooling_start = previous_sell_date
        previous_cooling_end = _cooling_end_date(stock_prices, previous_sell_date, params.cooling_days)
        next_date = _next_date_after_cooling(previous_cooling_end)
        index = _first_index_on_or_after(stock_prices, next_date)

    return trades, signals


def _build_cycle_signal(
    *,
    stock_prices: pd.DataFrame,
    stock_info: pd.Series,
    touch_index: int,
    confirm_index: int,
    buy_index: int,
    observation_high: float,
    observation_high_date: str,
    trigger_price: float,
    actual_buy_price: float,
    params: CycleTradingParams,
) -> pd.DataFrame:
    touch = stock_prices.iloc[touch_index]
    confirm = stock_prices.iloc[confirm_index]
    buy = stock_prices.iloc[buy_index]
    row = {
        "ts_code": stock_info["ts_code"],
        "name": stock_info.get("name"),
        "industry": stock_info.get("industry"),
        "market": stock_info.get("market"),
        "signal_date": _date_str(confirm["trade_date"]),
        "buy_signal_date": _date_str(confirm["trade_date"]),
        "entry_confirm_date": _date_str(confirm["trade_date"]),
        "entry_confirm_mode": params.entry_confirm_mode,
        "actual_buy_date": _date_str(buy["trade_date"]),
        "actual_buy_price": actual_buy_price,
        "first_touch_date": _date_str(touch["trade_date"]),
        "signal_wait_days": int(confirm_index - touch_index),
        "ma_pass": True,
        "buy_ma_window": params.buy_ma_window,
        "buy_ma_value": confirm.get("buy_ma_value"),
        "observation_high": observation_high,
        "observation_high_date": observation_high_date,
        "rolling_observation_high": observation_high,
        "trigger_price": trigger_price,
        "buy_price": actual_buy_price,
        "open_adj": confirm.get("open_adj"),
        "high_adj": confirm.get("high_adj"),
        "low_adj": confirm.get("low_adj"),
        "close_adj": confirm.get("close_adj"),
        "down_limit_adj": confirm.get("down_limit_adj"),
        "amount_yuan": confirm.get("amount_yuan"),
        "avg_amount_yuan": confirm.get("avg_amount_yuan"),
        "listing_eligible_date": buy.get("listing_eligible_date"),
        "status_check_date": buy.get("status_check_date"),
        "historical_name": buy.get("historical_name"),
        "eligibility_pass": buy.get("eligibility_pass", False),
    }
    return pd.DataFrame([row])


def _filter_cycle_signal(
    signal: pd.DataFrame,
    prices: pd.DataFrame,
    data: DataBundle,
    buy_row: pd.Series,
    params: CycleTradingParams,
    thresholds: QualityThresholds,
    quality_cache: Optional["_CycleQualityCache"] = None,
) -> pd.DataFrame:
    out = signal.copy()
    failed_eligibility = ~out["eligibility_pass"].fillna(False)
    if failed_eligibility.any():
        out.loc[failed_eligibility, "first_failure_stage"] = "上市资格"
        out.loc[failed_eligibility, "first_failure_reason"] = "实际买入日不满足上市或历史状态资格"
    avg_amount = pd.to_numeric(out.get("avg_amount_yuan"), errors="coerce")
    if params.liquidity_amount_yuan <= 0:
        out["liquidity_pass"] = True
    else:
        out["liquidity_pass"] = avg_amount >= params.liquidity_amount_yuan
    out["liquidity_pass"] = out["liquidity_pass"].fillna(False)
    if params.use_quality_filter:
        if quality_cache is None:
            out = _add_quality_snapshot(
                data,
                out,
                signal[["ts_code", "name", "industry", "market"]],
                thresholds,
                params,
            )
        else:
            out = quality_cache.add_quality_snapshot(out, params)
    out = _apply_sequential_filters(out, params, thresholds)
    down_limit = buy_row.get("down_limit_adj")
    buy_price = pd.to_numeric(pd.Series([buy_row.get("open_adj")]), errors="coerce").iloc[0]
    if pd.notna(down_limit) and pd.notna(buy_price):
        out["limit_blocked"] = buy_price <= float(down_limit) * (1 + params.limit_tolerance_pct)
    else:
        out["limit_blocked"] = False
    out["tradable_pass"] = ~out["limit_blocked"].fillna(False)
    active = out["quality_pass"].fillna(False) if "quality_pass" in out else pd.Series(True, index=out.index)
    out["stage_tradable_pass"] = active & out["tradable_pass"]
    failed = active & ~out["tradable_pass"] & out["first_failure_stage"].isna()
    if failed.any():
        out.loc[failed, "first_failure_stage"] = "成交"
        out.loc[failed, "first_failure_reason"] = "跌停或接近跌停，视为不可成交"
    out["cycle_trade_pass"] = (
        out["stage_tradable_pass"].fillna(False) & out["eligibility_pass"].fillna(False)
    )
    return out


@dataclass
class _CycleQualityCache:
    fina_indicator: pd.DataFrame
    income: pd.DataFrame
    daily_basic: pd.DataFrame
    financial_by_code: Dict[str, pd.DataFrame]
    income_by_code: Dict[str, pd.DataFrame]
    next_ann_dates_by_code: Dict[str, tuple[str, ...]]

    @classmethod
    def from_data(cls, data: DataBundle) -> "_CycleQualityCache":
        fina_indicator = _normalize_financial_frame(data.fina_indicator)
        income = _normalize_income_frame(data.income)
        financial_by_code = _frame_by_code(fina_indicator)
        income_by_code = _frame_by_code(income)
        next_ann_dates_by_code = _ann_dates_by_code(fina_indicator, income)
        return cls(
            fina_indicator=fina_indicator,
            income=income,
            daily_basic=data.daily_basic,
            financial_by_code=financial_by_code,
            income_by_code=income_by_code,
            next_ann_dates_by_code=next_ann_dates_by_code,
        )

    def add_quality_snapshot(self, signals: pd.DataFrame, params: CycleTradingParams) -> pd.DataFrame:
        if signals.empty:
            return signals
        result = signals.copy()
        match_mask = (
            result["ma_pass"].fillna(False)
            if "ma_pass" in result.columns
            else pd.Series(True, index=result.index)
        )
        if params.use_liquidity_filter and "liquidity_pass" in result.columns:
            match_mask = match_mask & result["liquidity_pass"].fillna(False)
        signal_dates = result.loc[match_mask, ["ts_code", "signal_date"]]
        signal_codes = set(signal_dates["ts_code"].dropna().astype(str).unique().tolist())
        financial_source = _concat_code_frames(self.financial_by_code, signal_codes, self.fina_indicator)
        income_source = _concat_code_frames(self.income_by_code, signal_codes, self.income)
        financial = _latest_records_by_signal(
            financial_source,
            signal_dates,
            "ann_date",
            prefix="fin_",
        )
        valuation = _latest_daily_basic_by_signal(self.daily_basic, signal_dates)
        income = _latest_records_by_signal(
            income_source,
            signal_dates,
            "ann_date",
            prefix="income_",
        )
        result = result.merge(financial, on=["ts_code", "signal_date"], how="left")
        result = result.merge(valuation, on=["ts_code", "signal_date"], how="left")
        result = result.merge(income, on=["ts_code", "signal_date"], how="left")
        result["is_financial_sector"] = result["industry"].fillna("").str.contains(
            "银行|证券|保险|金融|多元金融", regex=True
        )
        return _compute_quality_score(result)

    def next_ann_date_after(self, ts_code: str, date_text: str) -> Optional[str]:
        for ann_date in self.next_ann_dates_by_code.get(str(ts_code), ()):
            if ann_date > _date_str(date_text):
                return ann_date
        return None


def _frame_by_code(df: pd.DataFrame) -> Dict[str, pd.DataFrame]:
    if df is None or df.empty or "ts_code" not in df.columns:
        return {}
    return {str(ts_code): group.copy() for ts_code, group in df.groupby("ts_code", sort=False)}


def _concat_code_frames(
    frames_by_code: Dict[str, pd.DataFrame],
    codes: set[str],
    template: pd.DataFrame,
) -> pd.DataFrame:
    if not codes:
        return template.iloc[0:0].copy() if template is not None else pd.DataFrame()
    frames = [frames_by_code[code] for code in codes if code in frames_by_code]
    if not frames:
        return template.iloc[0:0].copy() if template is not None else pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def _ann_dates_by_code(*sources: pd.DataFrame) -> Dict[str, tuple[str, ...]]:
    dates_by_code: dict[str, set[str]] = {}
    for source in sources:
        if source is None or source.empty or "ts_code" not in source.columns or "ann_date" not in source.columns:
            continue
        view = source[["ts_code", "ann_date"]].dropna().copy()
        if view.empty:
            continue
        view["ann_date"] = view["ann_date"].map(_date_str)
        for ts_code, group in view.groupby("ts_code", sort=False):
            dates_by_code.setdefault(str(ts_code), set()).update(group["ann_date"].dropna().tolist())
    return {ts_code: tuple(sorted(dates)) for ts_code, dates in dates_by_code.items()}


def _next_quality_retry_date(
    filtered: pd.Series,
    params: CycleTradingParams,
    quality_cache: Optional[_CycleQualityCache],
) -> Optional[str]:
    if quality_cache is None or not params.use_quality_filter:
        return None
    if bool(filtered.get("cycle_trade_pass", False)):
        return None
    failure_stage = filtered.get("first_failure_stage")
    if failure_stage not in {
        "财务数据",
        "ROE",
        "营收同比",
        "利润同比",
        "现金流质量",
        "资产负债率",
        "亏损公司",
    }:
        return None
    next_ann_date = quality_cache.next_ann_date_after(
        str(filtered.get("ts_code")),
        str(filtered.get("signal_date")),
    )
    return next_ann_date if next_ann_date else ""


def _next_liquidity_retry_index(
    stock_prices: pd.DataFrame,
    *,
    start_index: int,
    filtered: pd.Series,
    params: CycleTradingParams,
) -> Optional[int]:
    if not params.use_liquidity_filter or params.liquidity_amount_yuan <= 0:
        return None
    if filtered.get("first_failure_stage") != "流动性":
        return None
    if "avg_amount_yuan" not in stock_prices.columns:
        return None
    buy_end = _date_str(params.buy_end)
    future = stock_prices.iloc[start_index:]
    if future.empty:
        return -1
    avg_amount = pd.to_numeric(future["avg_amount_yuan"], errors="coerce")
    pass_mask = (future["trade_date"] <= buy_end) & (avg_amount >= params.liquidity_amount_yuan)
    if not pass_mask.any():
        return -1
    return int(pass_mask[pass_mask].index[0])


def _find_cycle_exit(
    *,
    stock_prices: pd.DataFrame,
    buy_index: int,
    buy_price: float,
    params: CycleTradingParams,
) -> Dict[str, object]:
    holding = stock_prices.iloc[buy_index + 1 :].copy()
    holding = holding[holding["trade_date"] <= _date_str(params.trade_end)]
    if holding.empty:
        buy_row = stock_prices.iloc[buy_index]
        return {
            "exit_date": _date_str(buy_row["trade_date"]),
            "exit_price": float(buy_row["close_adj"]),
            "exit_reason": "缺少T+1数据盯市",
            "is_open": True,
        }

    if params.use_sell_confirmation and "sell_confirmation_ma" not in holding.columns:
        ma_window = _normalize_sell_confirmation_ma_window(params.sell_confirmation_ma_window)
        stock_prices = stock_prices.copy()
        stock_prices["sell_confirmation_ma"] = (
            stock_prices["close_adj"].rolling(ma_window, min_periods=ma_window).mean()
        )
        holding = holding.drop(columns=["sell_confirmation_ma"], errors="ignore").merge(
            stock_prices[["trade_date", "sell_confirmation_ma"]],
            on="trade_date",
            how="left",
        )

    holding = holding.reset_index(drop=True)
    take_price = buy_price * (1 + params.take_profit_pct / 100.0)
    stop_price = None if params.stop_loss_pct is None else buy_price * (1 - params.stop_loss_pct / 100.0)
    low = pd.to_numeric(holding["low_adj"], errors="coerce")
    high = pd.to_numeric(holding["high_adj"], errors="coerce")
    close = pd.to_numeric(holding["close_adj"], errors="coerce")
    open_ = pd.to_numeric(holding["open_adj"], errors="coerce")
    stop_hits = pd.Series(False, index=holding.index)
    if stop_price is not None:
        stop_hits = low <= stop_price

    if params.use_sell_confirmation:
        exit_hits = close >= take_price
    else:
        exit_hits = high >= take_price

    stop_pos = _first_true_position(stop_hits)
    exit_pos = _first_true_position(exit_hits)
    if stop_pos is not None and (exit_pos is None or stop_pos <= exit_pos):
        row = holding.iloc[stop_pos]
        return {
            "exit_date": _date_str(row["trade_date"]),
            "exit_price": float(min(float(open_.iloc[stop_pos]), stop_price)),
            "exit_reason": "止损",
            "is_open": False,
        }
    if exit_pos is not None:
        row = holding.iloc[exit_pos]
        if params.use_sell_confirmation:
            return {
                "exit_date": _date_str(row["trade_date"]),
                "exit_price": float(close.iloc[exit_pos]),
                "exit_reason": "止盈-收盘确认",
                "is_open": False,
            }
        return {
            "exit_date": _date_str(row["trade_date"]),
            "exit_price": float(max(float(open_.iloc[exit_pos]), take_price)),
            "exit_reason": "止盈",
            "is_open": False,
        }

    last = holding.tail(1).iloc[0]
    return {
        "exit_date": _date_str(last["trade_date"]),
        "exit_price": float(last["close_adj"]),
        "exit_reason": "未平仓盯市",
        "is_open": True,
    }


def _first_true_position(mask: pd.Series) -> Optional[int]:
    hits = mask.fillna(False).to_numpy().nonzero()[0]
    if len(hits) == 0:
        return None
    return int(hits[0])


def _cycle_trade_row(
    *,
    signal: pd.Series,
    buy_price: float,
    exit_info: Dict[str, object],
    cost_model: CostModel,
    params: CycleTradingParams,
    trade_round: int,
    previous_sell_date: Optional[str],
    cooling_start_date: Optional[str],
    cooling_end_date: Optional[str],
) -> Dict[str, object]:
    row_signal = signal.copy()
    row_signal["signal_date"] = signal["actual_buy_date"]
    row = _trade_row(
        signal=row_signal,
        buy_price=buy_price,
        exit_date=str(exit_info["exit_date"]),
        exit_price=float(exit_info["exit_price"]),
        exit_reason=str(exit_info["exit_reason"]),
        is_open=bool(exit_info["is_open"]),
        cost_model=cost_model,
    )
    row.update(
        {
            "stock_trade_round": trade_round,
            "is_repeat_trade": trade_round > 1,
            "rolling_observation_high": signal.get("rolling_observation_high"),
            "buy_signal_date": signal.get("buy_signal_date"),
            "entry_confirm_date": signal.get("entry_confirm_date"),
            "entry_confirm_mode": signal.get("entry_confirm_mode"),
            "actual_buy_date": signal.get("actual_buy_date"),
            "actual_buy_price": signal.get("actual_buy_price"),
            "signal_wait_days": signal.get("signal_wait_days"),
            "previous_sell_date": previous_sell_date,
            "cooling_start_date": cooling_start_date,
            "cooling_end_date": cooling_end_date,
            "sell_signal_date": str(exit_info["exit_date"]),
            "actual_sell_date": str(exit_info["exit_date"]),
            "actual_sell_price": float(exit_info["exit_price"]),
            "exit_type": "mark_to_market" if bool(exit_info["is_open"]) else "sell",
            "trade_return_pct": row["net_return"],
            "trade_profit": row["net_pnl"],
            "use_sell_confirmation": params.use_sell_confirmation,
            "sell_confirmation_ma_window": params.sell_confirmation_ma_window,
            "sell_confirmation_pullback_pct": params.sell_confirmation_pullback_pct,
        }
    )
    return row


def _confirmation_index(
    stock_prices: pd.DataFrame,
    *,
    start_index: int,
    locked_trigger_price: float,
    params: CycleTradingParams,
    ma_window: Optional[int],
) -> Optional[int]:
    if ma_window is None:
        return start_index
    buy_end = _date_str(params.buy_end)
    for idx in range(start_index, len(stock_prices)):
        row = stock_prices.iloc[idx]
        if _date_str(row["trade_date"]) > buy_end:
            return None
        ma_value = row.get("buy_ma_value")
        if pd.isna(ma_value) or float(row["close_adj"]) <= float(ma_value):
            continue
        if params.entry_confirm_mode == "strict" and float(row["low_adj"]) > locked_trigger_price:
            continue
        return idx
    return None


def _add_cycle_price_features(
    stock_prices: pd.DataFrame,
    params: CycleTradingParams,
) -> pd.DataFrame:
    df = stock_prices.sort_values("trade_date").reset_index(drop=True).copy()
    dates = pd.to_datetime(df["trade_date"], format="%Y%m%d", errors="coerce")
    closes = pd.to_numeric(df["close_adj"], errors="coerce")
    window_days = max(1, int(float(params.observation_years) * 365))
    high_values = [pd.NA] * len(df)
    high_dates = [pd.NA] * len(df)
    candidates: deque[tuple[int, pd.Timestamp, float]] = deque()

    for index, current_date in enumerate(dates):
        if pd.isna(current_date):
            continue
        cutoff = current_date - pd.Timedelta(days=window_days)
        while candidates and candidates[0][1] < cutoff:
            candidates.popleft()
        if candidates:
            high_values[index] = candidates[0][2]
            high_dates[index] = _date_str(df.loc[candidates[0][0], "trade_date"])
        close_value = closes.iloc[index]
        if pd.isna(close_value):
            continue
        while candidates and candidates[-1][2] < float(close_value):
            candidates.pop()
        candidates.append((index, current_date, float(close_value)))

    df["rolling_observation_high"] = high_values
    df["rolling_observation_high_date"] = high_dates
    df["cycle_trigger_price"] = (
        pd.to_numeric(df["rolling_observation_high"], errors="coerce")
        * float(params.x_pct)
        / 100.0
    )
    ma_window = _normalize_buy_ma_window(params.buy_ma_window)
    if ma_window is None:
        df["buy_ma_value"] = pd.NA
    else:
        df["buy_ma_value"] = closes.rolling(ma_window, min_periods=ma_window).mean()

    min_periods = min(20, max(1, int(params.liquidity_window)))
    amount_yuan = (
        pd.to_numeric(df["amount_yuan"], errors="coerce")
        if "amount_yuan" in df.columns
        else pd.Series(float("nan"), index=df.index)
    )
    df["avg_amount_yuan"] = (
        amount_yuan.shift(1)
        .rolling(int(params.liquidity_window), min_periods=min_periods)
        .mean()
    )
    if params.use_sell_confirmation:
        sell_ma_window = _normalize_sell_confirmation_ma_window(params.sell_confirmation_ma_window)
        df["sell_confirmation_ma"] = closes.rolling(
            sell_ma_window,
            min_periods=sell_ma_window,
        ).mean()
    return df


def _rolling_observation(
    stock_prices: pd.DataFrame,
    index: int,
    params: CycleTradingParams,
) -> Optional[tuple[float, str]]:
    current_date = pd.to_datetime(_date_str(stock_prices.iloc[index]["trade_date"]), format="%Y%m%d")
    start_date = current_date - pd.Timedelta(days=int(params.observation_years) * 365)
    prior = stock_prices.iloc[:index].copy()
    prior_dates = pd.to_datetime(prior["trade_date"], format="%Y%m%d")
    window = prior[(prior_dates >= start_date) & (prior_dates < current_date)]
    if window.empty:
        return None
    high_idx = pd.to_numeric(window["close_adj"], errors="coerce").idxmax()
    if pd.isna(high_idx):
        return None
    high_row = window.loc[high_idx]
    return float(high_row["close_adj"]), _date_str(high_row["trade_date"])


def _stock_eligibility_start_date(
    stock_info: pd.Series,
    params: CycleTradingParams,
) -> Optional[str]:
    list_date = stock_info.get("list_date")
    if pd.isna(list_date) or not list_date:
        return None
    eligible_date = pd.to_datetime(_date_str(list_date), format="%Y%m%d") + pd.Timedelta(
        days=int(params.min_listing_days)
    )
    return eligible_date.strftime("%Y%m%d")


def _cooling_end_date(stock_prices: pd.DataFrame, sell_date: str, cooling_days: int) -> str:
    if cooling_days <= 0:
        return sell_date
    future = stock_prices[stock_prices["trade_date"] > sell_date]
    if future.empty:
        return sell_date
    offset = min(cooling_days - 1, len(future) - 1)
    return _date_str(future.iloc[offset]["trade_date"])


def _next_date_after_cooling(cooling_end_date: str) -> str:
    parsed = pd.to_datetime(cooling_end_date, format="%Y%m%d") + pd.Timedelta(days=1)
    return parsed.strftime("%Y%m%d")


def _first_index_on_or_after(stock_prices: pd.DataFrame, date_text: str) -> Optional[int]:
    matches = stock_prices.index[stock_prices["trade_date"] >= _date_str(date_text)]
    if len(matches) == 0:
        return None
    return int(matches[0])


def _cycle_observation_stock_count(
    prices: pd.DataFrame,
    universe: list[str],
    params: CycleTradingParams,
) -> int:
    buy_start = _date_str(params.buy_start)
    prior = prices[(prices["ts_code"].isin(universe)) & (prices["trade_date"] < buy_start)]
    return int(prior["ts_code"].nunique()) if not prior.empty else 0


def _compat_backtest_params(params: CycleTradingParams) -> BacktestParams:
    start = (
        pd.to_datetime(_date_str(params.buy_start), format="%Y%m%d")
        - pd.Timedelta(days=int(params.observation_years) * 365)
    ).strftime("%Y%m%d")
    return BacktestParams(
        observation_start=start,
        observation_end=_date_str(params.buy_start),
        buy_start=params.buy_start,
        buy_end=params.buy_end,
        trade_end=params.trade_end,
        x_pct=params.x_pct,
        take_profit_pct=params.take_profit_pct,
        stop_loss_pct=params.stop_loss_pct,
        min_listing_days=params.min_listing_days,
        liquidity_window=params.liquidity_window,
        liquidity_amount_yuan=params.liquidity_amount_yuan,
        amount_unit=params.amount_unit,
        exclude_st=params.exclude_st,
        exclude_bj=params.exclude_bj,
        use_liquidity_filter=params.use_liquidity_filter,
        use_quality_filter=params.use_quality_filter,
        buy_ma_window=params.buy_ma_window,
        use_sell_confirmation=params.use_sell_confirmation,
        sell_confirmation_ma_window=params.sell_confirmation_ma_window,
        sell_confirmation_pullback_pct=params.sell_confirmation_pullback_pct,
        limit_tolerance_pct=params.limit_tolerance_pct,
        benchmark_codes=params.benchmark_codes,
    )


def _cycle_result(
    trades: pd.DataFrame,
    signals: pd.DataFrame,
    logs: pd.DataFrame,
    params: CycleTradingParams,
    reason: str = "",
    historical_name_complete: bool = False,
) -> BacktestResult:
    if reason:
        logs = pd.DataFrame([{"stage": "数据", "reason": reason, "count": 0}])
    equity_curve = _build_equity_curve(trades)
    return BacktestResult(
        layer="cycle",
        layer_label="循环交易",
        trades=trades,
        signals=signals,
        funnel=pd.DataFrame(),
        logs=logs,
        metrics=_summarize_trades(trades, equity_curve, params),
        equity_curve=equity_curve,
        methodology={
            "historical_name_complete": historical_name_complete,
            "dynamic_listing_eligibility": True,
            "min_listing_days": params.min_listing_days,
        },
    )


def _validate_params(params: CycleTradingParams) -> None:
    _normalize_buy_ma_window(params.buy_ma_window)
    if params.entry_confirm_mode not in ("loose", "strict"):
        raise ValueError("entry_confirm_mode must be loose or strict")
    if params.observation_years <= 0:
        raise ValueError("observation_years must be positive")
    if params.cooling_days < 0:
        raise ValueError("cooling_days cannot be negative")
    if params.max_trades_per_stock <= 0:
        raise ValueError("max_trades_per_stock must be positive")
    if params.max_trades_per_stock_per_year <= 0:
        raise ValueError("max_trades_per_stock_per_year must be positive")


def _validate_process_count(process_count: int) -> None:
    if process_count not in (1, 2, 3, 4):
        raise ValueError("process_count must be one of 1, 2, 3, 4")
