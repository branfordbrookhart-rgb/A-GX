from __future__ import annotations

from typing import Optional

from strategy_tool.config import get_tushare_token

from .sync_metadata import write_data_coverage, write_sync_progress, write_update_log
from .sync_validate import check_data_exists
from .upsert import upsert_dataframe


def pro_api(token: Optional[str] = None):
    import tushare as ts

    token = token or get_tushare_token()
    if not token:
        raise RuntimeError("缺少 Tushare token，请先在设置页保存 token。")
    ts.set_token(token)
    return ts.pro_api(token)


def sync_daily_basic_trade_date(
    conn,
    trade_date: str,
    token: Optional[str] = None,
    pro=None,
) -> dict[str, object]:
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

    client = pro or pro_api(token)
    df = client.daily_basic(ts_code="", trade_date=trade_date)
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
