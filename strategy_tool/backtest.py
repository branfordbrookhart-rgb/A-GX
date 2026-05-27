from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import pandas as pd

from .calculations import annualized_return, period_days
from .models import (
    BacktestParams,
    BacktestResult,
    CostModel,
    DataBundle,
    QualityThresholds,
)


LAYER_LABELS = {
    "price": "纯价格回撤",
    "liquidity": "价格+流动性",
    "quality": "价格+流动性+财务质量",
    "full": "完整止盈止损",
}

ProgressCallback = Callable[[Dict[str, Any]], None]


@dataclass
class BacktestContext:
    prices: pd.DataFrame
    stock_basic: pd.DataFrame
    all_count: int
    basic_count: int
    qualified_count: int
    obs_count: int
    signals: pd.DataFrame
    basic_rejections: pd.DataFrame
    historical_name_complete: bool = False
    empty_reason: str = ""


def run_decomposition(
    data: DataBundle,
    params: BacktestParams,
    thresholds: Optional[QualityThresholds] = None,
    cost_model: Optional[CostModel] = None,
    progress: Optional[ProgressCallback] = None,
) -> Dict[str, BacktestResult]:
    """Run the four strategy layers used for contribution analysis."""
    thresholds = thresholds or QualityThresholds()
    cost_model = cost_model or CostModel()
    context = _build_backtest_context(data, params, thresholds, progress=progress)
    results: Dict[str, BacktestResult] = {}
    for layer in ("price", "liquidity", "quality", "full"):
        results[layer] = _result_from_context(
            context=context,
            params=params,
            cost_model=cost_model,
            layer=layer,
            progress=None,
        )
    return results


def run_backtest(
    data: DataBundle,
    params: BacktestParams,
    thresholds: Optional[QualityThresholds] = None,
    cost_model: Optional[CostModel] = None,
    layer: str = "full",
    progress: Optional[ProgressCallback] = None,
) -> BacktestResult:
    if layer not in LAYER_LABELS:
        raise ValueError(f"Unknown layer: {layer}")
    thresholds = thresholds or QualityThresholds()
    cost_model = cost_model or CostModel()

    context = _build_backtest_context(data, params, thresholds, progress=progress)
    return _result_from_context(
        context=context,
        params=params,
        cost_model=cost_model,
        layer=layer,
        progress=progress,
    )


def _build_backtest_context(
    data: DataBundle,
    params: BacktestParams,
    thresholds: QualityThresholds,
    progress: Optional[ProgressCallback] = None,
) -> BacktestContext:
    total_steps = 9
    _emit_backtest_progress(progress, "整理行情数据", 0, total_steps)
    prices = _prepare_price_frame(data.prices, params)
    _emit_backtest_progress(progress, "准备股票基础信息", 1, total_steps)
    stock_basic = _prepare_stock_basic(data.stock_basic, prices)

    if prices.empty:
        return BacktestContext(
            prices=prices,
            stock_basic=stock_basic,
            all_count=0,
            basic_count=0,
            qualified_count=0,
            obs_count=0,
            signals=pd.DataFrame(),
            basic_rejections=pd.DataFrame(),
            historical_name_complete=bool(data.historical_name_complete),
            empty_reason="没有价格数据",
        )

    _emit_backtest_progress(progress, "基础股票池", 2, total_steps)
    universe, basic_rejections = _build_basic_universe(stock_basic, prices, params)
    qualified_universe, qualification_rejections = _build_qualification_universe(
        prices, universe, stock_basic, data.namechange, params
    )
    rejections = pd.concat(
        [basic_rejections, qualification_rejections], ignore_index=True
    )
    _emit_backtest_progress(progress, "观察期高点", 3, total_steps)
    obs_high = _build_observation_high(prices, qualified_universe, params)
    _emit_backtest_progress(progress, "股价回撤触发", 4, total_steps)
    signals = _build_price_signals(prices, obs_high, stock_basic, data.namechange, params)

    _emit_backtest_progress(progress, "流动性筛选", 5, total_steps)
    signals = _add_liquidity(prices, signals, params)
    _emit_backtest_progress(progress, "财务质量匹配", 6, total_steps)
    signals = _add_quality_snapshot(data, signals, stock_basic, thresholds, params)
    _emit_backtest_progress(progress, "逐项质量筛选", 7, total_steps)
    signals = _apply_sequential_filters(signals, params, thresholds)
    _emit_backtest_progress(progress, "可成交性检查", 8, total_steps)
    signals = _add_tradability(signals, params)

    return BacktestContext(
        prices=prices,
        stock_basic=stock_basic,
        all_count=_safe_nunique(stock_basic, "ts_code"),
        basic_count=len(universe),
        qualified_count=len(qualified_universe),
        obs_count=len(obs_high),
        signals=signals,
        basic_rejections=rejections,
        historical_name_complete=bool(data.historical_name_complete),
    )


def _result_from_context(
    context: BacktestContext,
    params: BacktestParams,
    cost_model: CostModel,
    layer: str,
    progress: Optional[ProgressCallback] = None,
) -> BacktestResult:
    if context.empty_reason:
        return _empty_result(layer, context.empty_reason)

    signals = context.signals
    logs = _build_logs(signals, layer, context.basic_rejections)
    final_signals = _select_layer_signals(signals, params, layer)
    use_stop_rules = layer == "full"
    trades = _simulate_trades(
        prices=context.prices,
        signals=final_signals,
        params=params,
        cost_model=cost_model,
        use_stop_rules=use_stop_rules,
        progress=progress,
    )
    _emit_backtest_progress(progress, "结果汇总", 9, 9)
    funnel = _build_funnel(
        all_count=context.all_count,
        basic_count=context.basic_count,
        qualified_count=context.qualified_count,
        obs_count=context.obs_count,
        signals=signals,
        final_count=len(trades),
    )
    equity_curve = _build_equity_curve(trades)
    metrics = _summarize_trades(trades, equity_curve, params)
    return BacktestResult(
        layer=layer,
        layer_label=LAYER_LABELS[layer],
        trades=trades,
        signals=signals,
        funnel=funnel,
        logs=logs,
        metrics=metrics,
        equity_curve=equity_curve,
        methodology={
            "historical_name_complete": context.historical_name_complete,
            "dynamic_listing_eligibility": True,
            "min_listing_days": params.min_listing_days,
        },
    )


def _empty_result(layer: str, reason: str) -> BacktestResult:
    logs = pd.DataFrame([{"stage": "数据", "reason": reason, "count": 0}])
    return BacktestResult(
        layer=layer,
        layer_label=LAYER_LABELS[layer],
        trades=pd.DataFrame(),
        signals=pd.DataFrame(),
        funnel=pd.DataFrame(),
        logs=logs,
        metrics=_empty_metrics(),
        equity_curve=pd.DataFrame(),
    )


def _emit_backtest_progress(
    progress: Optional[ProgressCallback],
    phase_label: str,
    completed: float,
    total: float,
    sub_completed: Optional[int] = None,
    sub_total: Optional[int] = None,
    item: Optional[str] = None,
) -> None:
    if not progress:
        return
    payload: Dict[str, Any] = {
        "phase_label": phase_label,
        "completed": completed,
        "total": total,
        "action": "running" if completed < total else "completed",
    }
    if sub_completed is not None and sub_total is not None:
        payload["sub_completed"] = sub_completed
        payload["sub_total"] = sub_total
    if item:
        payload["item"] = item
    progress(payload)


def _prepare_price_frame(prices: pd.DataFrame, params: BacktestParams) -> pd.DataFrame:
    if prices is None or prices.empty:
        return pd.DataFrame()
    start_date = min(_date_str(params.observation_start), _date_str(params.buy_start))
    end_date = _date_str(params.trade_end)
    trade_dates = _date_text_series(prices["trade_date"])
    mask = trade_dates.between(start_date, end_date)
    df = prices.loc[mask].copy()
    if df.empty:
        return pd.DataFrame()
    df["trade_date"] = trade_dates.loc[mask].values
    df = df.reset_index(drop=True)

    _apply_tushare_qfq_adjustment(df)

    if "amount" in df.columns:
        if params.amount_unit == "thousand_yuan":
            df["amount_yuan"] = df["amount"] * 1000.0
        else:
            df["amount_yuan"] = df["amount"]
    elif "amount_yuan" not in df.columns:
        df["amount_yuan"] = pd.NA

    return df


def _apply_tushare_qfq_adjustment(prices: pd.DataFrame) -> None:
    price_cols = [
        col
        for col in ("open", "high", "low", "close", "pre_close", "up_limit", "down_limit")
        if col in prices.columns
    ]
    if not price_cols:
        return

    prices["adj_ratio"] = 1.0
    if "adj_factor" in prices.columns and prices["adj_factor"].notna().any():
        for _, row_index in prices.groupby("ts_code", sort=False).groups.items():
            ordered = prices.loc[row_index].sort_values("trade_date", ascending=False).index
            factors = pd.to_numeric(prices.loc[ordered, "adj_factor"], errors="coerce").bfill()
            valid_factors = factors.dropna()
            if valid_factors.empty:
                continue
            anchor_factor = valid_factors.iloc[0]
            if anchor_factor == 0:
                continue
            prices.loc[ordered, "adj_ratio"] = (factors / anchor_factor).fillna(1.0).values

    for col in price_cols:
        prices[f"{col}_adj"] = (
            pd.to_numeric(prices[col], errors="coerce") * prices["adj_ratio"].fillna(1.0)
        )


def _date_text_series(series: pd.Series) -> pd.Series:
    if pd.api.types.is_datetime64_any_dtype(series):
        return series.dt.strftime("%Y%m%d")
    first_valid = series.dropna().head(1)
    if not first_valid.empty:
        first = first_valid.iloc[0]
        if isinstance(first, str) and "-" not in first and "/" not in first:
            return series
    return (
        series.astype(str)
        .str.replace("-", "", regex=False)
        .str.replace("/", "", regex=False)
        .str.slice(0, 8)
    )


def _prepare_stock_basic(stock_basic: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    if stock_basic is not None and not stock_basic.empty:
        df = stock_basic.copy()
        if "ts_code" not in df.columns:
            raise ValueError("stock_basic must contain ts_code")
        for col in ("name", "industry", "market", "list_status", "list_date", "delist_date"):
            if col not in df.columns:
                df[col] = pd.NA
        df["list_date"] = df["list_date"].map(_date_str_or_none)
        df["delist_date"] = df["delist_date"].map(_date_str_or_none)
        return df

    codes = sorted(prices["ts_code"].dropna().unique().tolist())
    return pd.DataFrame(
        {
            "ts_code": codes,
            "name": codes,
            "industry": "未知",
            "market": "未知",
            "list_status": "L",
            "list_date": "19900101",
            "delist_date": pd.NA,
        }
    )


def _build_basic_universe(
    stock_basic: pd.DataFrame,
    prices: pd.DataFrame,
    params: BacktestParams,
) -> tuple[List[str], pd.DataFrame]:
    df = stock_basic.copy()
    df["_basic_reject_stage"] = pd.NA
    df["_basic_reject_reason"] = pd.NA
    active = pd.Series(True, index=df.index)

    def reject(mask: pd.Series, reason: str) -> None:
        nonlocal active
        failed = active & mask.fillna(False)
        if failed.any():
            df.loc[failed, "_basic_reject_stage"] = "基础股票池"
            df.loc[failed, "_basic_reject_reason"] = reason
        active = active & ~failed

    if params.exclude_bj:
        reject(df["ts_code"].str.endswith(".BJ", na=False), "北交所股票已排除")

    available_codes = set(prices["ts_code"].dropna().unique().tolist())
    reject(~df["ts_code"].isin(available_codes), "本地行情数据缺失")

    accepted = df[active]
    rejected = df[~active].copy()
    if rejected.empty:
        rejection_log = pd.DataFrame(columns=["ts_code", "name", "stage", "reason"])
    else:
        rejection_log = rejected.rename(
            columns={
                "_basic_reject_stage": "stage",
                "_basic_reject_reason": "reason",
            }
        )
        rejection_log = rejection_log[["ts_code", "name", "stage", "reason"]]
    return sorted(accepted["ts_code"].dropna().unique().tolist()), rejection_log


def _build_qualification_universe(
    prices: pd.DataFrame,
    universe: Iterable[str],
    stock_basic: pd.DataFrame,
    namechange: pd.DataFrame,
    params: BacktestParams,
) -> tuple[List[str], pd.DataFrame]:
    codes = set(str(code) for code in universe)
    candidates = prices[
        prices["ts_code"].astype(str).isin(codes)
        & prices["trade_date"].between(_date_str(params.buy_start), _date_str(params.buy_end))
    ][["ts_code", "trade_date"]].drop_duplicates()
    evaluated = _add_point_in_time_eligibility(
        candidates, stock_basic, namechange, params, "trade_date"
    )
    qualified = (
        sorted(evaluated.loc[evaluated["eligibility_pass"], "ts_code"].astype(str).unique().tolist())
        if not evaluated.empty
        else []
    )
    failed_codes = codes - set(qualified)
    if not failed_codes:
        return qualified, pd.DataFrame(columns=["ts_code", "name", "stage", "reason"])
    info = stock_basic[stock_basic["ts_code"].astype(str).isin(failed_codes)].copy()
    rows = []
    buy_end = pd.to_datetime(_date_str(params.buy_end), format="%Y%m%d")
    for row in info.to_dict("records"):
        ts_code = str(row.get("ts_code"))
        list_date = pd.to_datetime(row.get("list_date"), format="%Y%m%d", errors="coerce")
        eligible_date = (
            list_date + pd.Timedelta(days=params.min_listing_days)
            if pd.notna(list_date)
            else pd.NaT
        )
        stock_rows = evaluated[evaluated["ts_code"].astype(str).eq(ts_code)]
        if pd.isna(eligible_date) or eligible_date > buy_end:
            reason = f"买入期结束前上市未满 {params.min_listing_days} 天"
        elif stock_rows.empty or not stock_rows["date_range_pass"].fillna(False).any():
            reason = "买入期内已退市或没有可交易日期"
        elif params.exclude_st and not stock_rows["eligibility_pass"].fillna(False).any():
            reason = "买入期内仅处于 ST、*ST 或退市名称状态"
        else:
            reason = "买入期内已退市或没有可交易日期"
        rows.append({"ts_code": ts_code, "name": row.get("name"), "stage": "上市资格", "reason": reason})
    return qualified, pd.DataFrame(rows, columns=["ts_code", "name", "stage", "reason"])


def _add_point_in_time_eligibility(
    rows: pd.DataFrame,
    stock_basic: pd.DataFrame,
    namechange: pd.DataFrame,
    params: BacktestParams,
    date_col: str,
) -> pd.DataFrame:
    if rows is None or rows.empty:
        return rows.copy() if rows is not None else pd.DataFrame()
    out = rows.copy()
    metadata_cols = ["ts_code", "name", "list_date", "delist_date"]
    metadata = stock_basic[[col for col in metadata_cols if col in stock_basic.columns]].copy()
    existing = [col for col in metadata_cols if col != "ts_code" and col in out.columns]
    out = out.drop(columns=existing, errors="ignore").merge(metadata, on="ts_code", how="left")
    check_date = pd.to_datetime(out[date_col].map(_date_str), format="%Y%m%d", errors="coerce")
    list_date = pd.to_datetime(out["list_date"], format="%Y%m%d", errors="coerce")
    delist_date = pd.to_datetime(out.get("delist_date"), format="%Y%m%d", errors="coerce")
    eligible_date = list_date + pd.to_timedelta(params.min_listing_days, unit="D")
    out["listing_eligible_date"] = eligible_date.dt.strftime("%Y%m%d")
    out["status_check_date"] = out[date_col].map(_date_str)
    out["historical_name"] = out["name"]
    out["date_range_pass"] = (
        check_date.notna()
        & eligible_date.notna()
        & (check_date >= eligible_date)
        & (delist_date.isna() | (check_date <= delist_date))
    )
    if namechange is not None and not namechange.empty and {"ts_code", "name", "start_date"}.issubset(namechange.columns):
        intervals = namechange.copy()
        intervals["ts_code"] = intervals["ts_code"].astype(str)
        intervals["start_date"] = pd.to_datetime(intervals["start_date"], format="%Y%m%d", errors="coerce")
        intervals["end_date"] = pd.to_datetime(intervals.get("end_date"), format="%Y%m%d", errors="coerce")
        interval_groups = {
            code: group.sort_values("start_date")
            for code, group in intervals.groupby("ts_code", sort=False)
        }
        for code, indexes in out.groupby(out["ts_code"].astype(str), sort=False).groups.items():
            matches = interval_groups.get(code)
            if matches is None:
                continue
            dates = check_date.loc[indexes]
            for interval in matches.to_dict("records"):
                active = (
                    (pd.isna(interval["start_date"]) | (dates >= interval["start_date"]))
                    & (pd.isna(interval["end_date"]) | (dates <= interval["end_date"]))
                )
                if active.any():
                    out.loc[dates.index[active], "historical_name"] = interval["name"]
    st_pass = ~out["historical_name"].fillna("").str.contains(r"^\*?ST|退", regex=True)
    out["status_pass"] = st_pass if params.exclude_st else True
    out["eligibility_pass"] = out["date_range_pass"] & out["status_pass"]
    return out


def _build_observation_high(
    prices: pd.DataFrame,
    universe: Iterable[str],
    params: BacktestParams,
) -> pd.DataFrame:
    obs = prices[
        prices["ts_code"].isin(universe)
        & prices["trade_date"].between(_date_str(params.observation_start), _date_str(params.observation_end))
    ].copy()
    if obs.empty:
        return pd.DataFrame(columns=["ts_code", "observation_high", "observation_high_date"])

    idx = obs.groupby("ts_code")["close_adj"].idxmax()
    high = obs.loc[idx, ["ts_code", "trade_date", "close_adj"]].rename(
        columns={"trade_date": "observation_high_date", "close_adj": "observation_high"}
    )
    high = high.dropna(subset=["observation_high"])
    return high.reset_index(drop=True)


def _build_price_signals(
    prices: pd.DataFrame,
    obs_high: pd.DataFrame,
    stock_basic: pd.DataFrame,
    namechange: pd.DataFrame,
    params: BacktestParams,
) -> pd.DataFrame:
    if obs_high.empty:
        return pd.DataFrame()
    ma_window = _normalize_buy_ma_window(params.buy_ma_window)
    buy = prices[
        prices["trade_date"].between(_date_str(params.buy_start), _date_str(params.buy_end))
    ].copy()
    buy = buy.merge(obs_high, on="ts_code", how="inner")
    buy = _add_point_in_time_eligibility(buy, stock_basic, namechange, params, "trade_date")
    buy = buy[buy["eligibility_pass"]].copy()
    buy["trigger_price"] = buy["observation_high"] * params.x_pct / 100.0
    buy = buy[buy["low_adj"] <= buy["trigger_price"]]
    if buy.empty:
        return pd.DataFrame()

    first_touch = (
        buy.sort_values(["ts_code", "trade_date"])
        .groupby("ts_code")
        .head(1)
        .reset_index(drop=True)
    )
    first_touch["first_touch_date"] = first_touch["trade_date"]

    if ma_window is None:
        result_source = first_touch.copy()
        result_source["signal_date"] = result_source["first_touch_date"]
        result_source["buy_price"] = result_source[["open_adj", "trigger_price"]].min(axis=1)
        result_source["ma_pass"] = True
        result_source["buy_ma_window"] = pd.NA
        result_source["buy_ma_value"] = pd.NA
    else:
        result_source = _apply_ma_confirmation(
            prices, first_touch, params, ma_window, stock_basic, namechange
        )

    keep_cols = [
        "ts_code",
        "signal_date",
        "first_touch_date",
        "ma_pass",
        "buy_ma_window",
        "buy_ma_value",
        "observation_high",
        "observation_high_date",
        "trigger_price",
        "buy_price",
        "open_adj",
        "high_adj",
        "low_adj",
        "close_adj",
        "down_limit_adj",
        "amount_yuan",
        "listing_eligible_date",
        "status_check_date",
        "historical_name",
    ]
    cols = [col for col in keep_cols if col in result_source.columns]
    result = result_source[cols].copy()
    result = result.merge(
        stock_basic[["ts_code", "name", "industry", "market"]],
        on="ts_code",
        how="left",
    )
    return result


def _normalize_buy_ma_window(value: Optional[int]) -> Optional[int]:
    if value is None or pd.isna(value):
        return None
    window = int(value)
    if window not in (5, 10, 30):
        raise ValueError("buy_ma_window must be one of None, 5, 10, or 30")
    return window


def _apply_ma_confirmation(
    prices: pd.DataFrame,
    first_touch: pd.DataFrame,
    params: BacktestParams,
    ma_window: int,
    stock_basic: pd.DataFrame,
    namechange: pd.DataFrame,
) -> pd.DataFrame:
    price_view = prices.sort_values(["ts_code", "trade_date"]).copy()
    price_view["trade_index"] = price_view.groupby("ts_code").cumcount()
    price_view["buy_ma_value"] = (
        price_view.groupby("ts_code")["close_adj"]
        .transform(lambda series: series.rolling(ma_window, min_periods=ma_window).mean())
    )

    touch_cols = [
        "ts_code",
        "first_touch_date",
        "observation_high",
        "observation_high_date",
        "trigger_price",
    ]
    touch = first_touch[touch_cols].copy()
    touch_indices = price_view[["ts_code", "trade_date", "trade_index"]].rename(
        columns={"trade_date": "first_touch_date", "trade_index": "first_touch_index"}
    )
    touch = touch.merge(touch_indices, on=["ts_code", "first_touch_date"], how="left")

    candidates = price_view.merge(touch, on="ts_code", how="inner")
    candidates = candidates[
        (candidates["trade_date"] >= candidates["first_touch_date"])
        & (candidates["trade_date"] <= _date_str(params.buy_end))
    ].copy()
    candidates = _add_point_in_time_eligibility(
        candidates, stock_basic, namechange, params, "trade_date"
    )
    candidates = candidates[candidates["eligibility_pass"]].copy()
    candidates["ma_confirmed"] = (
        pd.to_numeric(candidates["close_adj"], errors="coerce")
        > pd.to_numeric(candidates["buy_ma_value"], errors="coerce")
    )
    candidates["price_touched_again"] = (
        pd.to_numeric(candidates["low_adj"], errors="coerce")
        <= pd.to_numeric(candidates["trigger_price"], errors="coerce")
    )
    confirmed = (
        candidates[candidates["price_touched_again"] & candidates["ma_confirmed"]]
        .sort_values(["ts_code", "trade_date"])
        .groupby("ts_code")
        .head(1)
    )

    if confirmed.empty:
        confirmed_view = pd.DataFrame(
            columns=["ts_code", "signal_date", "buy_price", "buy_ma_value", "confirm_trade_index"]
        )
    else:
        confirmed_view = confirmed[
            ["ts_code", "trade_date", "open_adj", "trigger_price", "buy_ma_value", "trade_index"]
        ].rename(
            columns={
                "trade_date": "signal_date",
                "trade_index": "confirm_trade_index",
            }
        )
        confirmed_view["buy_price"] = confirmed_view[["open_adj", "trigger_price"]].min(axis=1)
        confirmed_view = confirmed_view.drop(columns=["open_adj", "trigger_price"])
        confirmed_view = _add_point_in_time_eligibility(
            confirmed_view.rename(columns={"signal_date": "trade_date"}),
            stock_basic,
            namechange,
            params,
            "trade_date",
        ).rename(columns={"trade_date": "signal_date"})

    audit_cols = ["listing_eligible_date", "status_check_date", "historical_name", "eligibility_pass"]
    result = first_touch.drop(columns=audit_cols, errors="ignore").merge(
        touch[["ts_code", "first_touch_index"]],
        on="ts_code",
        how="left",
    ).merge(confirmed_view, on="ts_code", how="left")
    result["signal_date"] = result["signal_date"].fillna(result["first_touch_date"])
    result["ma_pass"] = result["confirm_trade_index"].notna()
    result["buy_ma_window"] = ma_window

    actual_rows = price_view[
        [
            "ts_code",
            "trade_date",
            "open_adj",
            "high_adj",
            "low_adj",
            "close_adj",
            "down_limit_adj",
            "amount_yuan",
        ]
    ].rename(columns={"trade_date": "signal_date"})
    result = result.drop(
        columns=[
            col
            for col in ("open_adj", "high_adj", "low_adj", "close_adj", "down_limit_adj", "amount_yuan")
            if col in result.columns
        ]
    )
    result = result.merge(actual_rows, on=["ts_code", "signal_date"], how="left")
    return result


def _add_liquidity(
    prices: pd.DataFrame,
    signals: pd.DataFrame,
    params: BacktestParams,
) -> pd.DataFrame:
    if signals.empty:
        return signals
    signal_codes = set(signals["ts_code"].dropna().astype(str).unique().tolist())
    df = prices[prices["ts_code"].isin(signal_codes)].sort_values(["ts_code", "trade_date"]).copy()
    min_periods = min(20, max(1, params.liquidity_window))
    df["avg_amount_yuan"] = (
        df.groupby("ts_code")["amount_yuan"]
        .transform(lambda series: series.shift(1).rolling(params.liquidity_window, min_periods=min_periods).mean())
    )
    signals = signals.merge(
        df[["ts_code", "trade_date", "avg_amount_yuan"]],
        left_on=["ts_code", "signal_date"],
        right_on=["ts_code", "trade_date"],
        how="left",
    ).drop(columns=["trade_date"])
    if params.liquidity_amount_yuan <= 0:
        signals["liquidity_pass"] = True
    else:
        signals["liquidity_pass"] = signals["avg_amount_yuan"] >= params.liquidity_amount_yuan
    signals["liquidity_pass"] = signals["liquidity_pass"].fillna(False)
    return signals


def _add_quality_snapshot(
    data: DataBundle,
    signals: pd.DataFrame,
    stock_basic: pd.DataFrame,
    thresholds: QualityThresholds,
    params: BacktestParams,
) -> pd.DataFrame:
    if signals.empty:
        return signals
    result = signals.copy()
    match_mask = result["ma_pass"].fillna(False) if "ma_pass" in result.columns else pd.Series(True, index=result.index)
    if params.use_liquidity_filter and "liquidity_pass" in result.columns:
        match_mask = match_mask & result["liquidity_pass"].fillna(False)
    signal_dates = result.loc[match_mask, ["ts_code", "signal_date"]]
    signal_codes = set(signal_dates["ts_code"].dropna().astype(str).unique().tolist())
    financial = _latest_records_by_signal(
        _normalize_financial_frame(_filter_source_codes(data.fina_indicator, signal_codes)),
        signal_dates,
        "ann_date",
        prefix="fin_",
    )
    valuation = _latest_daily_basic_by_signal(data.daily_basic, signal_dates)
    income = _latest_records_by_signal(
        _normalize_income_frame(_filter_source_codes(data.income, signal_codes)),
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
    result = _compute_quality_score(result)
    return result


def _filter_source_codes(df: pd.DataFrame, codes: set[str]) -> pd.DataFrame:
    if df is None:
        return pd.DataFrame()
    if df.empty or "ts_code" not in df.columns:
        return df
    if not codes:
        return pd.DataFrame(columns=df.columns)
    return df[df["ts_code"].isin(codes)].copy()


def _normalize_financial_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["ts_code", "ann_date"])
    out = df.copy()
    out["ann_date"] = out["ann_date"].map(_date_str)
    aliases = {
        "roe": ("roe", "q_roe", "roe_dt"),
        "revenue_yoy": ("revenue_yoy", "tr_yoy", "or_yoy"),
        "profit_yoy": ("profit_yoy", "netprofit_yoy", "dt_netprofit_yoy"),
        "ocf_to_profit": ("ocf_to_profit",),
        "debt_to_assets": ("debt_to_assets",),
        "grossprofit_margin": ("grossprofit_margin", "grossprofit_margin_q"),
        "netprofit_margin": ("netprofit_margin",),
    }
    for target, names in aliases.items():
        if target not in out.columns:
            out[target] = _first_existing(out, names)
    return out


def _normalize_income_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["ts_code", "ann_date", "n_income_attr_p"])
    out = df.copy()
    if "ann_date" not in out.columns and "f_ann_date" in out.columns:
        out["ann_date"] = out["f_ann_date"]
    if "ann_date" not in out.columns:
        out["ann_date"] = pd.NA
    if "n_income_attr_p" not in out.columns:
        out["n_income_attr_p"] = pd.NA
    out["ann_date"] = out["ann_date"].map(_date_str_or_none)
    return out


def _normalize_daily_basic(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["ts_code", "trade_date"])
    out = df.copy()
    out["trade_date"] = out["trade_date"].map(_date_str)
    for col in ("pe_ttm", "pb", "total_mv", "circ_mv", "turnover_rate"):
        if col not in out.columns:
            out[col] = pd.NA
    return out


def _latest_daily_basic_by_signal(
    source: pd.DataFrame,
    signal_dates: pd.DataFrame,
) -> pd.DataFrame:
    base_cols = ["ts_code", "signal_date"]
    base = signal_dates[base_cols].drop_duplicates().copy()
    if base.empty:
        return base
    if source is None or source.empty or "ts_code" not in source.columns or "trade_date" not in source.columns:
        return base

    base["signal_date"] = _date_text_series(base["signal_date"])
    value_cols = ["trade_date", "pe_ttm", "pb", "total_mv", "circ_mv", "turnover_rate"]
    lookup = _daily_basic_lookup(source)
    lookup_index = pd.MultiIndex.from_frame(
        base[["ts_code", "signal_date"]].rename(columns={"signal_date": "trade_date"})
    )
    matched = lookup.reindex(lookup_index).reset_index(drop=True)
    result = pd.concat([base.reset_index(drop=True), matched], axis=1)

    missing = ~result["_matched_daily_basic"].eq(True)
    result = result.drop(columns=["_matched_daily_basic"])
    if missing.any():
        fallback = _latest_records_by_signal(
            _normalize_daily_basic(_filter_source_codes(source, set(result.loc[missing, "ts_code"]))),
            result.loc[missing, base_cols],
            "trade_date",
            prefix="val_",
        )
        result = result.merge(fallback, on=base_cols, how="left", suffixes=("", "_fallback"))
        for col in [f"val_{col}" for col in value_cols]:
            fallback_col = f"{col}_fallback"
            if fallback_col in result.columns:
                if result[fallback_col].notna().any():
                    fill_mask = result[col].isna() & result[fallback_col].notna()
                    result.loc[fill_mask, col] = result.loc[fill_mask, fallback_col]
                result = result.drop(columns=[fallback_col])
    return result.reset_index(drop=True)


def _daily_basic_lookup(source: pd.DataFrame) -> pd.DataFrame:
    cached = source.attrs.get("_daily_basic_lookup")
    if cached is not None:
        return cached
    trade_dates = _date_text_series(source["trade_date"])
    cols = ["pe_ttm", "pb", "total_mv", "circ_mv", "turnover_rate"]
    existing = [col for col in cols if col in source.columns]
    lookup = source[["ts_code", *existing]].copy()
    lookup["trade_date"] = trade_dates.values
    for col in cols:
        if col not in lookup.columns:
            lookup[col] = pd.NA
    lookup["val_trade_date"] = lookup["trade_date"]
    lookup["_matched_daily_basic"] = True
    lookup = lookup.set_index(["ts_code", "trade_date"])
    if not lookup.index.is_unique:
        lookup = lookup[~lookup.index.duplicated(keep="last")]
    lookup = lookup.rename(columns={col: f"val_{col}" for col in cols})
    lookup = lookup[["val_trade_date", *[f"val_{col}" for col in cols], "_matched_daily_basic"]]
    source.attrs["_daily_basic_lookup"] = lookup
    return lookup


def _first_existing(df: pd.DataFrame, names: Tuple[str, ...]) -> pd.Series:
    values = None
    for name in names:
        if name in df.columns:
            values = df[name] if values is None else values.combine_first(df[name])
    if values is None:
        return pd.Series(pd.NA, index=df.index, dtype="object")
    return values


def _latest_records_by_signal(
    source: pd.DataFrame,
    signal_dates: pd.DataFrame,
    date_col: str,
    prefix: str,
) -> pd.DataFrame:
    base_cols = ["ts_code", "signal_date"]
    base = signal_dates[base_cols].drop_duplicates().copy()
    if base.empty:
        return base
    if (
        source is None
        or source.empty
        or "ts_code" not in source.columns
        or date_col not in source.columns
    ):
        return base

    source = source.copy()
    codes = base["ts_code"].dropna().unique()
    source = source[source["ts_code"].isin(codes)].copy()
    if source.empty:
        return base

    max_signal_date = base["signal_date"].map(_date_str).max()
    source[date_col] = _date_text_series(source[date_col])
    if max_signal_date:
        source = source[source[date_col] <= max_signal_date]
        if source.empty:
            return base
    source["_source_dt"] = pd.to_datetime(source[date_col], format="%Y%m%d", errors="coerce")
    source = source[source["_source_dt"].notna()]
    if source.empty:
        return base

    base["signal_date"] = _date_text_series(base["signal_date"])
    base["_signal_dt"] = pd.to_datetime(base["signal_date"], format="%Y%m%d", errors="coerce")
    base["_order"] = range(len(base))

    source_cols = [col for col in source.columns if col not in ("ts_code", "_source_dt")]
    left = base.sort_values(["_signal_dt", "ts_code"], kind="mergesort").copy()
    right = source.sort_values(["_source_dt", "ts_code"], kind="mergesort").copy()
    merged = pd.merge_asof(
        left,
        right,
        left_on="_signal_dt",
        right_on="_source_dt",
        by="ts_code",
        direction="backward",
    ).sort_values("_order", kind="mergesort")
    prefixed_cols = {
        col: f"{prefix}{col}"
        for col in source_cols
        if col not in base_cols and col in merged.columns
    }
    result = merged[base_cols + list(prefixed_cols.keys())].rename(columns=prefixed_cols)
    return result.reset_index(drop=True)


def _apply_sequential_filters(
    signals: pd.DataFrame,
    params: BacktestParams,
    thresholds: QualityThresholds,
) -> pd.DataFrame:
    if signals.empty:
        return signals
    out = signals.copy()
    if "first_failure_stage" not in out.columns:
        out["first_failure_stage"] = pd.NA
    if "first_failure_reason" not in out.columns:
        out["first_failure_reason"] = pd.NA
    out["filter_pass"] = True

    eligibility_pass = (
        out["eligibility_pass"].fillna(False)
        if "eligibility_pass" in out.columns
        else pd.Series(True, index=out.index)
    )
    out["stage_eligibility_pass"] = eligibility_pass
    raw_ma_pass = out["ma_pass"].fillna(False) if "ma_pass" in out.columns else pd.Series(True, index=out.index)
    ma_pass = eligibility_pass & raw_ma_pass
    out["stage_ma_pass"] = ma_pass
    ma_failed = eligibility_pass & ~raw_ma_pass
    if ma_failed.any():
        out.loc[ma_failed & out["first_failure_stage"].isna(), "first_failure_stage"] = "均线过滤"
        out.loc[ma_failed & out["first_failure_reason"].isna(), "first_failure_reason"] = "均线未站上"

    active = ma_pass.copy()

    def reject(mask: pd.Series, stage: str, reason: str) -> None:
        nonlocal active
        failed = active & mask.reindex(out.index, fill_value=False).fillna(False)
        if failed.any():
            out.loc[failed, "first_failure_stage"] = stage
            out.loc[failed, "first_failure_reason"] = reason
        active = active & ~failed
        out[f"stage_{_stage_key(stage)}_pass"] = active

    if params.use_liquidity_filter:
        reject(~out["liquidity_pass"].fillna(False), "流动性", "近60日平均成交额低于阈值")
    else:
        out["stage_liquidity_pass"] = active

    roe = _numeric_col(out, "fin_roe")
    revenue_yoy = _numeric_col(out, "fin_revenue_yoy")
    profit_yoy = _numeric_col(out, "fin_profit_yoy")
    debt = _numeric_col(out, "fin_debt_to_assets")
    ocf = _numeric_col(out, "fin_ocf_to_profit")

    if params.use_quality_filter and thresholds.require_financial_snapshot:
        has_financial = roe.notna() | revenue_yoy.notna() | profit_yoy.notna()
        reject(~has_financial, "财务数据", "缺少信号日前已公告财务数据")
    else:
        out["stage_financial_pass"] = active

    if params.use_quality_filter:
        if thresholds.use_min_roe:
            reject(roe.notna() & (roe < thresholds.min_roe), "ROE", "ROE 低于阈值")
        else:
            out["stage_roe_pass"] = active
        if thresholds.use_min_revenue_yoy:
            reject(
                revenue_yoy.notna() & (revenue_yoy < thresholds.min_revenue_yoy),
                "营收同比",
                "营收同比低于阈值",
            )
        else:
            out["stage_revenue_pass"] = active
        if thresholds.use_min_profit_yoy:
            reject(
                profit_yoy.notna() & (profit_yoy < thresholds.min_profit_yoy),
                "利润同比",
                "利润同比低于阈值",
            )
        else:
            out["stage_profit_pass"] = active
        if thresholds.use_min_ocf_to_profit:
            reject(
                ocf.notna() & (ocf < thresholds.min_ocf_to_profit),
                "现金流质量",
                "现金流/利润低于阈值",
            )
        else:
            out["stage_ocf_pass"] = active
        if thresholds.use_max_debt_to_assets:
            non_financial = ~out["is_financial_sector"].fillna(False)
            reject(
                non_financial & debt.notna() & (debt > thresholds.max_debt_to_assets),
                "资产负债率",
                "资产负债率高于阈值",
            )
        else:
            out["stage_debt_pass"] = active
        if thresholds.exclude_loss_companies:
            loss_mask = _loss_company_mask(out)
            reject(loss_mask, "亏损公司", "归母净利润或 EPS 为负")
        else:
            out["stage_loss_pass"] = active
    else:
        for stage in ("ROE", "营收同比", "利润同比", "现金流质量", "资产负债率", "亏损公司"):
            out[f"stage_{_stage_key(stage)}_pass"] = active

    out["quality_pass"] = active.fillna(False)
    out["filter_pass"] = active.fillna(False)
    return out


def _stage_key(stage: str) -> str:
    return {
        "均线过滤": "ma",
        "流动性": "liquidity",
        "财务数据": "financial",
        "ROE": "roe",
        "营收同比": "revenue",
        "利润同比": "profit",
        "现金流质量": "ocf",
        "资产负债率": "debt",
        "亏损公司": "loss",
        "成交": "tradable",
    }.get(stage, stage)


def _loss_company_mask(
    out: pd.DataFrame,
    active_index: Optional[pd.Index] = None,
) -> pd.Series:
    index = active_index if active_index is not None else out.index
    parent_profit = _numeric_col_for_index(out, "income_n_income_attr_p", index)
    eps = _numeric_col_for_index(out, "fin_eps", index)
    dt_eps = _numeric_col_for_index(out, "fin_dt_eps", index)
    eps = eps.combine_first(dt_eps)
    if "loss_filter_source" not in out.columns:
        out["loss_filter_source"] = pd.NA
    if "loss_filter_value" not in out.columns:
        out["loss_filter_value"] = pd.NA
    out.loc[index, "loss_filter_source"] = "数据缺失"
    out.loc[parent_profit[parent_profit.notna()].index, "loss_filter_source"] = "归母净利润"
    out.loc[
        parent_profit[parent_profit.isna() & eps.notna()].index,
        "loss_filter_source",
    ] = "EPS兜底"
    out.loc[index, "loss_filter_value"] = parent_profit.combine_first(eps)
    return (parent_profit.notna() & (parent_profit <= 0)) | (
        parent_profit.isna() & eps.notna() & (eps <= 0)
    )


def _numeric_col_for_index(df: pd.DataFrame, col: str, index: pd.Index) -> pd.Series:
    if col not in df.columns:
        return pd.Series(float("nan"), index=index, dtype="float64")
    return pd.to_numeric(df.loc[index, col], errors="coerce")


def _compute_quality_pass(df: pd.DataFrame, thresholds: QualityThresholds) -> pd.DataFrame:
    out = df.copy()
    roe = _numeric_col(out, "fin_roe")
    revenue_yoy = _numeric_col(out, "fin_revenue_yoy")
    profit_yoy = _numeric_col(out, "fin_profit_yoy")
    debt = _numeric_col(out, "fin_debt_to_assets")
    ocf = _numeric_col(out, "fin_ocf_to_profit")

    has_financial = roe.notna() | revenue_yoy.notna() | profit_yoy.notna()
    quality_pass = has_financial | (not thresholds.require_financial_snapshot)
    if thresholds.use_min_roe:
        quality_pass &= roe.isna() | (roe >= thresholds.min_roe)
    if thresholds.use_min_revenue_yoy:
        quality_pass &= revenue_yoy.isna() | (revenue_yoy >= thresholds.min_revenue_yoy)
    if thresholds.use_min_profit_yoy:
        quality_pass &= profit_yoy.isna() | (profit_yoy >= thresholds.min_profit_yoy)
    if thresholds.use_min_ocf_to_profit:
        quality_pass &= ocf.isna() | (ocf >= thresholds.min_ocf_to_profit)
    if thresholds.use_max_debt_to_assets:
        non_financial = ~out["is_financial_sector"].fillna(False)
        quality_pass &= (~non_financial) | debt.isna() | (debt <= thresholds.max_debt_to_assets)
    if thresholds.exclude_loss_companies:
        quality_pass &= ~_loss_company_mask(out)

    out["quality_pass"] = quality_pass.fillna(False)
    return out


def _compute_quality_score(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    profitability_raw = _mean_numeric(
        out,
        ["fin_roe", "fin_grossprofit_margin", "fin_netprofit_margin"],
    )
    growth_raw = _mean_numeric(out, ["fin_revenue_yoy", "fin_profit_yoy"])
    out["profitability_score"] = _percent_rank(profitability_raw)
    out["growth_score"] = _percent_rank(growth_raw)

    pe = _numeric_col(out, "val_pe_ttm")
    pb = _numeric_col(out, "val_pb")
    out["pe_industry_pct"] = pe.groupby(out["industry"].fillna("未知")).rank(pct=True, ascending=True)
    out["pb_industry_pct"] = pb.groupby(out["industry"].fillna("未知")).rank(pct=True, ascending=True)
    valuation_pct = _mean_series([out["pe_industry_pct"], out["pb_industry_pct"]])
    out["valuation_score"] = ((1 - valuation_pct).clip(lower=0, upper=1) * 100).fillna(50)

    out["quality_score"] = (
        out["profitability_score"].fillna(50) * 0.40
        + out["growth_score"].fillna(50) * 0.30
        + out["valuation_score"].fillna(50) * 0.30
    )
    return out


def _mean_numeric(df: pd.DataFrame, cols: List[str]) -> pd.Series:
    existing = [pd.to_numeric(df[col], errors="coerce") for col in cols if col in df.columns]
    if not existing:
        return pd.Series(float("nan"), index=df.index, dtype="float64")
    return pd.concat(existing, axis=1).mean(axis=1, skipna=True)


def _numeric_col(df: pd.DataFrame, col: str) -> pd.Series:
    if col not in df.columns:
        return pd.Series(float("nan"), index=df.index, dtype="float64")
    return pd.to_numeric(df[col], errors="coerce")


def _mean_series(series_list: List[pd.Series]) -> pd.Series:
    existing = [series for series in series_list if series is not None]
    if not existing:
        return pd.Series(dtype="float64")
    return pd.concat(existing, axis=1).mean(axis=1, skipna=True)


def _percent_rank(series: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(series, errors="coerce")
    if numeric.notna().sum() == 0:
        return pd.Series(50.0, index=series.index)
    return numeric.rank(pct=True, ascending=True) * 100.0


def _add_tradability(signals: pd.DataFrame, params: BacktestParams) -> pd.DataFrame:
    if signals.empty:
        return signals
    out = signals.copy()
    if "down_limit_adj" in out.columns:
        down_limit = pd.to_numeric(out["down_limit_adj"], errors="coerce")
        check_price = pd.to_numeric(out["trigger_price"], errors="coerce")
        if "buy_ma_window" in out.columns and "buy_price" in out.columns:
            ma_enabled = out["buy_ma_window"].notna()
            check_price = check_price.mask(
                ma_enabled,
                pd.to_numeric(out["buy_price"], errors="coerce"),
            )
        out["limit_blocked"] = (
            down_limit.notna()
            & (check_price <= down_limit * (1 + params.limit_tolerance_pct))
        )
    else:
        out["limit_blocked"] = False
    out["tradable_pass"] = ~out["limit_blocked"].fillna(False)
    active = out["quality_pass"].fillna(False) if "quality_pass" in out.columns else pd.Series(True, index=out.index)
    out["stage_tradable_pass"] = active & out["tradable_pass"]
    failed = active & ~out["tradable_pass"] & out["first_failure_stage"].isna()
    if failed.any():
        out.loc[failed, "first_failure_stage"] = "成交"
        out.loc[failed, "first_failure_reason"] = "跌停或接近跌停，视为不可成交"
    return out


def _select_layer_signals(
    signals: pd.DataFrame,
    params: BacktestParams,
    layer: str,
) -> pd.DataFrame:
    if signals.empty:
        return signals
    selected = signals[signals["tradable_pass"]].copy()
    if "ma_pass" in selected.columns:
        selected = selected[selected["ma_pass"]]
    if layer in ("liquidity", "quality", "full") and params.use_liquidity_filter:
        selected = selected[selected["liquidity_pass"]]
    if layer in ("quality", "full") and params.use_quality_filter:
        selected = selected[selected["quality_pass"]]
    return selected.sort_values(["signal_date", "quality_score"], ascending=[True, False])


def _simulate_trades(
    prices: pd.DataFrame,
    signals: pd.DataFrame,
    params: BacktestParams,
    cost_model: CostModel,
    use_stop_rules: bool,
    progress: Optional[ProgressCallback] = None,
) -> pd.DataFrame:
    if signals.empty:
        return pd.DataFrame()
    exits = _build_exit_plan(prices, signals, params, use_stop_rules)
    if not exits:
        return pd.DataFrame()
    rows = []
    total = len(signals)
    for index, (_, signal) in enumerate(signals.iterrows(), start=1):
        if index == 1 or index == total or index % 25 == 0:
            _emit_backtest_progress(
                progress,
                "交易模拟",
                8,
                9,
                sub_completed=index,
                sub_total=total,
                item=str(signal.get("ts_code", "")),
            )
        exit_info = exits.get(index - 1)
        if exit_info is None:
            continue
        buy_price = float(signal["buy_price"])
        row = _trade_row(
            signal=signal,
            buy_price=buy_price,
            exit_date=exit_info["exit_date"],
            exit_price=exit_info["exit_price"],
            exit_reason=exit_info["exit_reason"],
            is_open=exit_info["is_open"],
            cost_model=cost_model,
        )
        row.update(
            {
                "use_sell_confirmation": params.use_sell_confirmation,
                "sell_confirmation_ma_window": params.sell_confirmation_ma_window,
                "sell_confirmation_pullback_pct": params.sell_confirmation_pullback_pct,
            }
        )
        rows.append(row)
    return pd.DataFrame(rows)


def _build_exit_plan(
    prices: pd.DataFrame,
    signals: pd.DataFrame,
    params: BacktestParams,
    use_stop_rules: bool,
) -> Dict[int, Dict[str, object]]:
    trade_end = _date_str(params.trade_end)
    signal_view = signals[["ts_code", "signal_date", "buy_price"]].copy()
    signal_view["_signal_id"] = range(len(signal_view))
    signal_view["signal_date"] = signal_view["signal_date"].map(_date_str)
    signal_view["buy_price"] = pd.to_numeric(signal_view["buy_price"], errors="coerce")
    signal_codes = set(signal_view["ts_code"].dropna().astype(str).unique().tolist())
    price_view = prices[prices["ts_code"].astype(str).isin(signal_codes)].copy()
    if price_view.empty:
        return {}
    price_view["trade_date"] = price_view["trade_date"].map(_date_str)
    price_view = price_view[price_view["trade_date"] <= trade_end].sort_values(
        ["ts_code", "trade_date"]
    )
    if use_stop_rules and params.use_sell_confirmation:
        ma_window = _normalize_sell_confirmation_ma_window(params.sell_confirmation_ma_window)
        price_view["sell_confirmation_ma"] = (
            price_view.groupby("ts_code", sort=False)["close_adj"]
            .transform(lambda series: series.rolling(ma_window, min_periods=ma_window).mean())
        )

    holding = price_view.merge(signal_view, on="ts_code", how="inner")
    holding = holding[holding["trade_date"] > holding["signal_date"]].sort_values(
        ["_signal_id", "trade_date"]
    )

    exits: Dict[int, Dict[str, object]] = {}
    if not holding.empty:
        if use_stop_rules:
            holding["take_price"] = holding["buy_price"] * (1 + params.take_profit_pct / 100.0)
            if params.stop_loss_pct is None:
                holding["stop_hit"] = False
                holding["stop_exec_price"] = pd.NA
            else:
                holding["stop_price"] = holding["buy_price"] * (1 - params.stop_loss_pct / 100.0)
                holding["stop_hit"] = holding["low_adj"] <= holding["stop_price"]
                holding["stop_exec_price"] = holding[["open_adj", "stop_price"]].min(axis=1)
            if params.use_sell_confirmation:
                holding["take_activated"] = holding["high_adj"] >= holding["take_price"]
                holding["take_activated"] = (
                    holding.groupby("_signal_id", sort=False)["take_activated"]
                    .cummax()
                    .astype(bool)
                )
                holding["sell_ma_hit"] = (
                    holding["take_activated"]
                    & holding["sell_confirmation_ma"].notna()
                    & (holding["close_adj"] < holding["sell_confirmation_ma"])
                )
                pullback_line = holding["take_price"] * (
                    1 - params.sell_confirmation_pullback_pct / 100.0
                )
                holding["sell_pullback_hit"] = (
                    holding["take_activated"] & (holding["close_adj"] < pullback_line)
                )
                holding["take_hit"] = holding["sell_ma_hit"] | holding["sell_pullback_hit"]
                holding["take_exec_price"] = holding["close_adj"]
            else:
                holding["take_hit"] = holding["high_adj"] >= holding["take_price"]
                holding["take_exec_price"] = holding[["open_adj", "take_price"]].max(axis=1)
            event_rows = holding[holding["stop_hit"] | holding["take_hit"]]
            if not event_rows.empty:
                first_events = event_rows.groupby("_signal_id", sort=False).head(1)
                for row in first_events.to_dict("records"):
                    stopped = bool(row["stop_hit"])
                    exits[int(row["_signal_id"])] = {
                        "exit_date": _date_str(row["trade_date"]),
                        "exit_price": float(
                            row["stop_exec_price"] if stopped else row["take_exec_price"]
                        ),
                        "exit_reason": (
                            "止损"
                            if stopped
                            else _sell_confirmation_exit_reason(row, params)
                        ),
                        "is_open": False,
                    }

        remaining_holding = holding[~holding["_signal_id"].isin(exits.keys())]
        if not remaining_holding.empty:
            last_rows = remaining_holding.groupby("_signal_id", sort=False).tail(1)
            for row in last_rows.to_dict("records"):
                exits[int(row["_signal_id"])] = {
                    "exit_date": _date_str(row["trade_date"]),
                    "exit_price": float(row["close_adj"]),
                    "exit_reason": "未平仓盯市",
                    "is_open": True,
                }

    missing_holding = set(signal_view["_signal_id"].tolist()) - set(exits.keys())
    if missing_holding:
        fallback = price_view.merge(
            signal_view[signal_view["_signal_id"].isin(missing_holding)],
            on="ts_code",
            how="inner",
        ).sort_values(["_signal_id", "trade_date"])
        if not fallback.empty:
            last_rows = fallback.groupby("_signal_id", sort=False).tail(1)
            for row in last_rows.to_dict("records"):
                exits[int(row["_signal_id"])] = {
                    "exit_date": _date_str(row["trade_date"]),
                    "exit_price": float(row["close_adj"]),
                    "exit_reason": "缺少T+1数据盯市",
                    "is_open": True,
                }

    return exits


def _normalize_sell_confirmation_ma_window(value: int) -> int:
    try:
        window = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("sell_confirmation_ma_window must be a positive integer") from exc
    if window <= 0:
        raise ValueError("sell_confirmation_ma_window must be a positive integer")
    return window


def _sell_confirmation_exit_reason(row: Dict[str, object], params: BacktestParams) -> str:
    if not params.use_sell_confirmation:
        return "止盈"
    ma_hit = bool(row.get("sell_ma_hit", False))
    pullback_hit = bool(row.get("sell_pullback_hit", False))
    if ma_hit and pullback_hit:
        return "止盈确认-跌破均线及回落"
    if ma_hit:
        return "止盈确认-跌破均线"
    return "止盈确认-回落"


def _find_exit(
    holding: pd.DataFrame,
    buy_price: float,
    params: BacktestParams,
    use_stop_rules: bool,
) -> Tuple[str, float, str, bool]:
    take_price = buy_price * (1 + params.take_profit_pct / 100.0)
    stop_price = (
        None
        if params.stop_loss_pct is None
        else buy_price * (1 - params.stop_loss_pct / 100.0)
    )
    if use_stop_rules:
        for _, row in holding.iterrows():
            open_price = float(row["open_adj"])
            high_price = float(row["high_adj"])
            low_price = float(row["low_adj"])
            if stop_price is not None and low_price <= stop_price:
                price = min(open_price, stop_price) if open_price <= stop_price else stop_price
                return _date_str(row["trade_date"]), float(price), "止损", False
            if high_price >= take_price:
                price = max(open_price, take_price) if open_price >= take_price else take_price
                return _date_str(row["trade_date"]), float(price), "止盈", False

    last = holding.tail(1).iloc[0]
    return _date_str(last["trade_date"]), float(last["close_adj"]), "未平仓盯市", True


def _trade_row(
    signal: pd.Series,
    buy_price: float,
    exit_date: str,
    exit_price: float,
    exit_reason: str,
    is_open: bool,
    cost_model: CostModel,
) -> Dict[str, object]:
    shares = _lot_size(str(signal["ts_code"]))
    entry_price = cost_model.adjusted_buy_price(buy_price)
    exit_exec_price = exit_price if is_open else cost_model.adjusted_sell_price(exit_price)
    buy_value = entry_price * shares
    sell_value = exit_exec_price * shares
    buy_fee = cost_model.buy_fee(buy_value)
    sell_fee = 0.0 if is_open else cost_model.sell_fee(sell_value)
    gross_pnl = (exit_price - buy_price) * shares
    net_pnl = sell_value - buy_value - buy_fee - sell_fee
    holding_days = (
        pd.to_datetime(exit_date, format="%Y%m%d")
        - pd.to_datetime(_date_str(signal["signal_date"]), format="%Y%m%d")
    ).days
    return {
        "ts_code": signal["ts_code"],
        "name": signal.get("name"),
        "industry": signal.get("industry"),
        "signal_date": _date_str(signal["signal_date"]),
        "buy_date": _date_str(signal["signal_date"]),
        "exit_date": exit_date,
        "first_touch_date": signal.get("first_touch_date"),
        "buy_ma_window": signal.get("buy_ma_window"),
        "buy_ma_value": signal.get("buy_ma_value"),
        "observation_high_date": signal.get("observation_high_date"),
        "observation_high": signal.get("observation_high"),
        "trigger_price": signal.get("trigger_price"),
        "buy_price": buy_price,
        "exit_price": exit_price,
        "shares": shares,
        "buy_value": buy_value,
        "sell_value": sell_value,
        "buy_fee": buy_fee,
        "sell_fee": sell_fee,
        "gross_pnl": gross_pnl,
        "net_pnl": net_pnl,
        "gross_return": (exit_price / buy_price) - 1,
        "net_return": net_pnl / buy_value if buy_value else 0.0,
        "exit_reason": exit_reason,
        "is_open": is_open,
        "holding_days": holding_days,
        "avg_amount_yuan": signal.get("avg_amount_yuan"),
        "quality_score": signal.get("quality_score"),
        "profitability_score": signal.get("profitability_score"),
        "growth_score": signal.get("growth_score"),
        "valuation_score": signal.get("valuation_score"),
        "roe": signal.get("fin_roe"),
        "revenue_yoy": signal.get("fin_revenue_yoy"),
        "profit_yoy": signal.get("fin_profit_yoy"),
        "pe_ttm": signal.get("val_pe_ttm"),
        "pb": signal.get("val_pb"),
        "loss_filter_source": signal.get("loss_filter_source"),
        "loss_filter_value": signal.get("loss_filter_value"),
        "listing_eligible_date": signal.get("listing_eligible_date"),
        "status_check_date": signal.get("status_check_date"),
        "historical_name": signal.get("historical_name"),
    }


def _build_funnel(
    all_count: int,
    basic_count: int,
    qualified_count: int,
    obs_count: int,
    signals: pd.DataFrame,
    final_count: int,
) -> pd.DataFrame:
    if signals.empty:
        price_count = 0
        rows = [
            _funnel_row("全部股票", all_count, all_count),
            _funnel_row("基础股票池", basic_count, all_count),
            _funnel_row("买入期内可参与(上市满250天)", qualified_count, basic_count),
            _funnel_row("观察期有效高点", obs_count, qualified_count),
            _funnel_row("触发价格回撤", price_count, obs_count),
            _funnel_row("候选日通过上市资格", 0, price_count),
            _funnel_row("均线过滤(收盘>MA)", 0, 0),
            _funnel_row("通过流动性", 0, 0),
            _funnel_row("有已公告财务数据", 0, 0),
            _funnel_row("通过 ROE", 0, 0),
            _funnel_row("通过营收同比", 0, 0),
            _funnel_row("通过利润同比", 0, 0),
            _funnel_row("通过现金流质量", 0, 0),
            _funnel_row("通过资产负债率", 0, 0),
            _funnel_row("剔除亏损公司后", 0, 0),
            _funnel_row("可成交", 0, 0),
            _funnel_row("实际买入", final_count, 0),
        ]
    else:
        price_count = len(signals)
        rows = [
            _funnel_row("全部股票", all_count, all_count),
            _funnel_row("基础股票池", basic_count, all_count),
            _funnel_row("买入期内可参与(上市满250天)", qualified_count, basic_count),
            _funnel_row("观察期有效高点", obs_count, qualified_count),
            _funnel_row("触发价格回撤", price_count, obs_count),
        ]
        signal_eligibility_count = _safe_bool_sum(signals, "stage_eligibility_pass", price_count)
        rows.append(_funnel_row("候选日通过上市资格", signal_eligibility_count, price_count))
        ma_count = _safe_bool_sum(signals, "stage_ma_pass", signal_eligibility_count)
        rows.append(_funnel_row("均线过滤(收盘>MA)", ma_count, signal_eligibility_count))
        previous = ma_count
        for label, column in [
            ("通过流动性", "stage_liquidity_pass"),
            ("有已公告财务数据", "stage_financial_pass"),
            ("通过 ROE", "stage_roe_pass"),
            ("通过营收同比", "stage_revenue_pass"),
            ("通过利润同比", "stage_profit_pass"),
            ("通过现金流质量", "stage_ocf_pass"),
            ("通过资产负债率", "stage_debt_pass"),
            ("剔除亏损公司后", "stage_loss_pass"),
            ("可成交", "stage_tradable_pass"),
        ]:
            count = _safe_bool_sum(signals, column, previous)
            rows.append(_funnel_row(label, count, previous))
            previous = count
        rows.append(_funnel_row("实际买入", final_count, previous))
    return pd.DataFrame(rows)


def _funnel_row(stage: str, count: int, previous_count: int) -> Dict[str, object]:
    eliminated = max(0, int(previous_count) - int(count))
    ratio = (int(count) / int(previous_count)) if previous_count else 0.0
    return {
        "stage": stage,
        "count": int(count),
        "淘汰数": eliminated,
        "阶段通过率": ratio,
    }


def _safe_bool_sum(df: pd.DataFrame, column: str, default: int = 0) -> int:
    if column not in df.columns:
        return int(default)
    return int(df[column].fillna(False).sum())


def _build_logs(
    signals: pd.DataFrame,
    layer: str,
    basic_rejections: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    basic_logs = (
        basic_rejections.copy()
        if basic_rejections is not None and not basic_rejections.empty
        else pd.DataFrame(columns=["ts_code", "name", "stage", "reason"])
    )
    if signals.empty:
        return basic_logs
    allowed = _log_stages_for_layer(layer)
    rows = [
        _log_row(row, row["first_failure_stage"], row["first_failure_reason"])
        for _, row in signals.iterrows()
        if pd.notna(row.get("first_failure_stage"))
        and row.get("first_failure_stage") in allowed
    ]
    signal_logs = pd.DataFrame(rows, columns=["ts_code", "name", "stage", "reason"])
    return pd.concat([basic_logs, signal_logs], ignore_index=True)


def _log_stages_for_layer(layer: str) -> set[str]:
    if layer == "price":
        return {"均线过滤", "成交"}
    if layer == "liquidity":
        return {"均线过滤", "流动性", "成交"}
    return {
        "基础股票池",
        "上市资格",
        "均线过滤",
        "流动性",
        "财务数据",
        "ROE",
        "营收同比",
        "利润同比",
        "现金流质量",
        "资产负债率",
        "亏损公司",
        "成交",
    }


def _log_row(row: pd.Series, stage: str, reason: str) -> Dict[str, object]:
    return {
        "ts_code": row.get("ts_code"),
        "name": row.get("name"),
        "stage": stage,
        "reason": reason,
    }


def _build_equity_curve(trades: pd.DataFrame) -> pd.DataFrame:
    if trades is None or trades.empty:
        return pd.DataFrame(columns=["date", "cumulative_pnl", "return_on_max_capital"])
    pnl_by_date = trades.groupby("exit_date", as_index=False)["net_pnl"].sum().sort_values("exit_date")
    pnl_by_date["cumulative_pnl"] = pnl_by_date["net_pnl"].cumsum()
    max_capital = _max_capital_used(trades)
    denominator = max(max_capital, 1.0)
    pnl_by_date["return_on_max_capital"] = pnl_by_date["cumulative_pnl"] / denominator
    return pnl_by_date.rename(columns={"exit_date": "date"})


def _summarize_trades(
    trades: pd.DataFrame,
    equity_curve: pd.DataFrame,
    params: BacktestParams,
) -> Dict[str, float]:
    metrics = _empty_metrics()
    if trades is None or trades.empty:
        return metrics
    buy_cost = float((trades["buy_value"] + trades["buy_fee"]).sum())
    total_fee = float((trades["buy_fee"].fillna(0) + trades["sell_fee"].fillna(0)).sum())
    total_pnl = float(trades["net_pnl"].sum())
    max_capital_used = _max_capital_used(trades)
    max_capital_return = total_pnl / max_capital_used if max_capital_used else 0.0
    winners = trades[trades["net_pnl"] > 0]
    losers = trades[trades["net_pnl"] < 0]
    metrics.update(
        {
            "trade_count": float(len(trades)),
            "open_count": float(trades["is_open"].sum()),
            "total_buy_cost": buy_cost,
            "total_pnl": total_pnl,
            "total_fee": total_fee,
            "capital_weighted_return": total_pnl / buy_cost if buy_cost else 0.0,
            "max_capital_return": max_capital_return,
            "annualized_return": annualized_return(
                max_capital_return, params.buy_start, params.trade_end
            ),
            "return_period_days": float(period_days(params.buy_start, params.trade_end)),
            "equal_weight_return": float(trades["net_return"].mean()),
            "win_rate": float((trades["net_pnl"] > 0).mean()),
            "profit_loss_ratio": _profit_loss_ratio(winners, losers),
            "avg_holding_days": float(trades["holding_days"].mean()),
            "max_capital_used": max_capital_used,
            "max_drawdown": _max_drawdown(equity_curve),
        }
    )
    return metrics


def _empty_metrics() -> Dict[str, float]:
    return {
        "trade_count": 0.0,
        "open_count": 0.0,
        "total_buy_cost": 0.0,
        "total_pnl": 0.0,
        "total_fee": 0.0,
        "capital_weighted_return": 0.0,
        "max_capital_return": 0.0,
        "annualized_return": 0.0,
        "return_period_days": 0.0,
        "equal_weight_return": 0.0,
        "win_rate": 0.0,
        "profit_loss_ratio": 0.0,
        "avg_holding_days": 0.0,
        "max_capital_used": 0.0,
        "max_drawdown": 0.0,
    }


def _profit_loss_ratio(winners: pd.DataFrame, losers: pd.DataFrame) -> float:
    if winners.empty or losers.empty:
        return 0.0
    return float(winners["net_pnl"].mean() / abs(losers["net_pnl"].mean()))


def _max_capital_used(trades: pd.DataFrame) -> float:
    if trades is None or trades.empty:
        return 0.0
    dates = sorted(set(trades["buy_date"].tolist()) | set(trades["exit_date"].tolist()))
    max_capital = 0.0
    for date in dates:
        open_positions = trades[(trades["buy_date"] <= date) & (trades["exit_date"] >= date)]
        capital = float((open_positions["buy_value"] + open_positions["buy_fee"]).sum())
        max_capital = max(max_capital, capital)
    return max_capital


def _max_drawdown(equity_curve: pd.DataFrame) -> float:
    if equity_curve is None or equity_curve.empty:
        return 0.0
    series = equity_curve["return_on_max_capital"].fillna(0)
    running_max = series.cummax()
    drawdown = series - running_max
    return float(drawdown.min())


def _lot_size(ts_code: str) -> int:
    symbol = ts_code.split(".")[0]
    if symbol.startswith(("688", "689")):
        return 200
    return 100


def _safe_nunique(df: pd.DataFrame, col: str) -> int:
    if df is None or df.empty or col not in df.columns:
        return 0
    return int(df[col].nunique())


def _date_str(value: object) -> str:
    if value is None or pd.isna(value):
        return ""
    if isinstance(value, str):
        return value.replace("-", "")[:8]
    if isinstance(value, datetime):
        return value.strftime("%Y%m%d")
    return pd.to_datetime(value).strftime("%Y%m%d")


def _date_str_or_none(value: object) -> Optional[str]:
    if value is None or pd.isna(value) or value == "":
        return None
    return _date_str(value)
