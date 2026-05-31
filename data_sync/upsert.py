from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional
from uuid import uuid4

import pandas as pd
from pandas.api.types import (
    is_bool_dtype,
    is_datetime64_any_dtype,
    is_float_dtype,
    is_integer_dtype,
)

from .sync_metadata import ensure_metadata_tables, write_update_log


def upsert_dataframe(
    conn,
    table_name: str,
    df: pd.DataFrame,
    key_cols: Iterable[str],
    *,
    module_name: str = "data_sync",
    start_date: str = "",
    end_date: str = "",
    run_id: Optional[str] = None,
    remark: str = "",
) -> dict[str, object]:
    ensure_metadata_tables(conn)
    run_id = run_id or str(uuid4())
    started_at = datetime.now()
    key_cols = list(key_cols)

    if df is None or df.empty:
        write_update_log(
            conn,
            module_name=module_name,
            table_name=table_name,
            start_date=start_date,
            end_date=end_date,
            status="skipped",
            rows_inserted=0,
            rows_updated_or_deleted=0,
            run_id=run_id,
            started_at=started_at,
            remark=remark or "empty dataframe",
        )
        return {
            "run_id": run_id,
            "rows_inserted": 0,
            "rows_updated_or_deleted": 0,
            "status": "skipped",
            "message": remark or "empty dataframe",
        }

    missing_keys = [key for key in key_cols if key not in df.columns]
    if missing_keys:
        missing = ", ".join(missing_keys)
        raise ValueError(f"{table_name} 缺少主键列：{missing}")

    staging_name = f"staging_{uuid4().hex}"
    registered_name = f"incoming_{uuid4().hex}"
    inserted = int(len(df))
    deleted = 0
    try:
        conn.register(registered_name, df)
        conn.execute(
            f"""
            CREATE TEMP TABLE {_quote_identifier(staging_name)} AS
            SELECT * FROM {_quote_identifier(registered_name)}
            """
        )
        if not _table_exists(conn, table_name):
            conn.execute(
                f"""
                CREATE TABLE {_quote_identifier(table_name)} AS
                SELECT * FROM {_quote_identifier(staging_name)}
                """
            )
        else:
            _align_target_schema(conn, table_name, staging_name, df)
            deleted = _matching_target_row_count(conn, table_name, staging_name, key_cols)
            where_sql = " AND ".join(
                [
                    f"t.{_quote_identifier(key)} = s.{_quote_identifier(key)}"
                    for key in key_cols
                ]
            )
            conn.execute(
                f"""
                DELETE FROM {_quote_identifier(table_name)} AS t
                USING {_quote_identifier(staging_name)} AS s
                WHERE {where_sql}
                """
            )
            table_columns = _table_columns(conn, table_name)
            columns_sql = ", ".join(_quote_identifier(column) for column in table_columns)
            select_sql = ", ".join(_quote_identifier(column) for column in table_columns)
            conn.execute(
                f"""
                INSERT INTO {_quote_identifier(table_name)} ({columns_sql})
                SELECT {select_sql}
                FROM {_quote_identifier(staging_name)}
                """
            )

        write_update_log(
            conn,
            module_name=module_name,
            table_name=table_name,
            start_date=start_date,
            end_date=end_date,
            status="success",
            rows_inserted=inserted,
            rows_updated_or_deleted=deleted,
            run_id=run_id,
            started_at=started_at,
            remark=remark,
        )
        return {
            "run_id": run_id,
            "rows_inserted": inserted,
            "rows_updated_or_deleted": deleted,
            "status": "success",
            "message": "",
        }
    except Exception as exc:
        write_update_log(
            conn,
            module_name=module_name,
            table_name=table_name,
            start_date=start_date,
            end_date=end_date,
            status="failed",
            rows_inserted=0,
            rows_updated_or_deleted=deleted,
            error_message=str(exc),
            run_id=run_id,
            started_at=started_at,
            remark=remark,
        )
        raise
    finally:
        try:
            conn.execute(f"DROP TABLE IF EXISTS {_quote_identifier(staging_name)}")
        finally:
            try:
                conn.unregister(registered_name)
            except Exception:
                pass


def _align_target_schema(
    conn,
    table_name: str,
    staging_name: str,
    df: pd.DataFrame,
) -> None:
    table_schema = _table_schema(conn, table_name)
    staging_columns = _table_columns(conn, staging_name)
    for column in staging_columns:
        if column not in table_schema:
            conn.execute(
                f"""
                ALTER TABLE {_quote_identifier(table_name)}
                ADD COLUMN {_quote_identifier(column)} {_duckdb_type_for_series(df[column])}
                """
            )
            table_schema[column] = _duckdb_type_for_series(df[column])
        else:
            widened_type = _widened_duckdb_type(table_schema[column], df[column])
            if widened_type:
                conn.execute(
                    f"""
                    ALTER TABLE {_quote_identifier(table_name)}
                    ALTER COLUMN {_quote_identifier(column)}
                    SET DATA TYPE {widened_type}
                    """
                )
                table_schema[column] = widened_type

    for column in table_schema:
        if column not in staging_columns:
            conn.execute(
                f"""
                ALTER TABLE {_quote_identifier(staging_name)}
                ADD COLUMN {_quote_identifier(column)} {table_schema[column]}
                """
            )


def _matching_target_row_count(
    conn,
    table_name: str,
    staging_name: str,
    key_cols: list[str],
) -> int:
    where_sql = " AND ".join(
        [f"t.{_quote_identifier(key)} = s.{_quote_identifier(key)}" for key in key_cols]
    )
    return int(
        conn.execute(
            f"""
            SELECT COUNT(*)
            FROM {_quote_identifier(table_name)} AS t
            WHERE EXISTS (
                SELECT 1
                FROM {_quote_identifier(staging_name)} AS s
                WHERE {where_sql}
            )
            """
        ).fetchone()[0]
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


def _table_columns(conn, table_name: str) -> list[str]:
    rows = conn.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'main' AND table_name = ?
        ORDER BY ordinal_position
        """,
        [table_name],
    ).fetchall()
    return [row[0] for row in rows]


def _table_schema(conn, table_name: str) -> dict[str, str]:
    rows = conn.execute(
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'main' AND table_name = ?
        ORDER BY ordinal_position
        """,
        [table_name],
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def _duckdb_type_for_series(series: pd.Series) -> str:
    if is_bool_dtype(series):
        return "BOOLEAN"
    if is_integer_dtype(series):
        return "BIGINT"
    if is_float_dtype(series):
        return "DOUBLE"
    if is_datetime64_any_dtype(series):
        return "TIMESTAMP"
    return "VARCHAR"


def _widened_duckdb_type(existing_type: str, series: pd.Series) -> Optional[str]:
    normalized = existing_type.upper()
    integer_types = {
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
    }
    if is_float_dtype(series) and normalized in integer_types:
        return "DOUBLE"
    if is_integer_dtype(series) and normalized in {
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
    }:
        return "BIGINT"
    return None


def _quote_identifier(name: str) -> str:
    return f'"{name.replace(chr(34), chr(34) * 2)}"'
