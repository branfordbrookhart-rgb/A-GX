from __future__ import annotations

from dataclasses import dataclass
from time import sleep
from typing import Any, Callable, Dict, Iterable, List, Optional

import pandas as pd

from .config import is_sync_paused, get_tushare_token
from .storage import (
    BENCHMARK_INDEXES,
    aggregate_weekly_monthly,
    append_update_log,
    completed_daily_basic_dates_from_existing_data,
    completed_index_codes_from_existing_data,
    completed_price_codes_from_existing_data,
    completed_price_dates_from_existing_data,
    completed_sync_items_with_rows,
    incomplete_sync_items,
    completed_sync_items,
    failed_sync_items,
    missing_sync_intervals,
    read_table,
    record_sync_progress,
    upsert_table,
)


ProgressCallback = Callable[[Dict[str, Any]], None]
TUSHARE_TIMEOUT_SECONDS = 60
TUSHARE_RETRY_COUNT = 3
TUSHARE_RETRY_DELAY_SECONDS = 3
TUSHARE_RATE_LIMIT_RETRY_DELAY_SECONDS = 65
FINANCIAL_REQUEST_INTERVAL_SECONDS = 0.4
MAX_CONSECUTIVE_FAILED_REQUESTS = 20
FINANCIAL_TABLE_ORDER = (
    "fina_indicator",
    "income",
    "balancesheet",
    "cashflow",
)


@dataclass(frozen=True)
class SyncJob:
    name: str
    table: str
    keys: List[str]
    date_field: Optional[str]
    fetcher: Callable


def _pro_api(token: Optional[str] = None):
    import tushare as ts

    token = token or get_tushare_token()
    if not token:
        raise RuntimeError("缺少 Tushare token，请先在设置页保存 token。")
    ts.set_token(token)
    return ts.pro_api(token, timeout=TUSHARE_TIMEOUT_SECONDS)


def _date_chunks(start_date: str, end_date: str, chunk_days: int = 365) -> Iterable[tuple[str, str]]:
    start = pd.to_datetime(start_date)
    end = pd.to_datetime(end_date)
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + pd.Timedelta(days=chunk_days - 1), end)
        yield cursor.strftime("%Y%m%d"), chunk_end.strftime("%Y%m%d")
        cursor = chunk_end + pd.Timedelta(days=1)


def _open_trade_dates(pro, start_date: str, end_date: str) -> List[str]:
    cal = pro.trade_cal(
        exchange="SSE",
        start_date=start_date,
        end_date=end_date,
        is_open="1",
    )
    if cal.empty:
        return []
    return sorted(cal["cal_date"].astype(str).unique().tolist())


def _stock_codes(token: Optional[str] = None) -> List[str]:
    stock_basic = read_table("stock_basic")
    if stock_basic.empty:
        fetch_stock_basic(token)
        stock_basic = read_table("stock_basic")
    if stock_basic.empty:
        return []
    return sorted(stock_basic["ts_code"].dropna().astype(str).unique().tolist())


def _emit_progress(progress: Optional[ProgressCallback], **payload: Any) -> None:
    if progress:
        progress(payload)


def _is_retryable_error(exc: Exception) -> bool:
    message = str(exc).lower()
    retry_markers = [
        "timeout",
        "timed out",
        "connection",
        "httpconnectionpool",
        "proxyerror",
        "max retries",
        "remote disconnected",
        "temporarily unavailable",
        "频率超限",
        "rate limit",
        "too many requests",
        "too frequent",
    ]
    return any(marker in message for marker in retry_markers)


def _is_rate_limit_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return any(
        marker in message
        for marker in ["频率超限", "rate limit", "too many requests", "too frequent"]
    )


def _retry_delay_seconds(exc: Exception, attempt: int) -> float:
    if _is_rate_limit_error(exc):
        return TUSHARE_RATE_LIMIT_RETRY_DELAY_SECONDS
    return TUSHARE_RETRY_DELAY_SECONDS * attempt


def _wait_if_paused(
    progress: Optional[ProgressCallback],
    completed: int,
    total: int,
    item: str,
    progress_extra: Optional[Dict[str, Any]] = None,
) -> None:
    emitted = False
    while is_sync_paused():
        if not emitted:
            payload = {
                "phase": "paused",
                "phase_label": "同步已暂停",
                "action": "paused",
                "item": item,
                "completed": completed,
                "total": total,
            }
            if progress_extra:
                payload.update(progress_extra)
            _emit_progress(progress, **payload)
            emitted = True
        sleep(1)


def _fetch_frame_with_retry(
    fetcher: Callable[[], pd.DataFrame],
    api_name: str,
    item: str,
    progress: Optional[ProgressCallback],
    completed: int,
    total: int,
    retries: int = TUSHARE_RETRY_COUNT,
    progress_extra: Optional[Dict[str, Any]] = None,
) -> tuple[pd.DataFrame, Optional[str]]:
    for attempt in range(1, retries + 1):
        try:
            _wait_if_paused(
                progress,
                completed,
                total,
                f"{api_name} {item}",
                progress_extra=progress_extra,
            )
            return fetcher(), None
        except Exception as exc:
            if not _is_retryable_error(exc):
                raise
            if attempt >= retries:
                return pd.DataFrame(), f"{api_name} {item}：{exc}"
            delay = _retry_delay_seconds(exc, attempt)
            payload = {
                "phase": "retry",
                "phase_label": "接口限速等待" if _is_rate_limit_error(exc) else "网络重试",
                "action": "retry",
                "item": f"{api_name} {item}",
                "retry_attempt": attempt,
                "retry_total": retries,
                "retry_delay": delay,
                "completed": completed,
                "total": total,
                "error": str(exc),
            }
            if progress_extra:
                payload.update(progress_extra)
            _emit_progress(progress, **payload)
            sleep(delay)
    return pd.DataFrame(), f"{api_name} {item}：超过最大重试次数"


def fetch_stock_basic(token: Optional[str] = None) -> int:
    pro = _pro_api(token)
    frames = [
        pro.stock_basic(
            exchange="",
            list_status=status,
            fields="ts_code,symbol,name,area,industry,market,list_date,delist_date,list_status",
        )
        for status in ("L", "D", "P")
    ]
    df = pd.concat([frame for frame in frames if frame is not None and not frame.empty], ignore_index=True) if any(
        frame is not None and not frame.empty for frame in frames
    ) else pd.DataFrame()
    count = upsert_table("stock_basic", df, ["ts_code"])
    append_update_log("stock_basic", "", "", count)
    return count


def fetch_stock_namechanges(
    start_date: str,
    end_date: str,
    token: Optional[str] = None,
    progress: Optional[ProgressCallback] = None,
    resume: bool = True,
) -> int:
    pro = _pro_api(token)
    codes = _stock_codes(token)
    completed = completed_sync_items("namechange", start_date, end_date) if resume else set()
    count = 0
    for index, ts_code in enumerate(codes, start=1):
        if ts_code in completed:
            _emit_progress(
                progress,
                phase="namechange",
                phase_label="历史名称",
                action="skipped",
                item=ts_code,
                completed=index,
                total=len(codes),
                namechange=count,
            )
            continue
        df, error = _fetch_frame_with_retry(
            lambda ts_code=ts_code: pro.namechange(ts_code=ts_code),
            "namechange",
            ts_code,
            progress,
            index - 1,
            len(codes),
        )
        if error:
            record_sync_progress("namechange", ts_code, start_date, end_date, 0, "failed", error)
            raise RuntimeError(error)
        count += upsert_table("namechange", df, ["ts_code", "start_date", "name"])
        record_sync_progress("namechange", ts_code, start_date, end_date, len(df), "success", "")
        _emit_progress(
            progress,
            phase="namechange",
            phase_label="历史名称",
            action="completed",
            item=ts_code,
            completed=index,
            total=len(codes),
            namechange=count,
        )
    append_update_log("namechange", start_date, end_date, count)
    _emit_progress(
        progress,
        phase="done",
        phase_label="历史名称同步完成",
        action="completed",
        completed=len(codes),
        total=len(codes),
        namechange=count,
    )
    return count


def fetch_trade_cal(start_date: str, end_date: str, token: Optional[str] = None) -> int:
    pro = _pro_api(token)
    df = pro.trade_cal(exchange="SSE", start_date=start_date, end_date=end_date)
    count = upsert_table("trade_cal", df, ["exchange", "cal_date"])
    append_update_log("trade_cal", start_date, end_date, count)
    return count


def fetch_index_prices(
    start_date: str,
    end_date: str,
    token: Optional[str] = None,
    codes: Optional[Iterable[str]] = None,
    progress: Optional[ProgressCallback] = None,
    resume: bool = True,
) -> Dict[str, Any]:
    pro = _pro_api(token)
    index_codes = list(codes or BENCHMARK_INDEXES.keys())
    code_set = set(index_codes)
    open_dates = _open_trade_dates(pro, start_date, end_date)
    total_rows = 0
    failed_requests = 0
    error_samples: List[str] = []
    total_steps = len(index_codes)
    skipped_items = 0
    completed_codes = _completed_items_for_resume(
        "index_prices",
        lambda start, end: completed_index_codes_from_existing_data(
            start,
            end,
            codes=index_codes,
            open_dates=open_dates,
        ),
        start_date,
        end_date,
        resume,
    )
    completed_codes &= code_set
    active_total = max(0, total_steps - len(completed_codes))
    active_completed = 0

    def progress_state() -> Dict[str, int]:
        return {
            "skipped_total": skipped_items,
            "active_total": active_total,
            "active_completed": active_completed,
            "active_remaining": max(0, active_total - active_completed),
        }

    _emit_progress(
        progress,
        phase="prepare",
        phase_label="准备同步指数行情",
        action="prepare",
        completed=0,
        total=total_steps,
        failed_requests=failed_requests,
        skipped_items=skipped_items,
        index_prices=total_rows,
        **progress_state(),
    )
    for index, ts_code in enumerate(index_codes, start=1):
        if ts_code in completed_codes:
            skipped_items += 1
            _emit_progress(
                progress,
                phase="index_prices",
                phase_label="指数行情",
                action="skipped",
                item=ts_code,
                completed=index,
                total=total_steps,
                failed_requests=failed_requests,
                skipped_items=skipped_items,
                index_prices=total_rows,
                **progress_state(),
            )
            continue
        _emit_progress(
            progress,
            phase="index_prices",
            phase_label="指数行情",
            action="fetching",
            item=ts_code,
            completed=index - 1,
            total=total_steps,
            failed_requests=failed_requests,
            skipped_items=skipped_items,
            index_prices=total_rows,
            **progress_state(),
        )
        df, error = _fetch_frame_with_retry(
            lambda ts_code=ts_code: pro.index_daily(
                ts_code=ts_code, start_date=start_date, end_date=end_date
            ),
            "指数行情",
            ts_code,
            progress,
            index - 1,
            total_steps,
        )
        if error:
            failed_requests += 1
            if len(error_samples) < 5:
                error_samples.append(error)
        if not df.empty:
            if "ts_code" not in df.columns:
                df["ts_code"] = ts_code
            total_rows += upsert_table("index_prices", df, ["ts_code", "trade_date"])
        append_update_log("index_prices", start_date, end_date, len(df))
        status, status_error = _sync_progress_status(
            error,
            len(df),
            empty_is_incomplete=True,
            empty_message="接口返回 0 行，未视为完成",
        )
        record_sync_progress(
            "index_prices",
            ts_code,
            start_date,
            end_date,
            len(df),
            status,
            status_error,
        )
        active_completed += 1
        _emit_progress(
            progress,
            phase="index_prices",
            phase_label="指数行情",
            action="completed",
            item=ts_code,
            completed=index,
            total=total_steps,
            failed_requests=failed_requests,
            skipped_items=skipped_items,
            index_prices=total_rows,
            **progress_state(),
        )

    completed_codes_after = _completed_items_for_resume(
        "index_prices",
        lambda start, end: completed_index_codes_from_existing_data(
            start,
            end,
            codes=index_codes,
            open_dates=open_dates,
        ),
        start_date,
        end_date,
        True,
    ) & code_set
    remaining_items = max(0, len(code_set - completed_codes_after))
    result = {
        "index_prices": total_rows,
        "failed_requests": failed_requests,
        "skipped_items": skipped_items,
        "skipped_total": skipped_items,
        "active_total": active_total,
        "active_completed": active_completed,
        "active_remaining": max(0, active_total - active_completed),
        "remaining_items": remaining_items,
        "remaining_total": remaining_items,
        "error_samples": error_samples,
    }
    _emit_progress(
        progress,
        phase="done",
        phase_label="指数行情同步完成",
        action="completed",
        completed=total_steps,
        total=total_steps,
        **result,
    )
    return result


def fetch_daily_bundle(
    start_date: str,
    end_date: str,
    token: Optional[str] = None,
    progress: Optional[ProgressCallback] = None,
    resume: bool = True,
) -> Dict[str, Any]:
    pro = _pro_api(token)
    total_prices = 0
    total_basic = 0
    total_limits = 0
    completed_steps = 0
    failed_requests = 0
    consecutive_failed_requests = 0
    error_samples: List[str] = []
    skipped_prices = 0
    skipped_daily_basic = 0

    trade_dates = _open_trade_dates(pro, start_date, end_date)
    total_steps = len(trade_dates) * 2
    completed_price_dates = _completed_items_for_resume(
        "prices",
        lambda start, end: completed_price_dates_from_existing_data(
            start, end, open_dates=trade_dates
        ),
        start_date,
        end_date,
        resume,
    )
    completed_daily_basic_dates = _completed_items_for_resume(
        "daily_basic",
        lambda start, end: completed_daily_basic_dates_from_existing_data(
            start, end, open_dates=trade_dates
        ),
        start_date,
        end_date,
        resume,
    )
    completed_price_dates = completed_price_dates & set(trade_dates)
    completed_daily_basic_dates = completed_daily_basic_dates & set(trade_dates)
    active_total = max(
        0,
        total_steps - len(completed_price_dates) - len(completed_daily_basic_dates),
    )
    active_completed = 0

    def progress_state() -> Dict[str, int]:
        skipped_total = skipped_prices + skipped_daily_basic
        return {
            "skipped_total": skipped_total,
            "active_total": active_total,
            "active_completed": active_completed,
            "active_remaining": max(0, active_total - active_completed),
        }

    _emit_progress(
        progress,
        phase="prepare",
        phase_label="准备同步",
        completed=completed_steps,
        total=total_steps,
        stock_total=0,
        trade_date_total=len(trade_dates),
        prices=total_prices,
        daily_basic=total_basic,
        limits_seen=total_limits,
        failed_requests=failed_requests,
        skipped_prices=skipped_prices,
        skipped_daily_basic=skipped_daily_basic,
        **progress_state(),
    )

    for date_index, trade_date in enumerate(trade_dates, start=1):
        if trade_date in completed_price_dates:
            skipped_prices += 1
            completed_steps += 1
            _emit_progress(
                progress,
                phase="prices",
                phase_label="日线/复权/涨跌停",
                action="skipped",
                item=trade_date,
                phase_completed=date_index,
                phase_total=len(trade_dates),
                completed=completed_steps,
                total=total_steps,
                prices=total_prices,
                daily_basic=total_basic,
                limits_seen=total_limits,
                failed_requests=failed_requests,
                skipped_prices=skipped_prices,
                skipped_daily_basic=skipped_daily_basic,
                **progress_state(),
            )
            continue

        _emit_progress(
            progress,
            phase="prices",
            phase_label="日线/复权/涨跌停",
            action="fetching",
            item=trade_date,
            phase_completed=date_index - 1,
            phase_total=len(trade_dates),
            completed=completed_steps,
            total=total_steps,
            prices=total_prices,
            daily_basic=total_basic,
            limits_seen=total_limits,
            failed_requests=failed_requests,
            skipped_prices=skipped_prices,
            skipped_daily_basic=skipped_daily_basic,
            **progress_state(),
        )
        item_errors = []
        daily, error = _fetch_frame_with_retry(
            lambda trade_date=trade_date: _daily_by_trade_date(pro, trade_date, token),
            "daily",
            trade_date,
            progress,
            completed_steps,
            total_steps,
            progress_extra=progress_state(),
        )
        failed_requests, consecutive_failed_requests = _record_sync_error(
            error,
            failed_requests,
            consecutive_failed_requests,
            error_samples,
        )
        if error:
            item_errors.append(error)
        adj, error = _fetch_frame_with_retry(
            lambda trade_date=trade_date: _adj_factor_by_trade_date(pro, trade_date, token),
            "adj_factor",
            trade_date,
            progress,
            completed_steps,
            total_steps,
            progress_extra=progress_state(),
        )
        failed_requests, consecutive_failed_requests = _record_sync_error(
            error,
            failed_requests,
            consecutive_failed_requests,
            error_samples,
        )
        if error:
            item_errors.append(error)
        limits, error = _fetch_frame_with_retry(
            lambda trade_date=trade_date: _stk_limit_by_trade_date(pro, trade_date, token),
            "stk_limit",
            trade_date,
            progress,
            completed_steps,
            total_steps,
            progress_extra=progress_state(),
        )
        failed_requests, consecutive_failed_requests = _record_sync_error(
            error,
            failed_requests,
            consecutive_failed_requests,
            error_samples,
        )
        if error:
            item_errors.append(error)
        _raise_if_network_is_unavailable(consecutive_failed_requests)
        if not daily.empty:
            merged = daily.copy()
            if _has_merge_keys(adj):
                merged = merged.merge(adj, on=["ts_code", "trade_date"], how="left")
            limit_cols = [
                col
                for col in ["ts_code", "trade_date", "up_limit", "down_limit"]
                if col in limits.columns
            ]
            if limit_cols:
                merged = merged.merge(limits[limit_cols], on=["ts_code", "trade_date"], how="left")
            total_prices += upsert_table("prices", merged, ["ts_code", "trade_date"])
            consecutive_failed_requests = 0
        total_limits += len(limits)
        append_update_log("prices", start_date, end_date, len(daily))
        status, status_error = _sync_progress_status(
            "; ".join(item_errors) if item_errors else None,
            len(daily),
        )
        record_sync_progress(
            "prices",
            trade_date,
            start_date,
            end_date,
            len(daily),
            status,
            status_error,
        )
        completed_steps += 1
        active_completed += 1
        _emit_progress(
            progress,
            phase="prices",
            phase_label="日线/复权/涨跌停",
            action="completed",
            item=trade_date,
            phase_completed=date_index,
            phase_total=len(trade_dates),
            completed=completed_steps,
            total=total_steps,
            last_rows=len(daily),
            prices=total_prices,
            daily_basic=total_basic,
            limits_seen=total_limits,
            failed_requests=failed_requests,
            skipped_prices=skipped_prices,
            skipped_daily_basic=skipped_daily_basic,
            **progress_state(),
        )

    for date_index, trade_date in enumerate(trade_dates, start=1):
        if trade_date in completed_daily_basic_dates:
            skipped_daily_basic += 1
            completed_steps += 1
            _emit_progress(
                progress,
                phase="daily_basic",
                phase_label="每日指标",
                action="skipped",
                item=trade_date,
                phase_completed=date_index,
                phase_total=len(trade_dates),
                completed=completed_steps,
                total=total_steps,
                prices=total_prices,
                daily_basic=total_basic,
                limits_seen=total_limits,
                failed_requests=failed_requests,
                skipped_prices=skipped_prices,
                skipped_daily_basic=skipped_daily_basic,
                **progress_state(),
            )
            continue

        _emit_progress(
            progress,
            phase="daily_basic",
            phase_label="每日指标",
            action="fetching",
            item=trade_date,
            phase_completed=date_index - 1,
            phase_total=len(trade_dates),
            completed=completed_steps,
            total=total_steps,
            prices=total_prices,
            daily_basic=total_basic,
            limits_seen=total_limits,
            failed_requests=failed_requests,
            skipped_prices=skipped_prices,
            skipped_daily_basic=skipped_daily_basic,
            **progress_state(),
        )
        daily_basic, error = _fetch_frame_with_retry(
            lambda: pro.daily_basic(ts_code="", trade_date=trade_date),
            "daily_basic",
            trade_date,
            progress,
            completed_steps,
            total_steps,
            progress_extra=progress_state(),
        )
        failed_requests, consecutive_failed_requests = _record_sync_error(
            error,
            failed_requests,
            consecutive_failed_requests,
            error_samples,
        )
        item_errors = [error] if error else []
        _raise_if_network_is_unavailable(consecutive_failed_requests)
        if not daily_basic.empty:
            total_basic += upsert_table("daily_basic", daily_basic, ["ts_code", "trade_date"])
            consecutive_failed_requests = 0
        append_update_log("daily_basic", trade_date, trade_date, len(daily_basic))
        status, status_error = _sync_progress_status(
            error,
            len(daily_basic),
            empty_is_incomplete=True,
            empty_message="接口返回 0 行，未视为完成",
        )
        record_sync_progress(
            "daily_basic",
            trade_date,
            start_date,
            end_date,
            len(daily_basic),
            status,
            status_error,
        )
        completed_steps += 1
        active_completed += 1
        _emit_progress(
            progress,
            phase="daily_basic",
            phase_label="每日指标",
            action="completed",
            item=trade_date,
            phase_completed=date_index,
            phase_total=len(trade_dates),
            completed=completed_steps,
            total=total_steps,
            last_rows=len(daily_basic),
            prices=total_prices,
            daily_basic=total_basic,
            limits_seen=total_limits,
            failed_requests=failed_requests,
            skipped_prices=skipped_prices,
            skipped_daily_basic=skipped_daily_basic,
            **progress_state(),
        )

    _emit_progress(
        progress,
        phase="aggregate",
        phase_label="聚合周线/月线",
        action="running",
        completed=completed_steps,
        total=total_steps,
        prices=total_prices,
        daily_basic=total_basic,
        limits_seen=total_limits,
        failed_requests=failed_requests,
        skipped_prices=skipped_prices,
        skipped_daily_basic=skipped_daily_basic,
        **progress_state(),
    )
    aggregate_weekly_monthly()
    completed_prices_after = _completed_items_for_resume(
        "prices",
        lambda start, end: completed_price_dates_from_existing_data(
            start, end, open_dates=trade_dates
        ),
        start_date,
        end_date,
        True,
    ) & set(trade_dates)
    completed_daily_basic_after = _completed_items_for_resume(
        "daily_basic",
        lambda start, end: completed_daily_basic_dates_from_existing_data(
            start, end, open_dates=trade_dates
        ),
        start_date,
        end_date,
        True,
    ) & set(trade_dates)
    remaining_prices = max(0, len(set(trade_dates) - completed_prices_after))
    remaining_daily_basic = max(0, len(set(trade_dates) - completed_daily_basic_after))
    result = {
        "prices": total_prices,
        "daily_basic": total_basic,
        "limits_seen": total_limits,
        "failed_requests": failed_requests,
        "skipped_prices": skipped_prices,
        "skipped_daily_basic": skipped_daily_basic,
        "skipped_total": skipped_prices + skipped_daily_basic,
        "active_total": active_total,
        "active_completed": active_completed,
        "active_remaining": max(0, active_total - active_completed),
        "remaining_prices": remaining_prices,
        "remaining_daily_basic": remaining_daily_basic,
        "remaining_total": remaining_prices + remaining_daily_basic,
        "error_samples": error_samples,
    }
    _emit_progress(
        progress,
        phase="done",
        phase_label="同步完成",
        action="completed",
        completed=total_steps,
        total=total_steps,
        **result,
    )
    return result


def _has_merge_keys(df: pd.DataFrame) -> bool:
    return not df.empty and {"ts_code", "trade_date"}.issubset(df.columns)


def _daily_by_trade_date(pro, trade_date: str, token: Optional[str]) -> pd.DataFrame:
    try:
        return pro.daily(trade_date=trade_date)
    except TypeError:
        frames = [
            pro.daily(ts_code=code, start_date=trade_date, end_date=trade_date)
            for code in _stock_codes(token)
        ]
        return pd.concat([frame for frame in frames if not frame.empty], ignore_index=True) if frames else pd.DataFrame()


def _adj_factor_by_trade_date(pro, trade_date: str, token: Optional[str]) -> pd.DataFrame:
    try:
        return pro.adj_factor(ts_code="", trade_date=trade_date)
    except TypeError:
        frames = [
            pro.adj_factor(ts_code=code, start_date=trade_date, end_date=trade_date)
            for code in _stock_codes(token)
        ]
        return pd.concat([frame for frame in frames if not frame.empty], ignore_index=True) if frames else pd.DataFrame()


def _stk_limit_by_trade_date(pro, trade_date: str, token: Optional[str]) -> pd.DataFrame:
    try:
        return pro.stk_limit(trade_date=trade_date)
    except TypeError:
        frames = [
            pro.stk_limit(ts_code=code, start_date=trade_date, end_date=trade_date)
            for code in _stock_codes(token)
        ]
        return pd.concat([frame for frame in frames if not frame.empty], ignore_index=True) if frames else pd.DataFrame()


def _completed_items_for_resume(
    module: str,
    existing_data_reader: Callable[[str, str], set[str]],
    start_date: str,
    end_date: str,
    resume: bool,
) -> set[str]:
    if not resume:
        return set()
    completed = completed_sync_items_with_rows(module, start_date, end_date)
    failed = failed_sync_items(module, start_date, end_date)
    incomplete = incomplete_sync_items(module, start_date, end_date)
    existing_completed = existing_data_reader(start_date, end_date)
    return (completed | existing_completed) - failed - incomplete


def _sync_progress_status(
    error: Optional[str],
    row_count: int,
    empty_is_incomplete: bool = False,
    empty_message: str = "",
) -> tuple[str, str]:
    if error:
        return "failed", str(error)
    if empty_is_incomplete and int(row_count or 0) == 0:
        return "incomplete", empty_message
    return "success", ""


def _record_sync_error(
    error: Optional[str],
    failed_requests: int,
    consecutive_failed_requests: int,
    error_samples: List[str],
) -> tuple[int, int]:
    if not error:
        return failed_requests, 0
    failed_requests += 1
    consecutive_failed_requests += 1
    if len(error_samples) < 5:
        error_samples.append(error)
    return failed_requests, consecutive_failed_requests


def _raise_if_network_is_unavailable(consecutive_failed_requests: int) -> None:
    if consecutive_failed_requests < MAX_CONSECUTIVE_FAILED_REQUESTS:
        return
    raise RuntimeError(
        "连续多次请求 Tushare 失败，已停止本轮同步。已写入的数据会保留，"
        "请检查本机代理 127.0.0.1:7897 或网络状态后重新同步。"
    )


def _fetch_financial_frame(fetcher: Callable, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
    sleep(FINANCIAL_REQUEST_INTERVAL_SECONDS)
    return fetcher(ts_code=ts_code, start_date=start_date, end_date=end_date)


def _financial_jobs(pro, tables: Optional[Iterable[str]] = None) -> List[tuple[str, Callable, List[str]]]:
    job_map = {
        "fina_indicator": (
            "fina_indicator",
            pro.fina_indicator,
            ["ts_code", "ann_date", "end_date"],
        ),
        "income": (
            "income",
            pro.income,
            ["ts_code", "ann_date", "end_date", "f_ann_date"],
        ),
        "balancesheet": (
            "balancesheet",
            pro.balancesheet,
            ["ts_code", "ann_date", "end_date", "f_ann_date"],
        ),
        "cashflow": (
            "cashflow",
            pro.cashflow,
            ["ts_code", "ann_date", "end_date", "f_ann_date"],
        ),
    }
    selected_tables = list(FINANCIAL_TABLE_ORDER if tables is None else tables)
    unknown_tables = [table for table in selected_tables if table not in job_map]
    if unknown_tables:
        unknown = ", ".join(sorted(set(unknown_tables)))
        raise ValueError(f"未知财务表：{unknown}")
    return [job_map[table] for table in FINANCIAL_TABLE_ORDER if table in selected_tables]


def fetch_financials(
    start_date: str,
    end_date: str,
    token: Optional[str] = None,
    progress: Optional[ProgressCallback] = None,
    resume: bool = True,
    tables: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    pro = _pro_api(token)
    jobs = _financial_jobs(pro, tables)
    codes = _stock_codes(token)
    total_steps = len(jobs) * len(codes)
    completed_steps = 0
    failed_requests = 0
    skipped_items = 0
    error_samples: List[str] = []
    result: Dict[str, Any] = {table: 0 for table in FINANCIAL_TABLE_ORDER}
    code_set = set(codes)
    missing_by_table: Dict[str, dict[str, list[tuple[str, str]]]] = {}
    skipped_pairs = 0
    request_steps = 0
    for table, _, _ in jobs:
        missing_intervals = (
            missing_sync_intervals(table, codes, start_date, end_date)
            if resume
            else {code: [(start_date, end_date)] for code in codes}
        )
        missing_by_table[table] = missing_intervals
        skipped_pairs += len(code_set - set(missing_intervals.keys()))
        request_steps += sum(len(intervals) for intervals in missing_intervals.values())
    total_steps = skipped_pairs + request_steps
    active_total = request_steps
    active_completed = 0

    def progress_state() -> Dict[str, int]:
        return {
            "skipped_total": skipped_items,
            "active_total": active_total,
            "active_completed": active_completed,
            "active_remaining": max(0, active_total - active_completed),
        }

    _emit_progress(
        progress,
        phase="prepare",
        phase_label="准备同步财务数据",
        action="prepare",
        completed=completed_steps,
        total=total_steps,
        failed_requests=failed_requests,
        skipped_items=skipped_items,
        **result,
        **progress_state(),
    )

    for table, fetcher, keys in jobs:
        missing_intervals = missing_by_table[table]
        for code_index, ts_code in enumerate(codes, start=1):
            code_intervals = missing_intervals.get(ts_code, [])
            if not code_intervals:
                skipped_items += 1
                completed_steps += 1
                _emit_progress(
                    progress,
                    phase=table,
                    phase_label=f"财务数据 {table}",
                    action="skipped",
                    item=ts_code,
                    phase_completed=code_index,
                    phase_total=len(codes),
                    completed=completed_steps,
                    total=total_steps,
                    failed_requests=failed_requests,
                    skipped_items=skipped_items,
                    **result,
                    **progress_state(),
                )
                continue

            for gap_start, gap_end in code_intervals:
                item_label = (
                    ts_code
                    if gap_start == start_date and gap_end == end_date
                    else f"{ts_code} {gap_start}-{gap_end}"
                )
                _emit_progress(
                    progress,
                    phase=table,
                    phase_label=f"财务数据 {table}",
                    action="fetching",
                    item=item_label,
                    phase_completed=code_index - 1,
                    phase_total=len(codes),
                    completed=completed_steps,
                    total=total_steps,
                    failed_requests=failed_requests,
                    skipped_items=skipped_items,
                    **result,
                    **progress_state(),
                )
                df, error = _fetch_frame_with_retry(
                    lambda fetcher=fetcher, ts_code=ts_code, gap_start=gap_start, gap_end=gap_end: _fetch_financial_frame(
                        fetcher, ts_code, gap_start, gap_end
                    ),
                    table,
                    item_label,
                    progress,
                    completed_steps,
                    total_steps,
                    progress_extra=progress_state(),
                )
                if error:
                    failed_requests += 1
                    if len(error_samples) < 5:
                        error_samples.append(error)
                if not df.empty:
                    existing_keys = [key for key in keys if key in df.columns]
                    result[table] += upsert_table(table, df, existing_keys)
                append_update_log(table, gap_start, gap_end, len(df))
                status, status_error = _sync_progress_status(
                    error,
                    len(df),
                )
                record_sync_progress(
                    table,
                    ts_code,
                    gap_start,
                    gap_end,
                    len(df),
                    status,
                    status_error,
                )
                completed_steps += 1
                active_completed += 1
                _emit_progress(
                    progress,
                    phase=table,
                    phase_label=f"财务数据 {table}",
                    action="completed",
                    item=item_label,
                    phase_completed=code_index,
                    phase_total=len(codes),
                    completed=completed_steps,
                    total=total_steps,
                    failed_requests=failed_requests,
                    skipped_items=skipped_items,
                    last_rows=len(df),
                    **result,
                    **progress_state(),
                )

    missing_after = {
        table: missing_sync_intervals(table, codes, start_date, end_date)
        for table, _, _ in jobs
    }
    remaining_by_table = {
        table: sum(len(intervals) for intervals in missing_after[table].values())
        for table, _, _ in jobs
    }
    result["failed_requests"] = failed_requests
    result["skipped_items"] = skipped_items
    result["skipped_total"] = skipped_items
    result["active_total"] = active_total
    result["active_completed"] = active_completed
    result["active_remaining"] = max(0, active_total - active_completed)
    result["remaining_total"] = sum(remaining_by_table.values())
    for table in FINANCIAL_TABLE_ORDER:
        result[f"remaining_{table}"] = int(remaining_by_table.get(table, 0))
    result["error_samples"] = error_samples
    _emit_progress(
        progress,
        phase="done",
        phase_label="财务数据同步完成",
        action="completed",
        completed=total_steps,
        total=total_steps,
        **result,
    )
    return result
