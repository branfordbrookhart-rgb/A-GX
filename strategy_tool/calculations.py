from __future__ import annotations

import pandas as pd


def period_days(start_date: object, end_date: object) -> int:
    start = pd.to_datetime(_date_text(start_date), format="%Y%m%d", errors="coerce")
    end = pd.to_datetime(_date_text(end_date), format="%Y%m%d", errors="coerce")
    if pd.isna(start) or pd.isna(end):
        return 0
    return max(int((end - start).days), 1)


def annualized_return(period_return: float, start_date: object, end_date: object) -> float:
    days = period_days(start_date, end_date)
    if days <= 0:
        return 0.0
    if period_return <= -1:
        return -1.0
    return float((1 + period_return) ** (365 / days) - 1)


def _date_text(value: object) -> str:
    if value is None or pd.isna(value):
        return ""
    if isinstance(value, str):
        return value.replace("-", "")[:8]
    return pd.to_datetime(value).strftime("%Y%m%d")
