from __future__ import annotations

from datetime import datetime, timedelta
from typing import Mapping
from uuid import uuid4

from strategy_tool.storage import BENCHMARK_INDEXES

from .sync_metadata import ensure_metadata_tables, write_validation_report
from .tushare_client import ensure_tushare_client


PRIMARY_KEYS = {
    "prices": ("ts_code", "trade_date"),
    "daily_basic": ("ts_code", "trade_date"),
    "index_prices": ("ts_code", "trade_date"),
    "fina_indicator": ("ts_code", "end_date", "ann_date"),
    "income": ("ts_code", "end_date", "ann_date"),
    "cashflow": ("ts_code", "end_date", "ann_date"),
    "balancesheet": ("ts_code", "end_date", "ann_date"),
}


def check_data_exists(conn, table_name: str, key_params: Mapping[str, object]) -> bool:
    ensure_metadata_tables(conn)
    data_type = str(key_params.get("data_type") or "")
    scope_key = str(key_params.get("scope_key") or "")
    target_filters = key_params.get("target_filters") or {}
    if not data_type or not scope_key or not isinstance(target_filters, Mapping):
        raise ValueError("key_params must include data_type, scope_key, and target_filters")

    coverage_count = int(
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
    if coverage_count == 0:
        return False
    if not _table_exists(conn, table_name):
        return False

    clauses = []
    values = []
    if target_filters.get("row_exists") is True:
        row_count = int(
            conn.execute(
                f"SELECT COUNT(*) FROM {_quote_identifier(table_name)}"
            ).fetchone()[0]
        )
        return row_count > 0
    for column, value in target_filters.items():
        if column == "row_exists":
            continue
        if column == "cal_date_prefix":
            clauses.append("CAST(cal_date AS VARCHAR) LIKE ?")
            values.append(f"{value}%")
            continue
        clauses.append(f"{_quote_identifier(str(column))} = ?")
        values.append(value)
    if not clauses:
        raise ValueError("target_filters must not be empty")

    row_count = int(
        conn.execute(
            f"""
            SELECT COUNT(*)
            FROM {_quote_identifier(table_name)}
            WHERE {" AND ".join(clauses)}
            """,
            values,
        ).fetchone()[0]
    )
    return row_count > 0


def build_validation_report(
    conn,
    trade_date: str | None = None,
    days: int = 7,
    pro=None,
    write_report: bool = True,
) -> dict[str, object]:
    ensure_metadata_tables(conn)
    target_date = str(trade_date or _latest_trade_date(conn))
    checks = {
        "prices_latest": _daily_table_check(conn, "prices", target_date),
        "daily_basic_latest": _daily_table_check(conn, "daily_basic", target_date),
        "index_prices": _index_check(conn, target_date),
        "stock_basic": _stock_basic_check(conn),
        "namechange": _namechange_check(conn),
        "financial_disclosures": _financial_disclosure_check(conn, days, pro),
        "duplicates": _duplicate_check(conn),
        "prices_without_daily_basic": _prices_without_daily_basic_check(conn, target_date),
    }
    status = "passed" if all(check.get("status") != "failed" for check in checks.values()) else "failed"
    report = {
        "run_id": str(uuid4()),
        "trade_date": target_date,
        "status": status,
        "checks": checks,
    }
    if write_report:
        write_validation_report(
            conn,
            trade_date=target_date,
            status=status,
            report=report,
            run_id=str(report["run_id"]),
        )
    return report


def _latest_trade_date(conn) -> str:
    if _table_exists(conn, "trade_cal"):
        row = conn.execute(
            """
            SELECT max(CAST(cal_date AS VARCHAR))
            FROM trade_cal
            WHERE CAST(is_open AS VARCHAR) = '1'
            """
        ).fetchone()
        if row and row[0]:
            return str(row[0])
    return datetime.now().strftime("%Y%m%d")


def _daily_table_check(conn, table_name: str, trade_date: str) -> dict[str, object]:
    if not _table_exists(conn, table_name):
        return {"status": "failed", "row_count": 0, "message": f"{table_name} missing"}
    row_count = int(
        conn.execute(
            f"""
            SELECT COUNT(*)
            FROM {_quote_identifier(table_name)}
            WHERE CAST(trade_date AS VARCHAR) = ?
            """,
            [trade_date],
        ).fetchone()[0]
    )
    return {
        "status": "passed" if row_count > 0 else "failed",
        "row_count": row_count,
    }


def _index_check(conn, trade_date: str) -> dict[str, object]:
    expected = list(BENCHMARK_INDEXES.keys())
    if not _table_exists(conn, "index_prices"):
        return {"status": "failed", "missing_codes": expected, "row_count": 0}
    rows = conn.execute(
        """
        SELECT DISTINCT CAST(ts_code AS VARCHAR)
        FROM index_prices
        WHERE CAST(trade_date AS VARCHAR) = ?
        """,
        [trade_date],
    ).fetchall()
    present = {row[0] for row in rows}
    missing = [code for code in expected if code not in present]
    return {
        "status": "passed" if not missing else "failed",
        "missing_codes": missing,
        "row_count": len(present),
    }


def _stock_basic_check(conn) -> dict[str, object]:
    if not _table_exists(conn, "stock_basic"):
        return {"status": "failed", "row_count": 0, "message": "stock_basic missing"}
    columns = _table_columns(conn, "stock_basic")
    row_count = int(conn.execute("SELECT COUNT(*) FROM stock_basic").fetchone()[0])
    missing_columns = [
        column for column in ("ts_code", "name", "list_date") if column not in columns
    ]
    return {
        "status": "passed" if row_count > 0 and not missing_columns else "failed",
        "row_count": row_count,
        "missing_columns": missing_columns,
    }


def _namechange_check(conn) -> dict[str, object]:
    if not _table_exists(conn, "namechange"):
        return {"status": "failed", "row_count": 0, "message": "namechange missing"}
    columns = _table_columns(conn, "namechange")
    row_count = int(conn.execute("SELECT COUNT(*) FROM namechange").fetchone()[0])
    missing_columns = [
        column for column in ("ts_code", "name", "start_date") if column not in columns
    ]
    st_rows = 0
    if row_count > 0 and "name" in columns:
        st_rows = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM namechange
                WHERE CAST(name AS VARCHAR) LIKE '%ST%'
                """
            ).fetchone()[0]
        )
    return {
        "status": "passed" if row_count > 0 and not missing_columns else "failed",
        "row_count": row_count,
        "st_name_rows": st_rows,
        "missing_columns": missing_columns,
    }


def _financial_disclosure_check(conn, days: int, pro) -> dict[str, object]:
    disclosures = _validation_disclosures(conn, days, pro)
    if not disclosures:
        return {"status": "skipped", "checked": 0, "missing": []}
    missing = []
    for row in disclosures:
        for table_name in ("fina_indicator", "income", "cashflow"):
            if not _financial_row_exists(conn, table_name, row["ts_code"], row["end_date"], row["ann_date"]):
                missing.append(
                    {
                        "table_name": table_name,
                        "ts_code": row["ts_code"],
                        "end_date": row["end_date"],
                        "ann_date": row["ann_date"],
                    }
                )
    return {
        "status": "passed" if not missing else "failed",
        "checked": len(disclosures),
        "missing": missing[:20],
        "missing_count": len(missing),
    }


def _validation_disclosures(conn, days: int, pro) -> list[dict[str, str]]:
    end_date = datetime.now().strftime("%Y%m%d")
    start_date = (
        datetime.strptime(end_date, "%Y%m%d") - timedelta(days=max(1, int(days)) - 1)
    ).strftime("%Y%m%d")
    if pro is not None:
        client = ensure_tushare_client(pro, conn=conn)
        df = client.query("disclosure_date", start_date=start_date, end_date=end_date)
        if df is not None and not df.empty:
            return [
                {
                    "ts_code": str(row.get("ts_code")),
                    "end_date": str(row.get("end_date") or row.get("period")),
                    "ann_date": str(row.get("ann_date") or row.get("actual_date")),
                }
                for row in df.to_dict("records")
                if row.get("ts_code") and (row.get("end_date") or row.get("period")) and (row.get("ann_date") or row.get("actual_date"))
            ]
    if not _table_exists(conn, "financial_update_log"):
        return []
    rows = conn.execute(
        """
        SELECT DISTINCT
            CAST(ts_code AS VARCHAR) AS ts_code,
            CAST(end_date AS VARCHAR) AS end_date,
            CAST(ann_date AS VARCHAR) AS ann_date
        FROM financial_update_log
        WHERE disclosure_date >= ? AND disclosure_date <= ?
        """,
        [start_date, end_date],
    ).fetchall()
    return [{"ts_code": row[0], "end_date": row[1], "ann_date": row[2]} for row in rows]


def _financial_row_exists(conn, table_name: str, ts_code: str, end_date: str, ann_date: str) -> bool:
    if not _table_exists(conn, table_name):
        return False
    columns = _table_columns(conn, table_name)
    if not {"ts_code", "end_date", "ann_date"}.issubset(columns):
        return False
    return bool(
        conn.execute(
            f"""
            SELECT COUNT(*)
            FROM {_quote_identifier(table_name)}
            WHERE CAST(ts_code AS VARCHAR) = ?
              AND CAST(end_date AS VARCHAR) = ?
              AND CAST(ann_date AS VARCHAR) = ?
            """,
            [ts_code, end_date, ann_date],
        ).fetchone()[0]
    )


def _duplicate_check(conn) -> dict[str, object]:
    duplicates = {}
    for table_name, keys in PRIMARY_KEYS.items():
        if not _table_exists(conn, table_name):
            continue
        columns = _table_columns(conn, table_name)
        if not set(keys).issubset(columns):
            continue
        key_sql = ", ".join(_quote_identifier(key) for key in keys)
        dup_count = int(
            conn.execute(
                f"""
                SELECT COUNT(*)
                FROM (
                    SELECT {key_sql}, COUNT(*) AS row_count
                    FROM {_quote_identifier(table_name)}
                    GROUP BY {key_sql}
                    HAVING COUNT(*) > 1
                )
                """
            ).fetchone()[0]
        )
        if dup_count:
            duplicates[table_name] = dup_count
    return {
        "status": "passed" if not duplicates else "failed",
        "tables": duplicates,
    }


def _prices_without_daily_basic_check(conn, trade_date: str) -> dict[str, object]:
    if not _table_exists(conn, "prices"):
        return {"status": "skipped", "missing_count": 0}
    if not _table_exists(conn, "daily_basic"):
        row_count = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM prices
                WHERE CAST(trade_date AS VARCHAR) = ?
                """,
                [trade_date],
            ).fetchone()[0]
        )
        return {
            "status": "passed" if row_count == 0 else "failed",
            "missing_count": row_count,
        }
    missing_count = int(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM prices p
            LEFT JOIN daily_basic d
              ON CAST(p.ts_code AS VARCHAR) = CAST(d.ts_code AS VARCHAR)
             AND CAST(p.trade_date AS VARCHAR) = CAST(d.trade_date AS VARCHAR)
            WHERE CAST(p.trade_date AS VARCHAR) = ?
              AND d.ts_code IS NULL
            """,
            [trade_date],
        ).fetchone()[0]
    )
    return {
        "status": "passed" if missing_count == 0 else "failed",
        "missing_count": missing_count,
    }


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
