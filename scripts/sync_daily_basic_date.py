from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from data_sync.tushare_client import sync_daily_basic_trade_date
from strategy_tool.config import DB_PATH, ensure_app_dirs


def main() -> None:
    parser = argparse.ArgumentParser(description="同步单个交易日的 daily_basic 数据")
    parser.add_argument("--trade-date", required=True, help="交易日 YYYYMMDD")
    args = parser.parse_args()

    import duckdb

    ensure_app_dirs()
    with duckdb.connect(str(DB_PATH)) as conn:
        result = sync_daily_basic_trade_date(conn, args.trade_date)

    print(
        "daily_basic {trade_date} {status}: inserted={inserted} covered={covered} message={message}".format(
            trade_date=args.trade_date,
            status=result["status"],
            inserted=result["rows_inserted"],
            covered=result["rows_updated_or_deleted"],
            message=result["message"],
        )
    )


if __name__ == "__main__":
    main()
