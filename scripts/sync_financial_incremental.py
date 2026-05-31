from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from data_sync.sync_financial_incremental import sync_financial_incremental
from strategy_tool.config import DB_PATH, ensure_app_dirs


def main() -> None:
    parser = argparse.ArgumentParser(description="按最近披露股票增量同步财务数据")
    parser.add_argument("--days", type=int, default=7, help="向前检查的披露天数，默认 7")
    parser.add_argument(
        "--include-balancesheet",
        action="store_true",
        help="显式开启资产负债表增量更新；默认不每日更新",
    )
    args = parser.parse_args()

    import duckdb

    ensure_app_dirs()
    with duckdb.connect(str(DB_PATH)) as conn:
        result = sync_financial_incremental(
            conn,
            days=args.days,
            include_balancesheet=args.include_balancesheet,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
