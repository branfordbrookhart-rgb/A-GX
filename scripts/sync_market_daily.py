from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from data_sync.sync_market_daily import sync_market_daily
from strategy_tool.config import DB_PATH, ensure_app_dirs


def main() -> None:
    parser = argparse.ArgumentParser(description="同步每日收盘后的行情类数据")
    parser.add_argument("--trade-date", help="交易日 YYYYMMDD；不传则同步最新交易日")
    args = parser.parse_args()

    import duckdb

    ensure_app_dirs()
    with duckdb.connect(str(DB_PATH)) as conn:
        result = sync_market_daily(conn, trade_date=args.trade_date)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
