from __future__ import annotations

from collections import deque
import time
from typing import Optional

import pandas as pd

from strategy_tool.config import get_tushare_token

from .sync_metadata import write_data_coverage, write_sync_progress, write_update_log
from .upsert import upsert_dataframe


DEFAULT_TUSHARE_MAX_CALLS_PER_MINUTE = 120


class TushareClient:
    def __init__(
        self,
        pro,
        *,
        conn=None,
        max_calls_per_minute: int = DEFAULT_TUSHARE_MAX_CALLS_PER_MINUTE,
        max_retries: int = 3,
        sleep_func=time.sleep,
        monotonic_func=time.monotonic,
    ):
        self._pro = pro
        self._conn = conn
        self.max_calls_per_minute = int(max_calls_per_minute or DEFAULT_TUSHARE_MAX_CALLS_PER_MINUTE)
        self.max_retries = int(max_retries or 3)
        self._sleep = sleep_func
        self._monotonic = monotonic_func
        self._call_times: deque[float] = deque()

    def query(self, api_name: str, **params):
        attempt = 0
        while True:
            self._wait_for_slot()
            self._call_times.append(self._monotonic())
            try:
                if hasattr(self._pro, api_name):
                    return getattr(self._pro, api_name)(**params)
                return self._pro.query(api_name, **params)
            except Exception as exc:
                if not _is_frequency_limit_error(exc) or attempt >= self.max_retries:
                    self._write_query_log(api_name, params, "failed", str(exc))
                    raise
                attempt += 1
                self._write_query_log(api_name, params, "retry", str(exc), remark=f"retry {attempt}/{self.max_retries}")
                self._sleep(60.0)

    def __getattr__(self, api_name: str):
        return lambda **params: self.query(api_name, **params)

    def _wait_for_slot(self) -> None:
        while True:
            now = self._monotonic()
            while self._call_times and now - self._call_times[0] >= 60.0:
                self._call_times.popleft()
            if len(self._call_times) < self.max_calls_per_minute:
                return
            wait_seconds = max(0.0, 60.0 - (now - self._call_times[0]))
            self._sleep(wait_seconds)

    def _write_query_log(
        self,
        api_name: str,
        params: dict[str, object],
        status: str,
        error_message: str,
        *,
        remark: str = "",
    ) -> None:
        if self._conn is None:
            return
        try:
            start_date = str(params.get("start_date") or params.get("trade_date") or params.get("actual_date") or params.get("ann_date") or "")
            end_date = str(params.get("end_date") or start_date)
            write_update_log(
                self._conn,
                module_name="tushare_client",
                table_name=api_name,
                start_date=start_date,
                end_date=end_date,
                status=status,
                rows_inserted=0,
                error_message=error_message,
                remark=remark,
            )
        except Exception:
            pass


def _is_frequency_limit_error(exc: Exception) -> bool:
    message = str(exc)
    lowered = message.lower()
    return "频率超限" in message or "rate limit" in lowered or "too many requests" in lowered


def ensure_tushare_client(pro, *, conn=None) -> TushareClient:
    if isinstance(pro, TushareClient):
        if conn is not None and pro._conn is None:
            pro._conn = conn
        return pro
    return TushareClient(pro, conn=conn)


def pro_api(token: Optional[str] = None):
    import tushare as ts

    token = token or get_tushare_token()
    if not token:
        raise RuntimeError("缺少 Tushare token，请先在设置页保存 token。")
    ts.set_token(token)
    return TushareClient(ts.pro_api(token))


def sync_daily_basic_trade_date(
    conn,
    trade_date: str,
    token: Optional[str] = None,
    pro=None,
) -> dict[str, object]:
    from .sync_validate import check_data_exists

    table_name = "daily_basic"
    module_name = "daily_basic"
    data_type = "market_daily"
    scope_key = f"trade_date:{trade_date}"
    key_params = {
        "data_type": data_type,
        "scope_key": scope_key,
        "target_filters": {"trade_date": trade_date},
    }

    if check_data_exists(conn, table_name, key_params):
        run_id = write_update_log(
            conn,
            module_name=module_name,
            table_name=table_name,
            start_date=trade_date,
            end_date=trade_date,
            status="skipped",
            rows_inserted=0,
            rows_updated_or_deleted=0,
            remark="数据已存在，跳过下载",
        )
        return {
            "run_id": run_id,
            "status": "skipped",
            "rows_inserted": 0,
            "rows_updated_or_deleted": 0,
            "message": "数据已存在，跳过下载",
        }

    client = ensure_tushare_client(pro or pro_api(token), conn=conn)
    df = client.query("daily_basic", ts_code="", trade_date=trade_date)
    result = upsert_dataframe(
        conn,
        table_name,
        df,
        ["ts_code", "trade_date"],
        module_name=module_name,
        start_date=trade_date,
        end_date=trade_date,
    )
    if result["status"] == "success":
        write_data_coverage(
            conn,
            table_name=table_name,
            data_type=data_type,
            scope_key=scope_key,
            start_date=trade_date,
            end_date=trade_date,
            row_count=int(result["rows_inserted"] or 0),
            status="success",
            source="tushare",
        )
        write_sync_progress(
            conn,
            module_name=module_name,
            table_name=table_name,
            item_key=trade_date,
            start_date=trade_date,
            end_date=trade_date,
            row_count=int(result["rows_inserted"] or 0),
            status="success",
        )
    return result
