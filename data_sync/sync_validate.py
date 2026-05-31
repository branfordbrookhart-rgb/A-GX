from __future__ import annotations

from typing import Mapping

from .sync_metadata import ensure_metadata_tables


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
    for column, value in target_filters.items():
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


def _quote_identifier(name: str) -> str:
    return f'"{name.replace(chr(34), chr(34) * 2)}"'

