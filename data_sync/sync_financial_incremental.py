from __future__ import annotations

from datetime import datetime
import logging
from typing import Callable, Optional
from uuid import uuid4

import pandas as pd

from .sync_metadata import (
    ensure_metadata_tables,
    write_data_coverage,
    write_financial_update_log,
    write_sync_progress,
    write_update_log,
)
from .sync_validate import check_data_exists
from .tushare_client import ensure_tushare_client, pro_api
from .upsert import upsert_dataframe
from strategy_tool.config import is_sync_paused


FINANCIAL_INCREMENTAL_TYPE = "financial_incremental"
DEFAULT_FINANCIAL_TABLES = ("fina_indicator", "income", "cashflow")
ALL_FINANCIAL_TABLES = ("fina_indicator", "income", "cashflow", "balancesheet")
ProgressCallback = Callable[[dict[str, object]], None]
LARGE_INCREMENTAL_TASK_THRESHOLD = 1000
FULL_MARKET_GUARD_RATIO = 0.8
logger = logging.getLogger(__name__)


def sync_financial_incremental(
    conn,
    days: int = 7,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    token: Optional[str] = None,
    pro=None,
    today: Optional[str] = None,
    include_balancesheet: bool = False,
    progress: Optional[ProgressCallback] = None,
    confirm_large_task: bool = False,
) -> dict[str, object]:
    ensure_metadata_tables(conn)
    client = ensure_tushare_client(pro or pro_api(token), conn=conn)
    end_date, start_date = _resolve_date_range(days, today, start_date, end_date)
    run_id = str(uuid4())
    tables = ALL_FINANCIAL_TABLES if include_balancesheet else DEFAULT_FINANCIAL_TABLES
    if is_sync_paused():
        result = _initial_result(run_id, start_date, end_date, tables, 0, 0, 0)
        result["status"] = "paused"
        result["message"] = "同步已暂停"
        _emit_progress(progress, phase="paused", action="paused", completed=0, total=0, **result)
        return result
    disclosures, disclosure_debug = fetch_disclosure_records_by_date_range(
        start_date,
        end_date,
        pro=client,
        conn=conn,
        return_debug=True,
    )
    unique_stocks = len({row["ts_code"] for row in disclosures})
    tasks_total = len(disclosures) * len(tables)
    disclosure_debug["final_tasks_total"] = tasks_total
    logger.info(
        "disclosure_date range %s-%s actual_date_hits=%s ann_date_hits=%s "
        "unique_disclosures=%s final_tasks_total=%s sample=%s",
        start_date,
        end_date,
        disclosure_debug.get("actual_date_hits"),
        disclosure_debug.get("ann_date_hits"),
        disclosure_debug.get("unique_disclosures"),
        tasks_total,
        disclosure_debug.get("sample_records"),
    )
    result = _initial_result(run_id, start_date, end_date, tables, len(disclosures), unique_stocks, tasks_total)
    result["disclosure_debug"] = disclosure_debug
    if not disclosures:
        result["status"] = "empty"
        result["message"] = "该区间未查询到披露记录，请检查 disclosure_date 查询参数。"
        _emit_progress(progress, phase="done", action="completed", completed=0, total=0, **result)
        return result

    stock_basic_count = _stock_basic_count(conn)
    if stock_basic_count and unique_stocks >= int(stock_basic_count * FULL_MARKET_GUARD_RATIO):
        result["status"] = "blocked_full_market_like"
        result["message"] = "披露股票数量接近全市场股票数，已停止以避免误触全市场补全"
        _emit_progress(progress, phase="blocked", action="blocked", completed=0, total=tasks_total, **result)
        return result

    if tasks_total > LARGE_INCREMENTAL_TASK_THRESHOLD and not confirm_large_task:
        result["status"] = "blocked_large_task"
        result["message"] = "当前任务数量过大，可能错误进入全市场补全路径，请确认是否继续。"
        _emit_progress(progress, phase="blocked", action="blocked", completed=0, total=tasks_total, **result)
        return result

    _emit_progress(progress, phase="discovery", action="completed", completed=0, total=tasks_total, **result)

    for disclosure in disclosures:
        ts_code = disclosure["ts_code"]
        report_period = disclosure["end_date"]
        ann_date = disclosure["ann_date"]
        disclosure_date = disclosure["disclosure_date"]
        for table_name in tables:
            if is_sync_paused():
                result["status"] = "paused"
                result["message"] = "同步已暂停"
                _emit_progress(
                    progress,
                    phase="paused",
                    action="paused",
                    item=f"{table_name} {ts_code}",
                    completed=result["tasks_completed"],
                    total=tasks_total,
                    **result,
                )
                return result
            table_result = _sync_financial_table(
                conn,
                client,
                table_name,
                ts_code,
                report_period,
                ann_date,
                disclosure_date,
                run_id,
            )
            status = str(table_result["status"])
            result["tables"][table_name][status] += 1
            result["tables"][table_name]["rows_inserted"] += int(
                table_result.get("rows_inserted") or 0
            )
            result["tasks_completed"] += 1
            if status == "success":
                result["tasks_success"] += 1
            elif status == "skipped":
                result["tasks_skipped"] += 1
            elif status == "failed":
                result["tasks_failed"] += 1
            _emit_progress(
                progress,
                phase=table_name,
                action=status,
                item=f"{ts_code} {report_period} {ann_date}",
                completed=result["tasks_completed"],
                total=tasks_total,
                **result,
            )
    result["status"] = "completed"
    _emit_progress(progress, phase="done", action="completed", completed=tasks_total, total=tasks_total, **result)
    return result


def _resolve_date_range(
    days: int,
    today: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
) -> tuple[str, str]:
    resolved_end = str(end_date or today or datetime.now().strftime("%Y%m%d"))
    if start_date:
        return resolved_end, str(start_date)
    resolved_start = (
        pd.to_datetime(resolved_end, format="%Y%m%d") - pd.Timedelta(days=max(1, int(days)) - 1)
    ).strftime("%Y%m%d")
    return resolved_end, resolved_start


def _emit_progress(progress: Optional[ProgressCallback], **payload: object) -> None:
    if progress:
        progress(payload)


def _initial_result(
    run_id: str,
    start_date: str,
    end_date: str,
    tables: tuple[str, ...],
    disclosures: int,
    unique_stocks: int,
    tasks_total: int,
) -> dict[str, object]:
    return {
        "run_id": run_id,
        "start_date": start_date,
        "end_date": end_date,
        "disclosures": disclosures,
        "unique_disclosures": disclosures,
        "unique_stocks": unique_stocks,
        "core_tables": list(tables),
        "tasks_total": tasks_total,
        "tasks_completed": 0,
        "tasks_success": 0,
        "tasks_skipped": 0,
        "tasks_failed": 0,
        "status": "running",
        "tables": {
            table: {"success": 0, "failed": 0, "skipped": 0, "rows_inserted": 0}
            for table in ALL_FINANCIAL_TABLES
        },
    }


def _stock_basic_count(conn) -> int:
    try:
        rows = conn.execute(
            "SELECT COUNT(DISTINCT ts_code) FROM stock_basic WHERE ts_code IS NOT NULL"
        ).fetchone()
    except Exception:
        return 0
    return int(rows[0] or 0) if rows else 0


def _recent_disclosures(client, start_date: str, end_date: str) -> list[dict[str, str]]:
    return fetch_disclosure_records_by_date_range(start_date, end_date, pro=client)


def fetch_disclosure_records_by_date_range(
    start_date: str,
    end_date: str,
    pro=None,
    token: Optional[str] = None,
    conn=None,
    return_debug: bool = False,
) -> list[dict[str, str]] | tuple[list[dict[str, str]], dict[str, object]]:
    if conn is not None:
        ensure_metadata_tables(conn)
    client = ensure_tushare_client(pro or pro_api(token), conn=conn)
    days = _date_range_days(start_date, end_date)
    debug: dict[str, object] = {
        "query_start_date": str(start_date),
        "query_end_date": str(end_date),
        "query_days": len(days),
        "actual_date_requests": 0,
        "ann_date_requests": 0,
        "total_requests": 0,
        "cache_hits": 0,
        "raw_hit_records": 0,
        "actual_date_hits": 0,
        "ann_date_hits": 0,
        "fallback_report_periods": [],
        "fallback_hits": 0,
        "unique_disclosures": 0,
        "sample_records": [],
        "final_tasks_total": 0,
    }
    rows: list[dict[str, str]] = []
    for day in days:
        actual_df, actual_from_cache = _get_disclosure_date_query(conn, client, "actual_date", day)
        if actual_from_cache:
            debug["cache_hits"] = int(debug["cache_hits"]) + 1
        else:
            debug["actual_date_requests"] = int(debug["actual_date_requests"]) + 1
            debug["total_requests"] = int(debug["total_requests"]) + 1
        debug["actual_date_hits"] = int(debug["actual_date_hits"]) + _row_count(actual_df)
        debug["raw_hit_records"] = int(debug["raw_hit_records"]) + _row_count(actual_df)
        rows.extend(_normalize_disclosure_rows(actual_df, start_date, end_date))

        ann_df, ann_from_cache = _get_disclosure_date_query(conn, client, "ann_date", day)
        if ann_from_cache:
            debug["cache_hits"] = int(debug["cache_hits"]) + 1
        else:
            debug["ann_date_requests"] = int(debug["ann_date_requests"]) + 1
            debug["total_requests"] = int(debug["total_requests"]) + 1
        debug["ann_date_hits"] = int(debug["ann_date_hits"]) + _row_count(ann_df)
        debug["raw_hit_records"] = int(debug["raw_hit_records"]) + _row_count(ann_df)
        rows.extend(_normalize_disclosure_rows(ann_df, start_date, end_date))

    records = _dedupe_disclosure_rows(rows)
    debug["unique_disclosures"] = len(records)
    debug["sample_records"] = [
        {
            "ts_code": row["ts_code"],
            "end_date": row["end_date"],
            "ann_date": row["ann_date"],
            "actual_date": row["actual_date"],
        }
        for row in records[:20]
    ]
    if return_debug:
        return records, debug
    return records


def _call_disclosure_date(client, **kwargs: str) -> pd.DataFrame:
    df = client.query("disclosure_date", **kwargs)
    return df if isinstance(df, pd.DataFrame) else pd.DataFrame()


def _get_disclosure_date_query(
    conn,
    client,
    query_type: str,
    query_date: str,
) -> tuple[pd.DataFrame, bool]:
    if conn is not None and _disclosure_query_cache_exists(conn, query_type, query_date):
        return _read_disclosure_query_cache(conn, query_type, query_date), True
    try:
        df = _call_disclosure_date(client, **{query_type: query_date})
    except Exception as exc:
        if conn is not None:
            write_update_log(
                conn,
                module_name="sync_financial_incremental",
                table_name="disclosure_date",
                start_date=query_date,
                end_date=query_date,
                status="failed",
                rows_inserted=0,
                error_message=str(exc),
                remark=f"{query_type}:{query_date}",
            )
        return pd.DataFrame(), False
    df = df if isinstance(df, pd.DataFrame) else pd.DataFrame()
    if conn is not None:
        _write_disclosure_query_cache(conn, df, query_type, query_date)
    return df, False


def _disclosure_query_cache_exists(conn, query_type: str, query_date: str) -> bool:
    scope_key = f"{query_type}:{query_date}"
    return bool(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM data_coverage
            WHERE table_name = 'disclosure_date'
              AND data_type = 'disclosure_query'
              AND scope_key = ?
              AND status = 'success'
            """,
            [scope_key],
        ).fetchone()[0]
    )


def _read_disclosure_query_cache(conn, query_type: str, query_date: str) -> pd.DataFrame:
    rows = conn.execute(
        """
        SELECT ts_code, ann_date, end_date, pre_date, actual_date, modify_date
        FROM disclosure_date_records
        WHERE query_type = ? AND query_date = ?
        """,
        [query_type, query_date],
    ).fetchdf()
    return rows if isinstance(rows, pd.DataFrame) else pd.DataFrame()


def _write_disclosure_query_cache(
    conn,
    df: pd.DataFrame,
    query_type: str,
    query_date: str,
) -> None:
    row_count = _row_count(df)
    if row_count:
        cache_df = _disclosure_cache_frame(df, query_type, query_date)
        upsert_dataframe(
            conn,
            "disclosure_date_records",
            cache_df,
            ["ts_code", "end_date", "ann_date", "actual_date", "query_type"],
            module_name="sync_financial_incremental",
            start_date=query_date,
            end_date=query_date,
            remark=f"{query_type}:{query_date}",
        )
    write_data_coverage(
        conn,
        table_name="disclosure_date",
        data_type="disclosure_query",
        scope_key=f"{query_type}:{query_date}",
        start_date=query_date,
        end_date=query_date,
        row_count=row_count,
        status="success",
        source="tushare",
    )


def _disclosure_cache_frame(df: pd.DataFrame, query_type: str, query_date: str) -> pd.DataFrame:
    cache_df = df.copy()
    for column in ("ts_code", "ann_date", "end_date", "pre_date", "actual_date", "modify_date"):
        if column not in cache_df.columns:
            cache_df[column] = ""
        cache_df[column] = cache_df[column].fillna("").astype(str)
    cache_df["query_type"] = query_type
    cache_df["query_date"] = query_date
    cache_df["updated_at"] = datetime.now()
    return cache_df[
        [
            "ts_code",
            "ann_date",
            "end_date",
            "pre_date",
            "actual_date",
            "modify_date",
            "query_type",
            "query_date",
            "updated_at",
        ]
    ]


def _row_count(df: pd.DataFrame) -> int:
    return int(len(df.index)) if isinstance(df, pd.DataFrame) else 0


def _normalize_disclosure_rows(
    df: pd.DataFrame,
    start_date: str,
    end_date: str,
) -> list[dict[str, str]]:
    if df is None or df.empty:
        return []
    rows: list[dict[str, str]] = []
    for record in df.to_dict("records"):
        ts_code = _str_value(record.get("ts_code"))
        report_period = _str_value(record.get("end_date") or record.get("period"))
        ann_date = _str_value(record.get("ann_date") or record.get("actual_date"))
        actual_date = _str_value(record.get("actual_date") or ann_date)
        if not ts_code or not report_period or not ann_date:
            continue
        if not _record_in_disclosure_range(actual_date, ann_date, start_date, end_date):
            continue
        rows.append(
            {
                "ts_code": ts_code,
                "end_date": report_period,
                "ann_date": ann_date,
                "actual_date": actual_date,
                "disclosure_date": actual_date or ann_date,
            }
        )
    return rows


def _record_in_disclosure_range(
    actual_date: str,
    ann_date: str,
    start_date: str,
    end_date: str,
) -> bool:
    return any(start_date <= date_text <= end_date for date_text in (actual_date, ann_date) if date_text)


def _dedupe_disclosure_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    deduped = {
        (row["ts_code"], row["end_date"], row["ann_date"]): row
        for row in rows
    }
    return list(deduped.values())


def _date_range_days(start_date: str, end_date: str) -> list[str]:
    dates = pd.date_range(
        start=pd.to_datetime(start_date, format="%Y%m%d"),
        end=pd.to_datetime(end_date, format="%Y%m%d"),
        freq="D",
    )
    return [date.strftime("%Y%m%d") for date in dates]


def _infer_report_periods(start_date: str, end_date: str) -> list[str]:
    start = pd.to_datetime(start_date, format="%Y%m%d")
    end = pd.to_datetime(end_date, format="%Y%m%d")
    periods: list[str] = []
    for year in range(int(start.year), int(end.year) + 1):
        periods.extend(
            [
                f"{year - 1}1231",
                f"{year}0331",
                f"{year}0630",
                f"{year}0930",
            ]
        )
    return list(dict.fromkeys(periods))


def _sync_financial_table(
    conn,
    client,
    table_name: str,
    ts_code: str,
    report_period: str,
    ann_date: str,
    disclosure_date: str,
    run_id: str,
) -> dict[str, object]:
    scope_key = f"{ts_code}:{report_period}:{ann_date}"
    start_date = disclosure_date
    end_date = disclosure_date
    if _financial_data_exists(conn, table_name, ts_code, report_period, ann_date):
        write_update_log(
            conn,
            module_name="sync_financial_incremental",
            table_name=table_name,
            start_date=start_date,
            end_date=end_date,
            status="skipped",
            rows_inserted=0,
            run_id=run_id,
            remark="coverage and target rows exist",
        )
        write_sync_progress(
            conn,
            module_name="sync_financial_incremental",
            table_name=table_name,
            item_key=ts_code,
            start_date=start_date,
            end_date=end_date,
            row_count=0,
            status="skipped",
            message="coverage and target rows exist",
        )
        write_financial_update_log(
            conn,
            run_id=run_id,
            table_name=table_name,
            ts_code=ts_code,
            end_date=report_period,
            ann_date=ann_date,
            disclosure_date=disclosure_date,
            status="skipped",
            row_count=0,
        )
        return {"status": "skipped", "rows_inserted": 0}

    try:
        df = _fetch_table(client, table_name, ts_code, report_period, ann_date)
        df = df if isinstance(df, pd.DataFrame) else pd.DataFrame()
        if not df.empty:
            if "ts_code" not in df.columns:
                df["ts_code"] = ts_code
            if "end_date" not in df.columns:
                df["end_date"] = report_period
            if "ann_date" not in df.columns:
                df["ann_date"] = ann_date
            df = df[
                (df["ts_code"].astype(str) == ts_code)
                & (df["end_date"].astype(str) == report_period)
                & (df["ann_date"].astype(str) == ann_date)
            ].copy()
        result = upsert_dataframe(
            conn,
            table_name,
            df,
            ["ts_code", "end_date", "ann_date"],
            module_name="sync_financial_incremental",
            start_date=start_date,
            end_date=end_date,
            run_id=run_id,
        )
        rows = int(result["rows_inserted"] or 0)
        write_data_coverage(
            conn,
            table_name=table_name,
            data_type=FINANCIAL_INCREMENTAL_TYPE,
            scope_key=scope_key,
            start_date=start_date,
            end_date=end_date,
            ts_code=ts_code,
            report_period=report_period,
            ann_date=ann_date,
            row_count=rows,
            status="success",
            source="tushare",
        )
        write_sync_progress(
            conn,
            module_name="sync_financial_incremental",
            table_name=table_name,
            item_key=ts_code,
            start_date=start_date,
            end_date=end_date,
            row_count=rows,
            status="success",
        )
        write_financial_update_log(
            conn,
            run_id=run_id,
            table_name=table_name,
            ts_code=ts_code,
            end_date=report_period,
            ann_date=ann_date,
            disclosure_date=disclosure_date,
            status="success",
            row_count=rows,
        )
        return {"status": "success", "rows_inserted": rows}
    except Exception as exc:
        message = str(exc)
        write_update_log(
            conn,
            module_name="sync_financial_incremental",
            table_name=table_name,
            start_date=start_date,
            end_date=end_date,
            status="failed",
            rows_inserted=0,
            error_message=message,
            run_id=run_id,
        )
        write_sync_progress(
            conn,
            module_name="sync_financial_incremental",
            table_name=table_name,
            item_key=ts_code,
            start_date=start_date,
            end_date=end_date,
            row_count=0,
            status="failed",
            message=message,
        )
        write_financial_update_log(
            conn,
            run_id=run_id,
            table_name=table_name,
            ts_code=ts_code,
            end_date=report_period,
            ann_date=ann_date,
            disclosure_date=disclosure_date,
            status="failed",
            row_count=0,
            error_message=message,
        )
        return {"status": "failed", "rows_inserted": 0, "message": message}


def _financial_data_exists(
    conn,
    table_name: str,
    ts_code: str,
    report_period: str,
    ann_date: str,
) -> bool:
    return check_data_exists(
        conn,
        table_name,
        {
            "data_type": FINANCIAL_INCREMENTAL_TYPE,
            "scope_key": f"{ts_code}:{report_period}:{ann_date}",
            "target_filters": {
                "ts_code": ts_code,
                "end_date": report_period,
                "ann_date": ann_date,
            },
        },
    )


def _fetch_table(client, table_name: str, ts_code: str, report_period: str, ann_date: str) -> pd.DataFrame:
    attempts = (
        {"ts_code": ts_code, "period": report_period, "ann_date": ann_date},
        {"ts_code": ts_code, "end_date": report_period, "ann_date": ann_date},
        {"ts_code": ts_code, "start_date": ann_date, "end_date": ann_date},
    )
    last_error: Exception | None = None
    for kwargs in attempts:
        try:
            return client.query(table_name, **kwargs)
        except (TypeError, KeyError) as exc:
            last_error = exc
    if last_error:
        raise last_error
    return pd.DataFrame()


def _str_value(value: object) -> str:
    if value is None or pd.isna(value):
        return ""
    return str(value)
