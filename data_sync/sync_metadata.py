from __future__ import annotations

import json
from datetime import datetime
from typing import Optional
from uuid import uuid4


UPDATE_LOG_COLUMNS: dict[str, str] = {
    "run_id": "VARCHAR",
    "module_name": "VARCHAR",
    "table_name": "VARCHAR",
    "start_date": "VARCHAR",
    "end_date": "VARCHAR",
    "status": "VARCHAR",
    "rows_inserted": "BIGINT",
    "rows_updated_or_deleted": "BIGINT",
    "error_message": "VARCHAR",
    "started_at": "TIMESTAMP",
    "finished_at": "TIMESTAMP",
    "remark": "VARCHAR",
    "module": "VARCHAR",
    "row_count": "BIGINT",
    "updated_at": "TIMESTAMP",
}

SYNC_PROGRESS_COLUMNS: dict[str, str] = {
    "module_name": "VARCHAR",
    "table_name": "VARCHAR",
    "last_success_date": "VARCHAR",
    "last_run_time": "TIMESTAMP",
    "status": "VARCHAR",
    "message": "VARCHAR",
    "module": "VARCHAR",
    "item_key": "VARCHAR",
    "start_date": "VARCHAR",
    "end_date": "VARCHAR",
    "row_count": "BIGINT",
    "error": "VARCHAR",
    "updated_at": "TIMESTAMP",
}

DATA_COVERAGE_COLUMNS: dict[str, str] = {
    "id": "VARCHAR",
    "table_name": "VARCHAR",
    "data_type": "VARCHAR",
    "scope_key": "VARCHAR",
    "start_date": "VARCHAR",
    "end_date": "VARCHAR",
    "ts_code": "VARCHAR",
    "report_period": "VARCHAR",
    "ann_date": "VARCHAR",
    "row_count": "BIGINT",
    "status": "VARCHAR",
    "source": "VARCHAR",
    "updated_at": "TIMESTAMP",
    "remark": "VARCHAR",
}

FINANCIAL_UPDATE_LOG_COLUMNS: dict[str, str] = {
    "run_id": "VARCHAR",
    "table_name": "VARCHAR",
    "ts_code": "VARCHAR",
    "end_date": "VARCHAR",
    "ann_date": "VARCHAR",
    "disclosure_date": "VARCHAR",
    "status": "VARCHAR",
    "row_count": "BIGINT",
    "error_message": "VARCHAR",
    "updated_at": "TIMESTAMP",
}

VALIDATION_REPORT_COLUMNS: dict[str, str] = {
    "run_id": "VARCHAR",
    "trade_date": "VARCHAR",
    "status": "VARCHAR",
    "report_json": "VARCHAR",
    "created_at": "TIMESTAMP",
}

DISCLOSURE_DATE_RECORD_COLUMNS: dict[str, str] = {
    "ts_code": "VARCHAR",
    "ann_date": "VARCHAR",
    "end_date": "VARCHAR",
    "pre_date": "VARCHAR",
    "actual_date": "VARCHAR",
    "modify_date": "VARCHAR",
    "query_type": "VARCHAR",
    "query_date": "VARCHAR",
    "updated_at": "TIMESTAMP",
}


def ensure_metadata_tables(conn) -> None:
    _ensure_table(conn, "update_log", UPDATE_LOG_COLUMNS)
    _ensure_table(conn, "sync_progress", SYNC_PROGRESS_COLUMNS)
    _ensure_table(conn, "data_coverage", DATA_COVERAGE_COLUMNS)
    _ensure_table(conn, "financial_update_log", FINANCIAL_UPDATE_LOG_COLUMNS)
    _ensure_table(conn, "validation_report", VALIDATION_REPORT_COLUMNS)
    _ensure_table(conn, "disclosure_date_records", DISCLOSURE_DATE_RECORD_COLUMNS)


def write_update_log(
    conn,
    *,
    module_name: str,
    table_name: str,
    start_date: str = "",
    end_date: str = "",
    status: str,
    rows_inserted: int = 0,
    rows_updated_or_deleted: int = 0,
    error_message: str = "",
    run_id: Optional[str] = None,
    started_at: Optional[datetime] = None,
    finished_at: Optional[datetime] = None,
    remark: str = "",
) -> str:
    ensure_metadata_tables(conn)
    run_id = run_id or str(uuid4())
    started_at = started_at or datetime.now()
    finished_at = finished_at or datetime.now()
    row_count = int(rows_inserted or 0)
    conn.execute(
        """
        INSERT INTO update_log (
            run_id, module_name, table_name, start_date, end_date, status,
            rows_inserted, rows_updated_or_deleted, error_message,
            started_at, finished_at, remark, module, row_count, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            run_id,
            module_name,
            table_name,
            start_date,
            end_date,
            status,
            int(rows_inserted or 0),
            int(rows_updated_or_deleted or 0),
            error_message or "",
            started_at,
            finished_at,
            remark or "",
            table_name,
            row_count,
            finished_at,
        ],
    )
    return run_id


def write_sync_progress(
    conn,
    *,
    module_name: str,
    table_name: str,
    item_key: str,
    start_date: str,
    end_date: str,
    row_count: int,
    status: str,
    message: str = "",
) -> None:
    ensure_metadata_tables(conn)
    now = datetime.now()
    conn.execute(
        """
        DELETE FROM sync_progress
        WHERE module = ? AND item_key = ? AND start_date = ? AND end_date = ?
        """,
        [table_name, item_key, start_date, end_date],
    )
    conn.execute(
        """
        INSERT INTO sync_progress (
            module_name, table_name, last_success_date, last_run_time,
            status, message, module, item_key, start_date, end_date,
            row_count, error, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            module_name,
            table_name,
            end_date if status == "success" else "",
            now,
            status,
            message or "",
            table_name,
            item_key,
            start_date,
            end_date,
            int(row_count or 0),
            "" if status == "success" else (message or ""),
            now,
        ],
    )


def write_data_coverage(
    conn,
    *,
    table_name: str,
    data_type: str,
    scope_key: str,
    start_date: str,
    end_date: str,
    row_count: int,
    status: str,
    source: str,
    ts_code: str = "",
    report_period: str = "",
    ann_date: str = "",
    remark: str = "",
) -> None:
    ensure_metadata_tables(conn)
    if status == "success":
        conn.execute(
            """
            DELETE FROM data_coverage
            WHERE table_name = ?
              AND data_type = ?
              AND scope_key = ?
              AND source = ?
              AND status = 'success'
            """,
            [table_name, data_type, scope_key, source],
        )
    conn.execute(
        """
        INSERT INTO data_coverage (
            id, table_name, data_type, scope_key, start_date, end_date,
            ts_code, report_period, ann_date, row_count, status, source,
            updated_at, remark
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            str(uuid4()),
            table_name,
            data_type,
            scope_key,
            start_date,
            end_date,
            ts_code or "",
            report_period or "",
            ann_date or "",
            int(row_count or 0),
            status,
            source,
            datetime.now(),
            remark or "",
        ],
    )


def write_financial_update_log(
    conn,
    *,
    table_name: str,
    ts_code: str,
    end_date: str,
    ann_date: str,
    disclosure_date: str,
    status: str,
    row_count: int,
    error_message: str = "",
    run_id: Optional[str] = None,
) -> str:
    ensure_metadata_tables(conn)
    run_id = run_id or str(uuid4())
    conn.execute(
        """
        INSERT INTO financial_update_log (
            run_id, table_name, ts_code, end_date, ann_date, disclosure_date,
            status, row_count, error_message, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            run_id,
            table_name,
            ts_code,
            end_date,
            ann_date,
            disclosure_date,
            status,
            int(row_count or 0),
            error_message or "",
            datetime.now(),
        ],
    )
    return run_id


def write_validation_report(
    conn,
    *,
    trade_date: str,
    status: str,
    report: dict[str, object],
    run_id: Optional[str] = None,
) -> str:
    ensure_metadata_tables(conn)
    run_id = run_id or str(uuid4())
    conn.execute(
        """
        INSERT INTO validation_report (
            run_id, trade_date, status, report_json, created_at
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            run_id,
            trade_date,
            status,
            json.dumps(report, ensure_ascii=False, default=str),
            datetime.now(),
        ],
    )
    return run_id


def _ensure_table(conn, table_name: str, columns: dict[str, str]) -> None:
    if not _table_exists(conn, table_name):
        columns_sql = ", ".join(
            f"{_quote_identifier(column)} {column_type}"
            for column, column_type in columns.items()
        )
        conn.execute(f"CREATE TABLE {_quote_identifier(table_name)} ({columns_sql})")
        return

    existing = _table_columns(conn, table_name)
    for column, column_type in columns.items():
        if column not in existing:
            conn.execute(
                f"""
                ALTER TABLE {_quote_identifier(table_name)}
                ADD COLUMN {_quote_identifier(column)} {column_type}
                """
            )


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


def _table_columns(conn, table_name: str) -> set[str]:
    rows = conn.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'main' AND table_name = ?
        """,
        [table_name],
    ).fetchall()
    return {row[0] for row in rows}


def _quote_identifier(name: str) -> str:
    return f'"{name.replace(chr(34), chr(34) * 2)}"'
