from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

import pandas as pd
from pandas.api.types import (
    is_bool_dtype,
    is_datetime64_any_dtype,
    is_float_dtype,
    is_integer_dtype,
)

from .config import DB_PATH, ensure_app_dirs
from .calculations import annualized_return
from .display import table_label
from .models import DataBundle


TABLES: Dict[str, str] = {
    "stock_basic": "stock_basic",
    "namechange": "namechange",
    "trade_cal": "trade_cal",
    "prices": "prices",
    "weekly_prices": "weekly_prices",
    "monthly_prices": "monthly_prices",
    "daily_basic": "daily_basic",
    "fina_indicator": "fina_indicator",
    "income": "income",
    "balancesheet": "balancesheet",
    "cashflow": "cashflow",
    "update_log": "update_log",
    "sync_progress": "sync_progress",
    "index_prices": "index_prices",
}


BENCHMARK_INDEXES: Dict[str, str] = {
    "000001.SH": "上证指数",
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000852.SH": "中证1000",
}

ANNUAL_STATUS_ITEMS: tuple[tuple[str, str], ...] = (
    ("trade_cal", "交易日历"),
    ("prices", "日线数据"),
    ("daily_basic", "每日指标"),
    ("fina_indicator", "财务指标"),
    ("income", "利润表"),
    ("balancesheet", "资产负债表"),
    ("cashflow", "现金流量表"),
    ("index_prices", "指数行情"),
)

FINANCIAL_SYNC_MODULES = {
    "fina_indicator",
    "income",
    "balancesheet",
    "cashflow",
}


def _duckdb(read_only: bool = False):
    import duckdb

    ensure_app_dirs()
    # Keep one consistent connection mode for this process.
    # DuckDB can reject reopening the same file with different configs
    # (e.g. first read_only=True then read_only=False).
    _ = read_only
    return duckdb.connect(str(DB_PATH))


@contextmanager
def _report_duckdb():
    ensure_app_dirs()
    if DB_PATH.exists():
        with _duckdb(read_only=False) as con:
            yield con
        return
    init_db()
    with _duckdb() as con:
        yield con


def init_db() -> None:
    with _duckdb() as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS update_log (
                module VARCHAR,
                start_date VARCHAR,
                end_date VARCHAR,
                row_count BIGINT,
                updated_at TIMESTAMP DEFAULT current_timestamp
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_progress (
                module VARCHAR,
                item_key VARCHAR,
                start_date VARCHAR,
                end_date VARCHAR,
                row_count BIGINT,
                status VARCHAR,
                error VARCHAR,
                updated_at TIMESTAMP DEFAULT current_timestamp
            )
            """
        )


def _table_exists_in_con(con, table_name: str) -> bool:
    exists = con.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?",
        [table_name],
    ).fetchone()[0]
    return bool(exists)


def table_exists(table_name: str, read_only: bool = False) -> bool:
    with _duckdb(read_only=read_only) as con:
        return _table_exists_in_con(con, table_name)


def _quote_identifier(name: str) -> str:
    return f'"{name.replace(chr(34), chr(34) * 2)}"'


def _table_columns(con, table_name: str) -> list[str]:
    return list(_table_schema(con, table_name).keys())


def _table_schema(con, table_name: str) -> dict[str, str]:
    rows = con.execute(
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


def upsert_table(
    table_name: str,
    df: pd.DataFrame,
    keys: Iterable[str],
) -> int:
    if df is None or df.empty:
        return 0
    init_db()
    keys = list(keys)
    with _duckdb() as con:
        quoted_table = _quote_identifier(table_name)
        if not _table_exists_in_con(con, table_name):
            con.register("incoming_df", df)
            con.execute(f"CREATE TABLE {quoted_table} AS SELECT * FROM incoming_df")
        else:
            table_schema = _table_schema(con, table_name)
            table_columns = list(table_schema.keys())
            incoming_columns = list(df.columns)
            missing_keys = [
                key
                for key in keys
                if key not in table_columns or key not in incoming_columns
            ]
            if missing_keys:
                missing = ", ".join(missing_keys)
                raise ValueError(f"{table_name} 缺少主键列：{missing}")

            for column in incoming_columns:
                if column not in table_columns:
                    column_type = _duckdb_type_for_series(df[column])
                    con.execute(
                        f"ALTER TABLE {quoted_table} ADD COLUMN {_quote_identifier(column)} {column_type}"
                    )
                    table_columns.append(column)
                    table_schema[column] = column_type
                else:
                    widened_type = _widened_duckdb_type(table_schema[column], df[column])
                    if widened_type:
                        con.execute(
                            f"""
                            ALTER TABLE {quoted_table}
                            ALTER COLUMN {_quote_identifier(column)}
                            SET DATA TYPE {widened_type}
                            """
                        )
                        table_schema[column] = widened_type

            aligned = df.copy()
            for column in table_columns:
                if column not in aligned.columns:
                    aligned[column] = pd.NA
            aligned = aligned[table_columns]

            con.register("incoming_df", aligned)
            where = " AND ".join(
                [
                    f"t.{_quote_identifier(key)} = i.{_quote_identifier(key)}"
                    for key in keys
                ]
            )
            columns_sql = ", ".join(_quote_identifier(column) for column in table_columns)
            con.execute(
                f"DELETE FROM {quoted_table} t USING incoming_df i WHERE {where}"
            )
            con.execute(
                f"INSERT INTO {quoted_table} ({columns_sql}) SELECT {columns_sql} FROM incoming_df"
            )
        con.unregister("incoming_df")
    return len(df)


def append_update_log(module: str, start_date: str, end_date: str, row_count: int) -> None:
    init_db()
    df = pd.DataFrame(
        [
            {
                "module": module,
                "start_date": start_date,
                "end_date": end_date,
                "row_count": row_count,
            }
        ]
    )
    with _duckdb() as con:
        con.register("log_df", df)
        con.execute(
            """
            INSERT INTO update_log (module, start_date, end_date, row_count)
            SELECT module, start_date, end_date, row_count FROM log_df
            """
        )
        con.unregister("log_df")


def record_sync_progress(
    module: str,
    item_key: str,
    start_date: str,
    end_date: str,
    row_count: int,
    status: str = "success",
    error: Optional[str] = None,
) -> None:
    init_db()
    df = pd.DataFrame(
        [
            {
                "module": module,
                "item_key": item_key,
                "start_date": start_date,
                "end_date": end_date,
                "row_count": row_count,
                "status": status,
                "error": error or "",
            }
        ]
    )
    with _duckdb() as con:
        con.execute(
            """
            DELETE FROM sync_progress
            WHERE module = ? AND item_key = ? AND start_date = ? AND end_date = ?
            """,
            [module, item_key, start_date, end_date],
        )
        con.register("progress_df", df)
        con.execute(
            """
            INSERT INTO sync_progress (
                module, item_key, start_date, end_date, row_count, status, error
            )
            SELECT module, item_key, start_date, end_date, row_count, status, error
            FROM progress_df
            """
        )
        con.unregister("progress_df")


def completed_sync_items(module: str, start_date: str, end_date: str) -> set[str]:
    return _sync_items_by_status(module, start_date, end_date, "success")


def completed_sync_items_with_rows(
    module: str,
    start_date: str,
    end_date: str,
    min_row_count: int = 1,
) -> set[str]:
    init_db()
    if not table_exists("sync_progress"):
        return set()
    with _duckdb() as con:
        rows = con.execute(
            """
            SELECT item_key
            FROM sync_progress
            WHERE module = ?
              AND start_date <= ?
              AND end_date >= ?
              AND status = 'success'
              AND row_count >= ?
            """,
            [module, start_date, end_date, int(min_row_count)],
        ).fetchall()
    return {row[0] for row in rows}


def failed_sync_items(module: str, start_date: str, end_date: str) -> set[str]:
    return _sync_items_by_status(module, start_date, end_date, "failed")


def incomplete_sync_items(module: str, start_date: str, end_date: str) -> set[str]:
    return _sync_items_by_status(module, start_date, end_date, "incomplete")


def _sync_items_by_status(
    module: str, start_date: str, end_date: str, status: str
) -> set[str]:
    init_db()
    if not table_exists("sync_progress"):
        return set()
    with _duckdb() as con:
        rows = con.execute(
            """
            SELECT item_key
            FROM sync_progress
            WHERE module = ?
              AND start_date <= ?
              AND end_date >= ?
              AND status = ?
            """,
            [module, start_date, end_date, status],
        ).fetchall()
    return {row[0] for row in rows}


def completed_price_codes_from_existing_data(
    start_date: str,
    end_date: str,
    trailing_open_date_tolerance: int = 1,
    open_dates: Optional[list[str]] = None,
) -> set[str]:
    init_db()
    if not table_exists("prices") or not table_exists("stock_basic"):
        return set()
    if open_dates is None:
        open_dates_df = _open_dates_for_report(None, set(), start_date, end_date)
        open_date_values = open_dates_df["trade_date"].astype(str).tolist()
    else:
        open_date_values = sorted(str(date) for date in open_dates)
    if not open_date_values:
        return set()

    stock_basic = read_table("stock_basic", columns=("ts_code", "list_date", "delist_date"))
    if stock_basic.empty:
        return set()

    stock_scope = stock_basic.copy()
    stock_scope["list_date"] = stock_scope["list_date"].fillna("").astype(str)
    stock_scope["first_needed"] = stock_scope["list_date"].map(
        lambda value: max(start_date, value) if len(value) == 8 and value.isdigit() else start_date
    )
    if "delist_date" not in stock_scope.columns:
        stock_scope["delist_date"] = pd.NA
    stock_scope["last_needed"] = stock_scope["delist_date"].fillna(end_date).astype(str).map(
        lambda value: min(end_date, value) if len(value) == 8 and value.isdigit() else end_date
    )
    open_dates_df = pd.DataFrame({"trade_date": open_date_values})
    tolerance = max(0, int(trailing_open_date_tolerance))

    with _duckdb() as con:
        con.register("stock_scope_df", stock_scope[["ts_code", "first_needed", "last_needed"]])
        con.register("open_dates_df", open_dates_df)
        rows = con.execute(
            """
            WITH expected AS (
                SELECT
                    s.ts_code,
                    o.trade_date,
                    row_number() OVER (
                        PARTITION BY s.ts_code
                        ORDER BY o.trade_date DESC
                    ) AS trailing_rank
                FROM stock_scope_df s
                LEFT JOIN open_dates_df o
                  ON o.trade_date >= s.first_needed
                 AND o.trade_date <= s.last_needed
            ),
            actual AS (
                SELECT DISTINCT
                    CAST(ts_code AS VARCHAR) AS ts_code,
                    CAST(trade_date AS VARCHAR) AS trade_date
                FROM prices
                WHERE trade_date >= ? AND trade_date <= ?
            ),
            completion AS (
                SELECT
                    s.ts_code,
                    count(e.trade_date) AS expected_count,
                    count(*) FILTER (
                        WHERE e.trade_date IS NOT NULL
                          AND a.trade_date IS NULL
                          AND e.trailing_rank > ?
                    ) AS blocking_missing
                FROM stock_scope_df s
                LEFT JOIN expected e ON e.ts_code = s.ts_code
                LEFT JOIN actual a
                  ON a.ts_code = e.ts_code
                 AND a.trade_date = e.trade_date
                GROUP BY s.ts_code
            )
            SELECT ts_code
            FROM completion
            WHERE blocking_missing = 0
            """,
            [start_date, end_date, tolerance],
        ).fetchall()
        con.unregister("stock_scope_df")
        con.unregister("open_dates_df")
    return {row[0] for row in rows}


def completed_daily_basic_dates_from_existing_data(
    start_date: str,
    end_date: str,
    open_dates: Optional[list[str]] = None,
) -> set[str]:
    init_db()
    if not table_exists("daily_basic") or not table_exists("trade_cal"):
        return set()
    if open_dates is None:
        open_dates_df = _open_dates_for_report(None, set(), start_date, end_date)
        open_date_values = open_dates_df["trade_date"].astype(str).tolist()
    else:
        open_date_values = sorted(str(date) for date in open_dates)
        open_dates_df = pd.DataFrame({"trade_date": open_date_values})
    if not open_date_values:
        return set()

    with _duckdb() as con:
        tables = {
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        expected_counts = _expected_stock_counts(con, tables, open_dates_df)
        counts = con.execute(
            """
            SELECT
                CAST(trade_date AS VARCHAR) AS trade_date,
                COUNT(*) AS row_count,
                COUNT(DISTINCT ts_code) AS stock_count
            FROM daily_basic
            WHERE trade_date >= ? AND trade_date <= ?
            GROUP BY trade_date
            """,
            [start_date, end_date],
        ).fetchdf()

    merged = _merge_counts_with_expected(counts, expected_counts)
    if merged.empty or "expected_stock_count" not in merged.columns:
        return set()
    valid = merged[
        (merged["expected_stock_count"].fillna(0) > 0)
        & (merged["stock_count"].fillna(0) >= merged["expected_stock_count"].fillna(0))
    ].copy()
    return set(valid["trade_date"].astype(str).tolist())


def completed_price_dates_from_existing_data(
    start_date: str,
    end_date: str,
    open_dates: Optional[list[str]] = None,
) -> set[str]:
    init_db()
    if not table_exists("prices") or not table_exists("trade_cal"):
        return set()
    if open_dates is None:
        open_dates_df = _open_dates_for_report(None, set(), start_date, end_date)
        open_date_values = open_dates_df["trade_date"].astype(str).tolist()
    else:
        open_date_values = sorted(str(date) for date in open_dates)
        open_dates_df = pd.DataFrame({"trade_date": open_date_values})
    if not open_date_values:
        return set()

    with _duckdb() as con:
        tables = {
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        expected_counts = _expected_stock_counts(con, tables, open_dates_df)
        counts = con.execute(
            """
            SELECT
                CAST(trade_date AS VARCHAR) AS trade_date,
                COUNT(*) AS row_count,
                COUNT(DISTINCT ts_code) AS stock_count
            FROM prices
            WHERE trade_date >= ? AND trade_date <= ?
            GROUP BY trade_date
            """,
            [start_date, end_date],
        ).fetchdf()

    merged = _merge_counts_with_expected(counts, expected_counts)
    if merged.empty or "expected_stock_count" not in merged.columns:
        return set()
    valid = merged[
        (merged["expected_stock_count"].fillna(0) > 0)
        & (merged["stock_count"].fillna(0) >= merged["expected_stock_count"].fillna(0))
    ].copy()
    return set(valid["trade_date"].astype(str).tolist())


def completed_index_codes_from_existing_data(
    start_date: str,
    end_date: str,
    codes: Optional[Iterable[str]] = None,
    open_dates: Optional[list[str]] = None,
) -> set[str]:
    init_db()
    if not table_exists("index_prices"):
        return set()
    index_codes = [str(code) for code in (codes or BENCHMARK_INDEXES.keys())]
    if not index_codes:
        return set()
    if open_dates is None:
        open_dates_df = _open_dates_for_report(None, set(), start_date, end_date)
        open_date_values = open_dates_df["trade_date"].astype(str).tolist()
    else:
        open_date_values = sorted(str(date) for date in open_dates)
    if not open_date_values:
        return set(index_codes)

    code_df = pd.DataFrame({"ts_code": index_codes})
    open_dates_df = pd.DataFrame({"trade_date": open_date_values})
    with _duckdb() as con:
        con.register("index_code_df", code_df)
        con.register("open_dates_df", open_dates_df)
        rows = con.execute(
            """
            WITH expected AS (
                SELECT c.ts_code, o.trade_date
                FROM index_code_df c
                CROSS JOIN open_dates_df o
            ),
            actual AS (
                SELECT DISTINCT
                    CAST(ts_code AS VARCHAR) AS ts_code,
                    CAST(trade_date AS VARCHAR) AS trade_date
                FROM index_prices
                WHERE trade_date >= ? AND trade_date <= ?
            ),
            completion AS (
                SELECT
                    c.ts_code,
                    count(*) FILTER (
                        WHERE e.trade_date IS NOT NULL
                          AND a.trade_date IS NULL
                    ) AS missing_count
                FROM index_code_df c
                LEFT JOIN expected e ON e.ts_code = c.ts_code
                LEFT JOIN actual a
                  ON a.ts_code = e.ts_code
                 AND a.trade_date = e.trade_date
                GROUP BY c.ts_code
            )
            SELECT ts_code
            FROM completion
            WHERE missing_count = 0
            """,
            [start_date, end_date],
        ).fetchall()
        con.unregister("index_code_df")
        con.unregister("open_dates_df")
    return {row[0] for row in rows}


def read_table(
    table_name: str,
    where: Optional[str] = None,
    read_only: bool = False,
    columns: Optional[Iterable[str]] = None,
) -> pd.DataFrame:
    if read_only:
        if not DB_PATH.exists():
            return pd.DataFrame()
    else:
        init_db()
    if not table_exists(table_name, read_only=read_only):
        return pd.DataFrame()
    with _duckdb(read_only=read_only) as con:
        if columns is None:
            select_clause = "*"
        else:
            available = set(_table_columns(con, table_name))
            selected = [col for col in columns if col in available]
            if not selected:
                return pd.DataFrame()
            select_clause = ", ".join(_quote_identifier(col) for col in selected)
        sql = f"SELECT {select_clause} FROM {_quote_identifier(table_name)}"
        if where:
            sql += f" WHERE {where}"
        return con.execute(sql).fetchdf()


def data_coverage_report(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    incomplete_ratio_threshold: float = 0.75,
) -> Dict[str, pd.DataFrame]:
    with _report_duckdb() as con:
        tables = {
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        open_dates = _open_dates_for_report(con, tables, start_date, end_date)
        expected_counts = _expected_stock_counts(con, tables, open_dates)
        latest_updates = _latest_updates_for_report(con, tables)

        summary_rows = []
        missing_frames = []
        incomplete_frames = []
        for table_name, label in [
            ("prices", table_label("prices")),
            ("daily_basic", table_label("daily_basic")),
        ]:
            counts = _daily_row_counts(con, tables, table_name, start_date, end_date)
            summary_rows.append(
                _coverage_summary_row(
                    label,
                    table_name,
                    counts,
                    open_dates,
                    expected_counts,
                    latest_updates,
                )
            )
            missing = _missing_dates(label, counts, open_dates)
            if not missing.empty:
                missing_frames.append(missing)
            incomplete = _incomplete_dates(
                label,
                counts,
                expected_counts,
                incomplete_ratio_threshold,
            )
            if not incomplete.empty:
                incomplete_frames.append(incomplete)

        latest_logs = pd.DataFrame()
        if "update_log" in tables:
            latest_logs = con.execute(
                """
                SELECT module, start_date, end_date, row_count, updated_at
                FROM update_log
                ORDER BY updated_at DESC
                LIMIT 20
                """
            ).fetchdf()

    return {
        "summary": pd.DataFrame(summary_rows),
        "missing_dates": (
            pd.concat(missing_frames, ignore_index=True)
            if missing_frames
            else pd.DataFrame(columns=["数据表", "缺失日期"])
        ),
        "incomplete_dates": (
            pd.concat(incomplete_frames, ignore_index=True)
            if incomplete_frames
            else pd.DataFrame(
                columns=["数据表", "日期", "已有行数", "预计股票数", "完整度"]
            )
        ),
        "latest_logs": latest_logs,
    }


def backtest_readiness_report(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    incomplete_ratio_threshold: float = 0.75,
) -> Dict[str, Any]:
    with _report_duckdb() as con:
        tables = {
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        open_dates = _open_dates_for_report(con, tables, start_date, end_date)
        open_date_values = open_dates["trade_date"].astype(str).tolist()
        expected_counts = _expected_stock_counts(con, tables, open_dates)
        expected_price_codes = _expected_price_codes_for_readiness(con, tables, open_dates)
        latest_updates = _latest_updates_for_report(con, tables)
        stock_codes = _stock_codes_for_readiness(con, tables, start_date, end_date)

        required_rows = [
            _stock_basic_readiness(con, tables, latest_updates),
            _trade_cal_readiness(open_date_values, latest_updates),
        ]
        for table_name, label, expected_items in [
            ("prices", table_label("prices"), expected_price_codes),
            ("daily_basic", table_label("daily_basic"), open_date_values),
        ]:
            counts = _daily_row_counts(con, tables, table_name, start_date, end_date)
            missing = _missing_dates(label, counts, open_dates)
            incomplete = _incomplete_dates(
                label,
                counts,
                expected_counts,
                incomplete_ratio_threshold,
            )
            summary = _coverage_summary_row(
                label,
                table_name,
                counts,
                open_dates,
                expected_counts,
                latest_updates,
            )
            required_rows.append(
                _daily_readiness_row(
                    con,
                    tables,
                    table_name,
                    label,
                    expected_items,
                    counts,
                    missing,
                    incomplete,
                    summary,
                    latest_updates,
                    start_date,
                    end_date,
                )
            )
        required_rows.append(
            _financial_readiness_row(
                con,
                tables,
                "fina_indicator",
                table_label("fina_indicator"),
                stock_codes,
                latest_updates,
                start_date,
                end_date,
                required=True,
            )
        )

        optional_rows = [
            _financial_readiness_row(
                con,
                tables,
                table_name,
                label,
                stock_codes,
                latest_updates,
                start_date,
                end_date,
                required=False,
            )
            for table_name, label in [
                ("income", table_label("income")),
                ("balancesheet", table_label("balancesheet")),
                ("cashflow", table_label("cashflow")),
            ]
        ]

    required = pd.DataFrame(required_rows)
    optional = pd.DataFrame(optional_rows)
    statuses = required["状态"].tolist() if not required.empty else []
    if "需补齐" in statuses:
        overall_status = "需补齐"
        overall_message = "当前范围还有回测必需数据缺口，建议再次同步同一日期范围补齐。"
    elif "无法确认" in statuses:
        overall_status = "无法确认"
        overall_message = "当前范围有历史数据或缺少同步记录，覆盖率可参考，但无法确认全部下载完成。"
    else:
        overall_status = "可回测"
        overall_message = "当前范围的回测必需数据已就绪。"

    return {
        "overall_status": overall_status,
        "overall_message": overall_message,
        "required": required,
        "optional": optional,
    }


def _stock_codes_for_readiness(
    con,
    tables: set[str],
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> list[str]:
    if "stock_basic" not in tables:
        return []
    stock_basic = con.execute("SELECT * FROM stock_basic").fetchdf()
    if stock_basic.empty:
        return []
    if "delist_date" not in stock_basic.columns:
        stock_basic["delist_date"] = pd.NA
    active = stock_basic[stock_basic["ts_code"].notna()].copy()
    if end_date:
        active = active[
            active["list_date"].isna() | (active["list_date"].astype(str) <= str(end_date))
        ]
    if start_date:
        active = active[
            active["delist_date"].isna()
            | (active["delist_date"].astype(str) >= str(start_date))
        ]
    return sorted(active["ts_code"].astype(str).unique().tolist())


def _expected_price_codes_for_readiness(
    con,
    tables: set[str],
    open_dates: pd.DataFrame,
) -> list[str]:
    if "stock_basic" not in tables or open_dates.empty:
        return []

    first_trade_date = str(open_dates["trade_date"].astype(str).min())
    last_trade_date = str(open_dates["trade_date"].astype(str).max())
    stock_basic = con.execute("SELECT * FROM stock_basic").fetchdf()
    if stock_basic.empty:
        return []
    if "delist_date" not in stock_basic.columns:
        stock_basic["delist_date"] = pd.NA
    active = stock_basic[
        stock_basic["ts_code"].notna()
        & stock_basic["list_date"].notna()
        & (stock_basic["list_date"].astype(str) <= last_trade_date)
        & (
            stock_basic["delist_date"].isna()
            | (stock_basic["delist_date"].astype(str) >= first_trade_date)
        )
    ]
    return sorted(active["ts_code"].astype(str).unique().tolist())


def _stock_basic_readiness(
    con,
    tables: set[str],
    latest_updates: dict[str, object],
) -> dict[str, object]:
    row_count = _table_row_count(con, tables, "stock_basic")
    if row_count > 0:
        return _readiness_row(
            table_label("stock_basic"),
            "完成",
            f"{row_count} 只股票",
            "无",
            _latest_update_text(latest_updates.get("stock_basic")),
            "无需处理",
        )
    return _readiness_row(
        table_label("stock_basic"),
        "需补齐",
        "0 只股票",
        "缺少股票基础信息",
        _latest_update_text(latest_updates.get("stock_basic")),
        "先点击“同步基础信息”",
    )


def _trade_cal_readiness(
    open_date_values: list[str],
    latest_updates: dict[str, object],
) -> dict[str, object]:
    if open_date_values:
        return _readiness_row(
            table_label("trade_cal"),
            "完成",
            f"{len(open_date_values)} 个开市日",
            "无",
            _latest_update_text(latest_updates.get("trade_cal")),
            "无需处理",
        )
    return _readiness_row(
        table_label("trade_cal"),
        "需补齐",
        "0 个开市日",
        "当前范围没有可用开市日",
        _latest_update_text(latest_updates.get("trade_cal")),
        "先点击“同步交易日历”",
    )


def _daily_readiness_row(
    con,
    tables: set[str],
    table_name: str,
    label: str,
    expected_items: list[str],
    counts: pd.DataFrame,
    missing: pd.DataFrame,
    incomplete: pd.DataFrame,
    summary: dict[str, object],
    latest_updates: dict[str, object],
    start_date: Optional[str],
    end_date: Optional[str],
) -> dict[str, object]:
    row_count = int(counts["row_count"].sum()) if not counts.empty else 0
    expected_total = len(expected_items)
    sync_counts = _sync_progress_counts(
        con, tables, table_name, expected_items, start_date, end_date
    )
    missing_count = len(missing)
    incomplete_count = len(incomplete)
    problems = []
    if missing_count:
        problems.append(f"缺失开市日 {missing_count}")
    if incomplete_count:
        problems.append(f"疑似不完整 {incomplete_count}")
    if sync_counts["failed"]:
        problems.append(f"失败任务 {sync_counts['failed']}")

    if table_name not in tables or row_count == 0:
        status = "需补齐"
        suggestion = f"点击同步日线数据补齐 {label}"
        if not problems:
            problems.append("表内没有当前范围数据")
    elif expected_total == 0:
        status = "无法确认"
        suggestion = "先同步基础信息和交易日历"
        problems.append("缺少判断基准")
    elif missing_count or incomplete_count or sync_counts["failed"]:
        status = "需补齐"
        suggestion = "再次同步同一日期范围，自动补齐缺口"
    elif sync_counts["unknown"] == 0:
        status = "完成"
        suggestion = "无需处理"
    else:
        status = "无法确认"
        suggestion = "如需严格确认，请再次同步同一日期范围"
        problems.append(f"未确认任务 {sync_counts['unknown']}")

    completion = (
        f"同步记录 {sync_counts['success']}/{expected_total}；"
        f"覆盖 {summary['已覆盖开市日']}/{summary['开市日应覆盖']}；"
        f"完整度 {summary['完整度估算']}"
    )
    return _readiness_row(
        label,
        status,
        completion,
        "；".join(problems) if problems else "无",
        _latest_update_text(latest_updates.get(table_name)),
        suggestion,
    )


def _financial_readiness_row(
    con,
    tables: set[str],
    table_name: str,
    label: str,
    stock_codes: list[str],
    latest_updates: dict[str, object],
    start_date: Optional[str],
    end_date: Optional[str],
    required: bool,
) -> dict[str, object]:
    row_count = _table_row_count(con, tables, table_name)
    expected_total = len(stock_codes)
    sync_counts = _sync_progress_counts(
        con, tables, table_name, stock_codes, start_date, end_date
    )
    problems = []
    if sync_counts["failed"]:
        problems.append(f"失败股票 {sync_counts['failed']}")

    if expected_total == 0:
        status = "无法确认" if required else "未同步"
        suggestion = "先同步基础信息"
        problems.append("缺少股票列表")
    elif sync_counts["failed"]:
        status = "需补齐"
        suggestion = "再次同步财务数据补齐失败项"
    elif sync_counts["success"] == expected_total:
        status = "完成"
        suggestion = "无需处理"
    elif row_count > 0:
        status = "无法确认"
        suggestion = "如需严格确认，请再次同步同一日期范围"
        problems.append(f"未确认股票 {sync_counts['unknown']}")
    else:
        status = "需补齐" if required else "未同步"
        suggestion = "点击同步财务数据"
        problems.append("没有同步记录")

    completion = f"同步记录 {sync_counts['success']}/{expected_total}；表内行数 {row_count}"
    return _readiness_row(
        label,
        status,
        completion,
        "；".join(problems) if problems else "无",
        _latest_update_text(latest_updates.get(table_name)),
        suggestion,
    )


def _sync_progress_counts(
    con,
    tables: set[str],
    module: str,
    expected_items: list[str],
    start_date: Optional[str],
    end_date: Optional[str],
) -> dict[str, int]:
    expected = set(expected_items)
    if not expected:
        return {"success": 0, "failed": 0, "unknown": 0}
    if "sync_progress" not in tables or start_date is None or end_date is None:
        return {"success": 0, "failed": 0, "unknown": len(expected)}

    rows = con.execute(
        """
        SELECT CAST(item_key AS VARCHAR) AS item_key, status
        FROM sync_progress
        WHERE module = ?
          AND start_date <= ?
          AND end_date >= ?
        """,
        [module, start_date, end_date],
    ).fetchall()
    success_items = {item for item, status in rows if status == "success"} & expected
    failed_items = {item for item, status in rows if status == "failed"} & expected
    success_items -= failed_items
    unknown_items = expected - success_items - failed_items
    return {
        "success": len(success_items),
        "failed": len(failed_items),
        "unknown": len(unknown_items),
    }


def missing_sync_intervals(
    module: str,
    item_keys: Iterable[str],
    start_date: str,
    end_date: str,
) -> dict[str, list[tuple[str, str]]]:
    expected_items = [str(item) for item in item_keys]
    if not expected_items:
        return {}

    requested_start = _parse_sync_date(start_date)
    requested_end = _parse_sync_date(end_date)
    full_gap = {item: [(start_date, end_date)] for item in expected_items}
    if requested_start is None or requested_end is None or requested_start > requested_end:
        return full_gap

    init_db()
    if not table_exists("sync_progress"):
        return full_gap

    expected = set(expected_items)
    intervals_by_item: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]] = {
        item: [] for item in expected_items
    }
    with _duckdb() as con:
        rows = con.execute(
            """
            SELECT
                CAST(item_key AS VARCHAR) AS item_key,
                CAST(start_date AS VARCHAR) AS start_date,
                CAST(end_date AS VARCHAR) AS end_date,
                CAST(status AS VARCHAR) AS status,
                row_count,
                CAST(error AS VARCHAR) AS error
            FROM sync_progress
            WHERE module = ?
              AND status IN ('success', 'incomplete')
              AND start_date IS NOT NULL
              AND end_date IS NOT NULL
              AND start_date <= ?
              AND end_date >= ?
            """,
            [module, end_date, start_date],
        ).fetchall()

    for item_key, interval_start, interval_end, status, row_count, error in rows:
        if not _sync_progress_row_covers_interval(module, status, row_count, error):
            continue
        if item_key not in expected:
            continue
        parsed_start = _parse_sync_date(interval_start)
        parsed_end = _parse_sync_date(interval_end)
        if parsed_start is None or parsed_end is None:
            continue
        clipped_start = max(parsed_start, requested_start)
        clipped_end = min(parsed_end, requested_end)
        if clipped_start <= clipped_end:
            intervals_by_item[item_key].append((clipped_start, clipped_end))

    missing: dict[str, list[tuple[str, str]]] = {}
    for item_key in expected_items:
        gaps = _missing_date_gaps(
            intervals_by_item[item_key],
            requested_start,
            requested_end,
        )
        if gaps:
            missing[item_key] = gaps
    return missing


def _sync_progress_row_covers_interval(
    module: str,
    status: object,
    row_count: object,
    error: object,
) -> bool:
    if status == "success":
        return True
    if module not in FINANCIAL_SYNC_MODULES:
        return False
    try:
        rows = int(row_count or 0)
    except (TypeError, ValueError):
        rows = 0
    return rows == 0 and str(error or "") in {"", "接口返回 0 行，未视为完成"}


def _missing_date_gaps(
    intervals: list[tuple[pd.Timestamp, pd.Timestamp]],
    requested_start: pd.Timestamp,
    requested_end: pd.Timestamp,
) -> list[tuple[str, str]]:
    if not intervals:
        return [(_format_sync_date(requested_start), _format_sync_date(requested_end))]

    one_day = pd.Timedelta(days=1)
    merged: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    for start, end in sorted(intervals, key=lambda interval: interval[0]):
        if not merged or start > merged[-1][1] + one_day:
            merged.append((start, end))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))

    gaps: list[tuple[str, str]] = []
    cursor = requested_start
    for start, end in merged:
        if cursor < start:
            gap_end = start - one_day
            gaps.append((_format_sync_date(cursor), _format_sync_date(gap_end)))
        cursor = max(cursor, end + one_day)
        if cursor > requested_end:
            break
    if cursor <= requested_end:
        gaps.append((_format_sync_date(cursor), _format_sync_date(requested_end)))
    return gaps


def _parse_sync_date(value: object) -> Optional[pd.Timestamp]:
    parsed = pd.to_datetime(str(value or ""), format="%Y%m%d", errors="coerce")
    if pd.isna(parsed):
        return None
    return pd.Timestamp(parsed)


def _format_sync_date(value: pd.Timestamp) -> str:
    return value.strftime("%Y%m%d")


def _table_row_count(con, tables: set[str], table_name: str) -> int:
    if table_name not in tables:
        return 0
    return int(con.execute(f"SELECT COUNT(*) FROM {_quote_identifier(table_name)}").fetchone()[0])


def _readiness_row(
    label: str,
    status: str,
    completion: str,
    issue: str,
    latest_update: str,
    suggestion: str,
) -> dict[str, object]:
    return {
        "数据": label,
        "状态": status,
        "完成度": completion,
        "缺口/风险": issue,
        "最近同步": latest_update,
        "建议": suggestion,
    }


def _latest_update_text(value: object) -> str:
    if value is None or pd.isna(value):
        return ""
    return pd.to_datetime(value).strftime("%Y-%m-%d %H:%M:%S")


def _date_where(date_field: str, start_date: Optional[str], end_date: Optional[str]) -> tuple[str, list[str]]:
    clauses = []
    params = []
    if start_date:
        clauses.append(f"{_quote_identifier(date_field)} >= ?")
        params.append(start_date)
    if end_date:
        clauses.append(f"{_quote_identifier(date_field)} <= ?")
        params.append(end_date)
    if not clauses:
        return "", params
    return " WHERE " + " AND ".join(clauses), params


def _open_dates_for_report(
    con,
    tables: set[str],
    start_date: Optional[str],
    end_date: Optional[str],
) -> pd.DataFrame:
    if con is not None:
        if "trade_cal" not in tables:
            return pd.DataFrame(columns=["trade_date"])
        return _query_open_dates(con, start_date, end_date)
    if not DB_PATH.exists() or not table_exists("trade_cal", read_only=True):
        return pd.DataFrame(columns=["trade_date"])
    with _report_duckdb() as report_con:
        return _query_open_dates(report_con, start_date, end_date)


def _query_open_dates(
    con,
    start_date: Optional[str],
    end_date: Optional[str],
) -> pd.DataFrame:
    where_sql, params = _date_where("cal_date", start_date, end_date)
    if where_sql:
        where_sql += " AND CAST(is_open AS VARCHAR) = '1'"
    else:
        where_sql = " WHERE CAST(is_open AS VARCHAR) = '1'"
    return con.execute(
        f"""
        SELECT CAST(cal_date AS VARCHAR) AS trade_date
        FROM trade_cal
        {where_sql}
        ORDER BY cal_date
        """,
        params,
    ).fetchdf()


def _expected_stock_counts(
    con,
    tables: set[str],
    open_dates: pd.DataFrame,
) -> pd.DataFrame:
    result = open_dates.copy()
    if result.empty:
        result["expected_stock_count"] = pd.Series(dtype="float64")
        return result
    if "stock_basic" not in tables:
        result["expected_stock_count"] = pd.NA
        return result

    stock_basic = con.execute("SELECT * FROM stock_basic").fetchdf()
    if "delist_date" not in stock_basic.columns:
        stock_basic["delist_date"] = pd.NA
    list_dates = pd.to_datetime(stock_basic["list_date"], format="%Y%m%d", errors="coerce")
    delist_dates = pd.to_datetime(stock_basic["delist_date"], format="%Y%m%d", errors="coerce")
    if list_dates.dropna().empty:
        result["expected_stock_count"] = pd.NA
        return result

    trade_dates = pd.to_datetime(result["trade_date"], format="%Y%m%d", errors="coerce")
    result["expected_stock_count"] = [
        int(((list_dates <= date) & (delist_dates.isna() | (delist_dates >= date))).sum())
        for date in trade_dates
    ]
    return result


def _latest_updates_for_report(con, tables: set[str]) -> dict[str, object]:
    if "update_log" not in tables:
        return {}
    rows = con.execute(
        """
        SELECT module, max(updated_at) AS latest_update
        FROM update_log
        GROUP BY module
        """
    ).fetchall()
    return {module: latest_update for module, latest_update in rows}


def _daily_row_counts(
    con,
    tables: set[str],
    table_name: str,
    start_date: Optional[str],
    end_date: Optional[str],
) -> pd.DataFrame:
    if table_name not in tables:
        return pd.DataFrame(columns=["trade_date", "row_count", "stock_count"])
    where_sql, params = _date_where("trade_date", start_date, end_date)
    return con.execute(
        f"""
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            COUNT(*) AS row_count,
            COUNT(DISTINCT ts_code) AS stock_count
        FROM {_quote_identifier(table_name)}
        {where_sql}
        GROUP BY trade_date
        ORDER BY trade_date
        """,
        params,
    ).fetchdf()


def _coverage_summary_row(
    label: str,
    table_name: str,
    counts: pd.DataFrame,
    open_dates: pd.DataFrame,
    expected_counts: pd.DataFrame,
    latest_updates: dict[str, object],
) -> dict[str, object]:
    covered_dates = set(counts["trade_date"].astype(str).tolist()) if not counts.empty else set()
    expected_dates = (
        set(open_dates["trade_date"].astype(str).tolist()) if not open_dates.empty else set()
    )
    merged = _merge_counts_with_expected(counts, expected_counts)
    completeness = "待同步交易日历"
    if not merged.empty and "expected_stock_count" in merged.columns:
        valid = merged[merged["expected_stock_count"].fillna(0) > 0].copy()
        if not valid.empty:
            ratio = (valid["row_count"] / valid["expected_stock_count"]).clip(upper=1)
            completeness = f"{ratio.mean() * 100:.1f}%"
    latest_update = latest_updates.get(table_name)
    latest_update_text = (
        pd.to_datetime(latest_update).strftime("%Y-%m-%d %H:%M:%S")
        if latest_update is not None and not pd.isna(latest_update)
        else ""
    )

    return {
        "数据表": label,
        "范围内最早日期": counts["trade_date"].min() if not counts.empty else "",
        "范围内最新日期": counts["trade_date"].max() if not counts.empty else "",
        "开市日应覆盖": len(expected_dates) if expected_dates else "待同步交易日历",
        "已覆盖开市日": len(covered_dates & expected_dates) if expected_dates else len(covered_dates),
        "缺失开市日": len(expected_dates - covered_dates) if expected_dates else "待同步交易日历",
        "数据行数": int(counts["row_count"].sum()) if not counts.empty else 0,
        "股票数": int(counts["stock_count"].max()) if not counts.empty else 0,
        "完整度估算": completeness,
        "最近同步": latest_update_text,
    }


def _missing_dates(
    label: str,
    counts: pd.DataFrame,
    open_dates: pd.DataFrame,
) -> pd.DataFrame:
    if open_dates.empty:
        return pd.DataFrame(columns=["数据表", "缺失日期"])
    covered_dates = set(counts["trade_date"].astype(str).tolist()) if not counts.empty else set()
    missing = open_dates[~open_dates["trade_date"].astype(str).isin(covered_dates)].copy()
    if missing.empty:
        return pd.DataFrame(columns=["数据表", "缺失日期"])
    return pd.DataFrame({"数据表": label, "缺失日期": missing["trade_date"]})


def _incomplete_dates(
    label: str,
    counts: pd.DataFrame,
    expected_counts: pd.DataFrame,
    threshold: float,
) -> pd.DataFrame:
    merged = _merge_counts_with_expected(counts, expected_counts)
    if merged.empty or "expected_stock_count" not in merged.columns:
        return pd.DataFrame(columns=["数据表", "日期", "已有行数", "预计股票数", "完整度"])

    valid = merged[
        (merged["expected_stock_count"].fillna(0) > 0) & (merged["row_count"].fillna(0) > 0)
    ].copy()
    if valid.empty:
        return pd.DataFrame(columns=["数据表", "日期", "已有行数", "预计股票数", "完整度"])
    valid["完整度"] = valid["row_count"] / valid["expected_stock_count"]
    incomplete = valid[valid["完整度"] < threshold].copy()
    if incomplete.empty:
        return pd.DataFrame(columns=["数据表", "日期", "已有行数", "预计股票数", "完整度"])

    incomplete["数据表"] = label
    incomplete["日期"] = incomplete["trade_date"]
    incomplete["已有行数"] = incomplete["row_count"].astype(int)
    incomplete["预计股票数"] = incomplete["expected_stock_count"].astype(int)
    incomplete["完整度"] = incomplete["完整度"].map(lambda value: f"{value * 100:.1f}%")
    return incomplete[["数据表", "日期", "已有行数", "预计股票数", "完整度"]]


def _merge_counts_with_expected(
    counts: pd.DataFrame,
    expected_counts: pd.DataFrame,
) -> pd.DataFrame:
    if expected_counts.empty:
        return pd.DataFrame()
    merged = expected_counts.merge(counts, on="trade_date", how="left")
    merged["row_count"] = pd.to_numeric(merged["row_count"], errors="coerce").fillna(0)
    merged["stock_count"] = pd.to_numeric(
        merged["stock_count"], errors="coerce"
    ).fillna(0)
    return merged


def annual_data_status_report() -> Dict[str, Any]:
    detail_columns = ["item", "year", "ratio", "display_text", "latest_update", "status"]
    with _report_duckdb() as con:
        tables = {
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        latest_updates = _latest_updates_for_report(con, tables)
        stock_basic = _stock_basic_status_summary(con, tables, latest_updates)
        namechange = _namechange_status_summary(con, tables, latest_updates)
        years = sorted(_annual_status_years(con, tables))
        if not years:
            return {
                "stock_basic": stock_basic,
                "namechange": namechange,
                "details": pd.DataFrame(columns=detail_columns),
            }

        open_dates = _open_dates_for_report(con, tables, None, None)
        expected_counts = _expected_stock_counts(con, tables, open_dates)
        stock_counts_by_year = _stock_counts_by_year(con, tables, years)

        rows: list[dict[str, object]] = []
        rows.extend(_annual_trade_cal_rows(con, tables, years, latest_updates))
        rows.extend(
            _annual_daily_rows(
                con,
                tables,
                "prices",
                table_label("prices"),
                years,
                expected_counts,
                latest_updates,
            )
        )
        rows.extend(
            _annual_daily_rows(
                con,
                tables,
                "daily_basic",
                table_label("daily_basic"),
                years,
                expected_counts,
                latest_updates,
            )
        )
        for module, label in ANNUAL_STATUS_ITEMS[3:7]:
            rows.extend(
                _annual_financial_rows(
                    con,
                    tables,
                    module,
                    label,
                    years,
                    stock_counts_by_year,
                    latest_updates,
                )
            )
        rows.extend(
            _annual_index_rows(
                con,
                tables,
                years,
                open_dates,
                latest_updates,
            )
        )

    details = pd.DataFrame(rows, columns=detail_columns)
    if details.empty:
        return {"stock_basic": stock_basic, "namechange": namechange, "details": details}

    item_order = {label: index for index, (_, label) in enumerate(ANNUAL_STATUS_ITEMS)}
    details["_item_order"] = details["item"].map(item_order)
    details = details.sort_values(["_item_order", "year"]).drop(columns="_item_order")
    details["year"] = details["year"].astype(int)
    details["ratio"] = details["ratio"].astype(float)
    return {
        "stock_basic": stock_basic,
        "namechange": namechange,
        "details": details.reset_index(drop=True),
    }


def _stock_basic_status_summary(
    con,
    tables: set[str],
    latest_updates: dict[str, object],
) -> dict[str, object]:
    stock_count = _table_row_count(con, tables, "stock_basic")
    return {
        "status": "完成" if stock_count > 0 else "未同步",
        "stock_count": stock_count,
        "latest_update": _latest_update_text(latest_updates.get("stock_basic")),
    }


def _namechange_status_summary(
    con,
    tables: set[str],
    latest_updates: dict[str, object],
) -> dict[str, object]:
    row_count = _table_row_count(con, tables, "namechange")
    return {
        "status": "完成" if row_count > 0 or "namechange" in latest_updates else "未同步",
        "row_count": row_count,
        "latest_update": _latest_update_text(latest_updates.get("namechange")),
    }


def _annual_status_years(con, tables: set[str]) -> set[int]:
    years: set[int] = set()
    for table_name, date_field in [
        ("trade_cal", "cal_date"),
        ("prices", "trade_date"),
        ("daily_basic", "trade_date"),
        ("index_prices", "trade_date"),
    ]:
        years.update(_years_from_table_dates(con, tables, table_name, date_field))
    years.update(
        _years_from_sync_progress(
            con,
            tables,
            {"fina_indicator", "income", "balancesheet", "cashflow", "index_prices"},
        )
    )
    return years


def _years_from_table_dates(
    con,
    tables: set[str],
    table_name: str,
    date_field: str,
) -> set[int]:
    if table_name not in tables:
        return set()
    rows = con.execute(
        f"""
        SELECT DISTINCT substr(CAST({_quote_identifier(date_field)} AS VARCHAR), 1, 4) AS year
        FROM {_quote_identifier(table_name)}
        WHERE {_quote_identifier(date_field)} IS NOT NULL
        """
    ).fetchall()
    return {
        int(year)
        for (year,) in rows
        if year is not None and str(year).isdigit()
    }


def _years_from_sync_progress(
    con,
    tables: set[str],
    modules: set[str],
) -> set[int]:
    if "sync_progress" not in tables or not modules:
        return set()
    placeholders = ", ".join("?" for _ in modules)
    rows = con.execute(
        f"""
        SELECT CAST(start_date AS VARCHAR) AS start_date, CAST(end_date AS VARCHAR) AS end_date
        FROM sync_progress
        WHERE module IN ({placeholders})
          AND start_date IS NOT NULL
          AND end_date IS NOT NULL
        """,
        list(modules),
    ).fetchall()
    years: set[int] = set()
    for start_date, end_date in rows:
        start_year = _extract_year(start_date)
        end_year = _extract_year(end_date)
        if start_year is None or end_year is None:
            continue
        years.update(range(start_year, end_year + 1))
    return years


def _extract_year(value: object) -> Optional[int]:
    text = str(value or "")
    if len(text) < 4 or not text[:4].isdigit():
        return None
    return int(text[:4])


def _stock_counts_by_year(
    con,
    tables: set[str],
    years: list[int],
) -> dict[int, int]:
    if "stock_basic" not in tables or not years:
        return {year: 0 for year in years}
    stock_basic = con.execute("SELECT * FROM stock_basic").fetchdf()
    if stock_basic.empty:
        return {year: 0 for year in years}

    if "delist_date" not in stock_basic.columns:
        stock_basic["delist_date"] = pd.NA
    list_dates = pd.to_datetime(stock_basic["list_date"], format="%Y%m%d", errors="coerce")
    delist_dates = pd.to_datetime(stock_basic["delist_date"], format="%Y%m%d", errors="coerce")
    if list_dates.dropna().empty:
        return {year: 0 for year in years}
    return {
        year: int(
            (
                (list_dates <= pd.Timestamp(year=year, month=12, day=31))
                & (delist_dates.isna() | (delist_dates >= pd.Timestamp(year=year, month=1, day=1)))
            ).sum()
        )
        for year in years
    }


def _annual_trade_cal_rows(
    con,
    tables: set[str],
    years: list[int],
    latest_updates: dict[str, object],
) -> list[dict[str, object]]:
    observed_by_year = {year: 0 for year in years}
    if "trade_cal" in tables:
        trade_cal = con.execute(
            """
            SELECT CAST(cal_date AS VARCHAR) AS cal_date
            FROM trade_cal
            WHERE cal_date IS NOT NULL
            """
        ).fetchdf()
        if not trade_cal.empty:
            trade_dates = pd.to_datetime(
                trade_cal["cal_date"], format="%Y%m%d", errors="coerce"
            ).dropna()
            if not trade_dates.empty:
                observed_by_year.update(
                    trade_dates.dt.year.value_counts().sort_index().astype(int).to_dict()
                )

    rows = []
    for year in years:
        expected = int(pd.Timestamp(year=year, month=12, day=31).dayofyear)
        ratio = observed_by_year.get(year, 0) / expected if expected else 0.0
        rows.append(
            _annual_status_row(
                table_label("trade_cal"),
                year,
                ratio,
                latest_updates.get("trade_cal"),
            )
        )
    return rows


def _annual_daily_rows(
    con,
    tables: set[str],
    table_name: str,
    label: str,
    years: list[int],
    expected_counts: pd.DataFrame,
    latest_updates: dict[str, object],
) -> list[dict[str, object]]:
    actual_by_year = {year: 0 for year in years}
    covered_dates_by_year = {year: 0 for year in years}
    counts = _daily_row_counts(con, tables, table_name, None, None)
    if not counts.empty:
        counts = counts.copy()
        counts["year"] = counts["trade_date"].astype(str).str[:4].astype(int)
        actual_by_year.update(
            counts.groupby("year")["row_count"].sum().astype(int).to_dict()
        )
        covered_dates_by_year.update(
            counts.groupby("year")["trade_date"].nunique().astype(int).to_dict()
        )

    expected_by_year = {year: 0 for year in years}
    expected_dates_by_year = {year: 0 for year in years}
    if not expected_counts.empty and "expected_stock_count" in expected_counts.columns:
        expected = expected_counts.copy()
        expected["year"] = expected["trade_date"].astype(str).str[:4].astype(int)
        expected["expected_stock_count"] = pd.to_numeric(
            expected["expected_stock_count"], errors="coerce"
        )
        grouped = (
            expected.groupby("year")["expected_stock_count"]
            .sum(min_count=1)
            .fillna(0)
            .astype(float)
            .to_dict()
        )
        expected_by_year.update({int(year): int(value) for year, value in grouped.items()})
        expected_dates_by_year.update(
            expected.groupby("year")["trade_date"].nunique().astype(int).to_dict()
        )

    rows = []
    for year in years:
        actual_total = int(actual_by_year.get(year, 0))
        expected_total = int(expected_by_year.get(year, 0))
        covered_dates = int(covered_dates_by_year.get(year, 0))
        expected_dates = int(expected_dates_by_year.get(year, 0))
        ratio = _coverage_ratio(covered_dates, expected_dates)
        display_text = _annual_daily_display_text(
            covered_dates,
            expected_dates,
            actual_total,
            expected_total,
            ratio,
        )
        rows.append(
            _annual_status_row(
                label,
                year,
                ratio,
                latest_updates.get(table_name),
                display_text=display_text,
            )
        )
    return rows


def _annual_financial_rows(
    con,
    tables: set[str],
    module: str,
    label: str,
    years: list[int],
    stock_counts_by_year: dict[int, int],
    latest_updates: dict[str, object],
) -> list[dict[str, object]]:
    status_by_year = _sync_progress_item_sets_by_year(con, tables, module, years)
    rows = []
    for year in years:
        success_count = len(status_by_year[year]["success"])
        expected_total = int(stock_counts_by_year.get(year, 0))
        ratio = _coverage_ratio(success_count, expected_total)
        rows.append(
            _annual_status_row(
                label,
                year,
                ratio,
                latest_updates.get(module),
            )
        )
    return rows


def _annual_index_rows(
    con,
    tables: set[str],
    years: list[int],
    open_dates: pd.DataFrame,
    latest_updates: dict[str, object],
) -> list[dict[str, object]]:
    actual_by_year = {year: 0 for year in years}
    distinct_dates_by_year = {year: 0 for year in years}
    if "index_prices" in tables:
        counts = con.execute(
            """
            SELECT
                substr(CAST(trade_date AS VARCHAR), 1, 4) AS year,
                COUNT(*) AS row_count,
                COUNT(DISTINCT trade_date) AS trade_date_count
            FROM index_prices
            WHERE trade_date IS NOT NULL
            GROUP BY 1
            """
        ).fetchall()
        for year, row_count, trade_date_count in counts:
            if year is None or not str(year).isdigit():
                continue
            actual_by_year[int(year)] = int(row_count or 0)
            distinct_dates_by_year[int(year)] = int(trade_date_count or 0)

    expected_dates_by_year = {year: 0 for year in years}
    if not open_dates.empty:
        expected_dates = open_dates.copy()
        expected_dates["year"] = expected_dates["trade_date"].astype(str).str[:4].astype(int)
        expected_dates_by_year.update(
            expected_dates["year"].value_counts().sort_index().astype(int).to_dict()
        )

    rows = []
    expected_codes = len(BENCHMARK_INDEXES)
    for year in years:
        expected_dates = int(expected_dates_by_year.get(year, 0)) or int(
            distinct_dates_by_year.get(year, 0)
        )
        expected_total = expected_dates * expected_codes
        ratio = _coverage_ratio(int(actual_by_year.get(year, 0)), expected_total)
        rows.append(
            _annual_status_row(
                table_label("index_prices"),
                year,
                ratio,
                latest_updates.get("index_prices"),
            )
        )
    return rows


def _sync_progress_item_sets_by_year(
    con,
    tables: set[str],
    module: str,
    years: list[int],
) -> dict[int, dict[str, set[str]]]:
    status_by_year = {
        year: {"success": set(), "failed": set()}
        for year in years
    }
    if "sync_progress" not in tables or not years:
        return status_by_year

    rows = con.execute(
        """
        SELECT
            CAST(item_key AS VARCHAR) AS item_key,
            CAST(start_date AS VARCHAR) AS start_date,
            CAST(end_date AS VARCHAR) AS end_date,
            CAST(status AS VARCHAR) AS status
        FROM sync_progress
        WHERE module = ?
          AND start_date IS NOT NULL
          AND end_date IS NOT NULL
        """,
        [module],
    ).fetchall()
    for item_key, start_date, end_date, status in rows:
        start_year = _extract_year(start_date)
        end_year = _extract_year(end_date)
        if start_year is None or end_year is None:
            continue
        for year in years:
            if start_year <= year <= end_year:
                if status == "failed":
                    status_by_year[year]["failed"].add(item_key)
                elif status == "success":
                    status_by_year[year]["success"].add(item_key)
    for year in years:
        status_by_year[year]["success"] -= status_by_year[year]["failed"]
    return status_by_year


def _coverage_ratio(observed: int, expected: int) -> float:
    if expected <= 0:
        return 1.0 if observed > 0 else 0.0
    return min(max(observed / expected, 0.0), 1.0)


def _annual_status_row(
    item: str,
    year: int,
    ratio: float,
    latest_update: object,
    display_text: Optional[str] = None,
) -> dict[str, object]:
    ratio = min(max(float(ratio or 0.0), 0.0), 1.0)
    if ratio >= 0.999:
        status = "完成"
        resolved_display_text = display_text or "100%"
    elif ratio > 0:
        status = "部分"
        resolved_display_text = display_text or _format_ratio_text(ratio)
    else:
        status = "未同步"
        resolved_display_text = display_text or "0%"
    return {
        "item": item,
        "year": year,
        "ratio": ratio,
        "display_text": resolved_display_text,
        "latest_update": _latest_update_text(latest_update),
        "status": status,
    }


def _annual_daily_display_text(
    covered_dates: int,
    expected_dates: int,
    actual_rows: int,
    expected_rows: int,
    ratio: float,
) -> str:
    if expected_dates > 0:
        return f"{covered_dates}/{expected_dates}天"
    if expected_rows > 0:
        return _format_ratio_text(_coverage_ratio(actual_rows, expected_rows))
    if actual_rows > 0:
        return "已同步"
    return "0天"


def _format_ratio_text(ratio: float) -> str:
    percentage = ratio * 100
    if abs(percentage - round(percentage)) < 0.05:
        return f"{int(round(percentage))}%"
    return f"{percentage:.1f}%"


PRICE_COLUMNS = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "amount",
    "amount_yuan",
    "adj_factor",
    "up_limit",
    "down_limit",
)

STOCK_BASIC_COLUMNS = (
    "ts_code",
    "name",
    "industry",
    "market",
    "list_status",
    "list_date",
    "delist_date",
)

NAMECHANGE_COLUMNS = (
    "ts_code",
    "name",
    "start_date",
    "end_date",
    "ann_date",
    "change_reason",
)

DAILY_BASIC_COLUMNS = (
    "ts_code",
    "trade_date",
    "pe_ttm",
    "pb",
    "total_mv",
    "circ_mv",
    "turnover_rate",
)

FINA_INDICATOR_COLUMNS = (
    "ts_code",
    "ann_date",
    "roe",
    "q_roe",
    "roe_dt",
    "revenue_yoy",
    "tr_yoy",
    "or_yoy",
    "profit_yoy",
    "netprofit_yoy",
    "dt_netprofit_yoy",
    "ocf_to_profit",
    "debt_to_assets",
    "grossprofit_margin",
    "grossprofit_margin_q",
    "netprofit_margin",
    "eps",
    "dt_eps",
)

INCOME_COLUMNS = (
    "ts_code",
    "ann_date",
    "f_ann_date",
    "n_income_attr_p",
)


def load_bundle(
    start_date: str,
    end_date: str,
    include_unused_financials: bool = False,
) -> DataBundle:
    price_where = f"trade_date >= '{start_date}' AND trade_date <= '{end_date}'"
    return DataBundle(
        prices=read_table("prices", price_where, columns=PRICE_COLUMNS),
        stock_basic=read_table("stock_basic", columns=STOCK_BASIC_COLUMNS),
        namechange=read_table(
            "namechange",
            f"(start_date IS NULL OR start_date <= '{end_date}') AND "
            f"(end_date IS NULL OR end_date >= '{start_date}')",
            columns=NAMECHANGE_COLUMNS,
        ),
        daily_basic=read_table("daily_basic", price_where, columns=DAILY_BASIC_COLUMNS),
        fina_indicator=read_table(
            "fina_indicator",
            f"ann_date <= '{end_date}'",
            columns=FINA_INDICATOR_COLUMNS,
        ),
        income=read_table("income", columns=INCOME_COLUMNS),
        balancesheet=read_table("balancesheet") if include_unused_financials else pd.DataFrame(),
        cashflow=read_table("cashflow") if include_unused_financials else pd.DataFrame(),
        historical_name_complete=_historical_name_range_complete(start_date, end_date),
    )


def _historical_name_range_complete(start_date: str, end_date: str) -> bool:
    init_db()
    if not table_exists("stock_basic"):
        return False
    with _duckdb() as con:
        tables = {
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        expected = set(_stock_codes_for_readiness(con, tables, start_date, end_date))
    if not expected:
        return False
    return expected.issubset(completed_sync_items("namechange", start_date, end_date))


def benchmark_report(
    start_date: str,
    end_date: str,
    strategy_return: float,
    indexes: Optional[Dict[str, str]] = None,
) -> pd.DataFrame:
    init_db()
    columns = [
        "基准",
        "代码",
        "起始日期",
        "起始点位",
        "结束日期",
        "结束点位",
        "区间涨幅",
        "年化涨幅",
        "策略区间收益",
        "超额收益",
        "是否跑赢",
    ]
    if not table_exists("index_prices"):
        return pd.DataFrame(columns=columns)

    index_map = indexes or BENCHMARK_INDEXES
    rows = []
    with _duckdb() as con:
        for code, label in index_map.items():
            data = con.execute(
                """
                SELECT
                    CAST(trade_date AS VARCHAR) AS trade_date,
                    CAST(close AS DOUBLE) AS close
                FROM index_prices
                WHERE ts_code = ?
                  AND trade_date >= ?
                  AND trade_date <= ?
                  AND close IS NOT NULL
                ORDER BY trade_date
                """,
                [code, start_date, end_date],
            ).fetchdf()
            if data.empty:
                continue
            start_row = data.iloc[0]
            end_row = data.iloc[-1]
            start_close = float(start_row["close"])
            end_close = float(end_row["close"])
            if start_close <= 0:
                continue
            benchmark_return = end_close / start_close - 1
            excess_return = float(strategy_return) - benchmark_return
            rows.append(
                {
                    "基准": label,
                    "代码": code,
                    "起始日期": str(start_row["trade_date"]),
                    "起始点位": start_close,
                    "结束日期": str(end_row["trade_date"]),
                    "结束点位": end_close,
                    "区间涨幅": benchmark_return,
                    "年化涨幅": annualized_return(
                        benchmark_return, start_row["trade_date"], end_row["trade_date"]
                    ),
                    "策略区间收益": float(strategy_return),
                    "超额收益": excess_return,
                    "是否跑赢": "是" if excess_return > 0 else "否",
                }
            )
    return pd.DataFrame(rows, columns=columns)


def index_daily_prices(
    start_date: str,
    end_date: str,
    indexes: Optional[Dict[str, str]] = None,
    normalize: bool = True,
) -> pd.DataFrame:
    """返回各指数每日收盘价 DataFrame（行=日期，列=指数中文名）。normalize=True 时归一化起点为 1。"""
    init_db()
    index_map = indexes or BENCHMARK_INDEXES
    if not table_exists("index_prices"):
        return pd.DataFrame(columns=list(index_map.values()))
    frames = []
    with _duckdb() as con:
        for code, label in index_map.items():
            data = con.execute(
                """
                SELECT CAST(trade_date AS VARCHAR) AS trade_date,
                       CAST(close AS DOUBLE) AS close
                FROM index_prices
                WHERE ts_code = ?
                  AND trade_date >= ?
                  AND trade_date <= ?
                  AND close IS NOT NULL
                ORDER BY trade_date
                """,
                [code, start_date, end_date],
            ).fetchdf()
            if data.empty:
                continue
            data["trade_date"] = pd.to_datetime(data["trade_date"], format="%Y%m%d", errors="coerce")
            data = data.set_index("trade_date")
            if normalize:
                data[label] = data["close"] / data["close"].iloc[0]
            else:
                data[label] = data["close"]
            frames.append(data[[label]])
    if not frames:
        return pd.DataFrame(columns=list(index_map.values()))
    return pd.concat(frames, axis=1).sort_index()


def index_period_report(
    start_date: str,
    end_date: str,
    code: str = "000001.SH",
    label: str = "上证指数",
    period: str = "W",
) -> pd.DataFrame:
    init_db()
    columns = ["周期", "起始日期", "结束日期", "开盘", "最高", "最低", "收盘", "涨跌幅", "成交量", "成交额"]
    if not table_exists("index_prices"):
        return pd.DataFrame(columns=columns)
    with _duckdb() as con:
        data = con.execute(
            """
            SELECT
                CAST(trade_date AS VARCHAR) AS trade_date,
                CAST(open AS DOUBLE) AS open,
                CAST(high AS DOUBLE) AS high,
                CAST(low AS DOUBLE) AS low,
                CAST(close AS DOUBLE) AS close,
                CAST(vol AS DOUBLE) AS vol,
                CAST(amount AS DOUBLE) AS amount
            FROM index_prices
            WHERE ts_code = ?
              AND trade_date >= ?
              AND trade_date <= ?
              AND close IS NOT NULL
            ORDER BY trade_date
            """,
            [code, start_date, end_date],
        ).fetchdf()
    if data.empty:
        return pd.DataFrame(columns=columns)
    dates = pd.to_datetime(data["trade_date"], format="%Y%m%d", errors="coerce")
    if str(period).upper().startswith("M"):
        data["周期"] = dates.dt.strftime("%Y-%m")
    else:
        iso = dates.dt.isocalendar()
        data["周期"] = iso["year"].astype(str) + "-W" + iso["week"].astype(str).str.zfill(2)
    rows = []
    for period_key, frame in data.groupby("周期", sort=True):
        frame = frame.sort_values("trade_date")
        open_price = float(frame["open"].dropna().iloc[0]) if frame["open"].notna().any() else float(frame["close"].iloc[0])
        close_price = float(frame["close"].iloc[-1])
        rows.append(
            {
                "周期": period_key,
                "起始日期": str(frame["trade_date"].iloc[0]),
                "结束日期": str(frame["trade_date"].iloc[-1]),
                "开盘": open_price,
                "最高": float(frame["high"].max()),
                "最低": float(frame["low"].min()),
                "收盘": close_price,
                "涨跌幅": close_price / open_price - 1 if open_price else 0.0,
                "成交量": float(frame["vol"].sum(skipna=True)),
                "成交额": float(frame["amount"].sum(skipna=True)),
            }
        )
    return pd.DataFrame(rows, columns=columns)


def aggregate_weekly_monthly() -> None:
    init_db()
    if not table_exists("prices"):
        return
    with _duckdb() as con:
        con.execute(
            """
            CREATE OR REPLACE TABLE weekly_prices AS
            WITH base AS (
                SELECT *,
                       strftime(strptime(trade_date, '%Y%m%d'), '%G%V') AS period_key
                FROM prices
            ),
            ranked AS (
                SELECT *,
                       row_number() OVER (PARTITION BY ts_code, period_key ORDER BY trade_date ASC) AS rn_asc,
                       row_number() OVER (PARTITION BY ts_code, period_key ORDER BY trade_date DESC) AS rn_desc
                FROM base
            )
            SELECT
                ts_code,
                period_key,
                min(trade_date) AS start_date,
                max(trade_date) AS end_date,
                max(CASE WHEN rn_asc = 1 THEN open END) AS open,
                max(high) AS high,
                min(low) AS low,
                max(CASE WHEN rn_desc = 1 THEN close END) AS close,
                sum(vol) AS vol,
                sum(amount) AS amount
            FROM ranked
            GROUP BY ts_code, period_key
            """
        )
        con.execute(
            """
            CREATE OR REPLACE TABLE monthly_prices AS
            WITH base AS (
                SELECT *,
                       substr(trade_date, 1, 6) AS period_key
                FROM prices
            ),
            ranked AS (
                SELECT *,
                       row_number() OVER (PARTITION BY ts_code, period_key ORDER BY trade_date ASC) AS rn_asc,
                       row_number() OVER (PARTITION BY ts_code, period_key ORDER BY trade_date DESC) AS rn_desc
                FROM base
            )
            SELECT
                ts_code,
                period_key,
                min(trade_date) AS start_date,
                max(trade_date) AS end_date,
                max(CASE WHEN rn_asc = 1 THEN open END) AS open,
                max(high) AS high,
                min(low) AS low,
                max(CASE WHEN rn_desc = 1 THEN close END) AS close,
                sum(vol) AS vol,
                sum(amount) AS amount
            FROM ranked
            GROUP BY ts_code, period_key
            """
        )


def database_status() -> pd.DataFrame:
    init_db()
    rows = []
    with _duckdb() as con:
        tables = con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
        ).fetchall()
        for (table_name,) in tables:
            count = con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
            rows.append({"table": table_label(table_name), "rows": count})
    return pd.DataFrame(rows).sort_values("table") if rows else pd.DataFrame()
