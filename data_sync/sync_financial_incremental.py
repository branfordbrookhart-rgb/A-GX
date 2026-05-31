from __future__ import annotations

from datetime import datetime
from typing import Optional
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
from .tushare_client import pro_api
from .upsert import upsert_dataframe


FINANCIAL_INCREMENTAL_TYPE = "financial_incremental"
DEFAULT_FINANCIAL_TABLES = ("fina_indicator", "income", "cashflow")
ALL_FINANCIAL_TABLES = ("fina_indicator", "income", "cashflow", "balancesheet")


def sync_financial_incremental(
    conn,
    days: int = 7,
    token: Optional[str] = None,
    pro=None,
    today: Optional[str] = None,
    include_balancesheet: bool = False,
) -> dict[str, object]:
    ensure_metadata_tables(conn)
    client = pro or pro_api(token)
    end_date = str(today or datetime.now().strftime("%Y%m%d"))
    start_date = (
        pd.to_datetime(end_date, format="%Y%m%d") - pd.Timedelta(days=max(1, int(days)) - 1)
    ).strftime("%Y%m%d")
    run_id = str(uuid4())
    disclosures = _recent_disclosures(client, start_date, end_date)
    tables = ALL_FINANCIAL_TABLES if include_balancesheet else DEFAULT_FINANCIAL_TABLES
    result = {
        "run_id": run_id,
        "start_date": start_date,
        "end_date": end_date,
        "disclosures": len(disclosures),
        "tables": {
            table: {"success": 0, "failed": 0, "skipped": 0, "rows_inserted": 0}
            for table in ALL_FINANCIAL_TABLES
        },
    }

    for disclosure in disclosures:
        ts_code = disclosure["ts_code"]
        report_period = disclosure["end_date"]
        ann_date = disclosure["ann_date"]
        disclosure_date = disclosure["disclosure_date"]
        for table_name in tables:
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
    return result


def _recent_disclosures(client, start_date: str, end_date: str) -> list[dict[str, str]]:
    df = client.disclosure_date(start_date=start_date, end_date=end_date)
    if df is None or df.empty:
        return []
    rows = []
    for record in df.to_dict("records"):
        ts_code = _str_value(record.get("ts_code"))
        report_period = _str_value(record.get("end_date") or record.get("period"))
        ann_date = _str_value(record.get("ann_date") or record.get("actual_date"))
        actual_date = _str_value(record.get("actual_date") or ann_date)
        if not ts_code or not report_period or not ann_date:
            continue
        if actual_date and (actual_date < start_date or actual_date > end_date):
            continue
        rows.append(
            {
                "ts_code": ts_code,
                "end_date": report_period,
                "ann_date": ann_date,
                "disclosure_date": actual_date or ann_date,
            }
        )
    deduped = {
        (row["ts_code"], row["end_date"], row["ann_date"]): row
        for row in rows
    }
    return list(deduped.values())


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
    fetcher = getattr(client, table_name)
    attempts = (
        {"ts_code": ts_code, "period": report_period, "ann_date": ann_date},
        {"ts_code": ts_code, "end_date": report_period, "ann_date": ann_date},
        {"ts_code": ts_code, "start_date": ann_date, "end_date": ann_date},
    )
    last_error: Exception | None = None
    for kwargs in attempts:
        try:
            return fetcher(**kwargs)
        except (TypeError, KeyError) as exc:
            last_error = exc
    if last_error:
        raise last_error
    return pd.DataFrame()


def _str_value(value: object) -> str:
    if value is None or pd.isna(value):
        return ""
    return str(value)
