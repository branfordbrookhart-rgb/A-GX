from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import uuid4

import pandas as pd

from strategy_tool.storage import BENCHMARK_INDEXES

from .sync_metadata import (
    ensure_metadata_tables,
    write_data_coverage,
    write_sync_progress,
    write_update_log,
)
from .sync_validate import check_data_exists
from .tushare_client import ensure_tushare_client, pro_api
from .upsert import upsert_dataframe


MARKET_DAILY_TYPE = "market_daily"
INDEX_CODES = tuple(BENCHMARK_INDEXES.keys())


def sync_market_daily(
    conn,
    trade_date: Optional[str] = None,
    token: Optional[str] = None,
    pro=None,
) -> dict[str, object]:
    ensure_metadata_tables(conn)
    client = ensure_tushare_client(pro or pro_api(token), conn=conn)
    target_date = str(trade_date or _latest_trade_date(conn, client))
    run_id = str(uuid4())
    result: dict[str, object] = {"run_id": run_id, "trade_date": target_date, "items": {}}
    items = result["items"]

    items["trade_cal"] = _run_step(
        conn,
        "trade_cal",
        target_date[:4],
        target_date[:4],
        "year",
        f"year:{target_date[:4]}",
        {"cal_date_prefix": target_date[:4]},
        lambda: _fetch_trade_cal(client, target_date[:4]),
        ["exchange", "cal_date"],
        run_id,
        item_key=target_date[:4],
    )
    items["stock_basic"] = _run_step(
        conn,
        "stock_basic",
        target_date,
        target_date,
        "snapshot",
        f"snapshot:{target_date}",
        {"row_exists": True},
        lambda: _fetch_stock_basic(client),
        ["ts_code"],
        run_id,
        item_key=target_date,
    )
    items["prices"] = _run_step(
        conn,
        "prices",
        target_date,
        target_date,
        MARKET_DAILY_TYPE,
        f"trade_date:{target_date}",
        {"trade_date": target_date},
        lambda: _fetch_prices(client, target_date),
        ["ts_code", "trade_date"],
        run_id,
        item_key=target_date,
    )
    items["daily_basic"] = _run_step(
        conn,
        "daily_basic",
        target_date,
        target_date,
        MARKET_DAILY_TYPE,
        f"trade_date:{target_date}",
        {"trade_date": target_date},
        lambda: client.query("daily_basic", ts_code="", trade_date=target_date),
        ["ts_code", "trade_date"],
        run_id,
        item_key=target_date,
        empty_is_failed=True,
    )
    index_summary = {"status": "success", "rows_inserted": 0, "failed": 0, "skipped": 0}
    for code in INDEX_CODES:
        index_result = _run_step(
            conn,
            "index_prices",
            target_date,
            target_date,
            MARKET_DAILY_TYPE,
            f"index:{code}:{target_date}",
            {"ts_code": code, "trade_date": target_date},
            lambda code=code: _fetch_index_prices(client, code, target_date),
            ["ts_code", "trade_date"],
            run_id,
            item_key=code,
            empty_is_failed=True,
        )
        index_summary["rows_inserted"] += int(index_result.get("rows_inserted") or 0)
        if index_result["status"] == "failed":
            index_summary["failed"] += 1
            index_summary["status"] = "failed"
        elif index_result["status"] == "skipped":
            index_summary["skipped"] += 1
    items["index_prices"] = index_summary
    items["namechange"] = _sync_namechanges(conn, client, target_date, run_id)
    return result


def _run_step(
    conn,
    table_name: str,
    start_date: str,
    end_date: str,
    data_type: str,
    scope_key: str,
    target_filters: dict[str, object],
    fetcher,
    key_cols: list[str],
    run_id: str,
    *,
    item_key: str,
    empty_is_failed: bool = False,
) -> dict[str, object]:
    key_params = {
        "data_type": data_type,
        "scope_key": scope_key,
        "target_filters": target_filters,
    }
    if _check_existing(conn, table_name, key_params):
        write_update_log(
            conn,
            module_name="sync_market_daily",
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
            module_name="sync_market_daily",
            table_name=table_name,
            item_key=item_key,
            start_date=start_date,
            end_date=end_date,
            row_count=0,
            status="skipped",
            message="coverage and target rows exist",
        )
        return {"status": "skipped", "rows_inserted": 0, "message": "coverage and target rows exist"}

    try:
        df = fetcher()
        df = df if isinstance(df, pd.DataFrame) else pd.DataFrame()
        if empty_is_failed and df.empty:
            raise RuntimeError("接口返回 0 行，未视为完成")
        result = upsert_dataframe(
            conn,
            table_name,
            df,
            key_cols,
            module_name="sync_market_daily",
            start_date=start_date,
            end_date=end_date,
            run_id=run_id,
        )
        status = "success" if result["status"] in {"success", "skipped"} else str(result["status"])
        write_data_coverage(
            conn,
            table_name=table_name,
            data_type=data_type,
            scope_key=scope_key,
            start_date=start_date,
            end_date=end_date,
            row_count=int(result["rows_inserted"] or 0),
            status="success",
            source="tushare",
        )
        write_sync_progress(
            conn,
            module_name="sync_market_daily",
            table_name=table_name,
            item_key=item_key,
            start_date=start_date,
            end_date=end_date,
            row_count=int(result["rows_inserted"] or 0),
            status=status,
        )
        return result
    except Exception as exc:
        message = str(exc)
        write_update_log(
            conn,
            module_name="sync_market_daily",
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
            module_name="sync_market_daily",
            table_name=table_name,
            item_key=item_key,
            start_date=start_date,
            end_date=end_date,
            row_count=0,
            status="failed",
            message=message,
        )
        return {"status": "failed", "rows_inserted": 0, "message": message}


def _check_existing(conn, table_name: str, key_params: dict[str, object]) -> bool:
    try:
        return check_data_exists(conn, table_name, key_params)
    except Exception:
        return False


def _latest_trade_date(conn, client) -> str:
    today = datetime.now().strftime("%Y%m%d")
    if _table_exists(conn, "trade_cal"):
        row = conn.execute(
            """
            SELECT max(CAST(cal_date AS VARCHAR))
            FROM trade_cal
            WHERE CAST(cal_date AS VARCHAR) <= ? AND CAST(is_open AS VARCHAR) = '1'
            """,
            [today],
        ).fetchone()
        if row and row[0]:
            return str(row[0])
    year = today[:4]
    cal = _fetch_trade_cal(client, year)
    if not cal.empty:
        upsert_dataframe(
            conn,
            "trade_cal",
            cal,
            ["exchange", "cal_date"],
            module_name="sync_market_daily",
            start_date=f"{year}0101",
            end_date=f"{year}1231",
        )
        open_dates = cal[
            (cal["cal_date"].astype(str) <= today) & (cal["is_open"].astype(str) == "1")
        ]["cal_date"].astype(str)
        if not open_dates.empty:
            return str(open_dates.max())
    return today


def _fetch_trade_cal(client, year: str) -> pd.DataFrame:
    return client.query("trade_cal", exchange="SSE", start_date=f"{year}0101", end_date=f"{year}1231")


def _fetch_stock_basic(client) -> pd.DataFrame:
    frames = []
    for status in ("L", "D", "P"):
        df = client.query(
            "stock_basic",
            exchange="",
            list_status=status,
            fields="ts_code,symbol,name,area,industry,market,list_date,delist_date,list_status",
        )
        if df is not None and not df.empty:
            frames.append(df)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _fetch_prices(client, trade_date: str) -> pd.DataFrame:
    daily = client.query("daily", trade_date=trade_date)
    daily = daily if isinstance(daily, pd.DataFrame) else pd.DataFrame()
    if daily.empty:
        return daily
    adj = client.query("adj_factor", ts_code="", trade_date=trade_date)
    limits = client.query("stk_limit", trade_date=trade_date)
    merged = daily.copy()
    if _has_merge_keys(adj):
        merged = merged.merge(adj, on=["ts_code", "trade_date"], how="left")
    if _has_merge_keys(limits):
        limit_cols = [
            col
            for col in ["ts_code", "trade_date", "up_limit", "down_limit"]
            if col in limits.columns
        ]
        merged = merged.merge(limits[limit_cols], on=["ts_code", "trade_date"], how="left")
    return merged


def _fetch_index_prices(client, code: str, trade_date: str) -> pd.DataFrame:
    df = client.query("index_daily", ts_code=code, start_date=trade_date, end_date=trade_date)
    df = df if isinstance(df, pd.DataFrame) else pd.DataFrame()
    if not df.empty and "ts_code" not in df.columns:
        df["ts_code"] = code
    return df


def _sync_namechanges(conn, client, trade_date: str, run_id: str) -> dict[str, object]:
    if not _table_exists(conn, "stock_basic"):
        return {"status": "skipped", "rows_inserted": 0, "message": "stock_basic unavailable"}
    codes = [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT CAST(ts_code AS VARCHAR) FROM stock_basic WHERE ts_code IS NOT NULL"
        ).fetchall()
    ]
    summary = {"status": "success", "rows_inserted": 0, "failed": 0, "skipped": 0}
    for code in codes:
        scope_key = f"ts_code:{code}"
        if _coverage_exists(conn, "namechange", "namechange", scope_key):
            summary["skipped"] += 1
            write_sync_progress(
                conn,
                module_name="sync_market_daily",
                table_name="namechange",
                item_key=code,
                start_date=trade_date,
                end_date=trade_date,
                row_count=0,
                status="skipped",
                message="coverage exists",
            )
            continue
        try:
            df = client.query("namechange", ts_code=code)
            df = df if isinstance(df, pd.DataFrame) else pd.DataFrame()
            if not df.empty:
                result = upsert_dataframe(
                    conn,
                    "namechange",
                    df,
                    ["ts_code", "start_date", "name"],
                    module_name="sync_market_daily",
                    start_date=trade_date,
                    end_date=trade_date,
                    run_id=run_id,
                )
                row_count = int(result["rows_inserted"] or 0)
            else:
                row_count = 0
                write_update_log(
                    conn,
                    module_name="sync_market_daily",
                    table_name="namechange",
                    start_date=trade_date,
                    end_date=trade_date,
                    status="skipped",
                    rows_inserted=0,
                    run_id=run_id,
                    remark="empty namechange result",
                )
            write_data_coverage(
                conn,
                table_name="namechange",
                data_type="namechange",
                scope_key=scope_key,
                start_date=trade_date,
                end_date=trade_date,
                ts_code=code,
                row_count=row_count,
                status="success",
                source="tushare",
                remark="empty_result" if row_count == 0 else "",
            )
            write_sync_progress(
                conn,
                module_name="sync_market_daily",
                table_name="namechange",
                item_key=code,
                start_date=trade_date,
                end_date=trade_date,
                row_count=row_count,
                status="success",
            )
            summary["rows_inserted"] += row_count
        except Exception as exc:
            summary["failed"] += 1
            summary["status"] = "failed"
            write_update_log(
                conn,
                module_name="sync_market_daily",
                table_name="namechange",
                start_date=trade_date,
                end_date=trade_date,
                status="failed",
                rows_inserted=0,
                error_message=str(exc),
                run_id=run_id,
            )
            write_sync_progress(
                conn,
                module_name="sync_market_daily",
                table_name="namechange",
                item_key=code,
                start_date=trade_date,
                end_date=trade_date,
                row_count=0,
                status="failed",
                message=str(exc),
            )
    return summary


def _coverage_exists(conn, table_name: str, data_type: str, scope_key: str) -> bool:
    return bool(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM data_coverage
            WHERE table_name = ?
              AND data_type = ?
              AND scope_key = ?
              AND status = 'success'
            """,
            [table_name, data_type, scope_key],
        ).fetchone()[0]
    )


def _has_merge_keys(df: pd.DataFrame) -> bool:
    return isinstance(df, pd.DataFrame) and not df.empty and {"ts_code", "trade_date"}.issubset(df.columns)


def _table_exists(conn, table_name: str) -> bool:
    return bool(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM information_schema.tables
            WHERE table_schema = 'main' AND table_name = ?
            """,
            [table_name],
        ).fetchone()[0]
    )
