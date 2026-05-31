from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from data_sync.sync_validate import build_validation_report
from strategy_tool.config import DB_PATH, ensure_app_dirs


def main() -> None:
    parser = argparse.ArgumentParser(description="校验每日同步后的 DuckDB 数据状态")
    parser.add_argument("--trade-date", help="交易日 YYYYMMDD；不传则使用本地最新交易日")
    parser.add_argument("--days", type=int, default=7, help="财务披露检查窗口，默认 7 天")
    args = parser.parse_args()

    import duckdb

    ensure_app_dirs()
    with duckdb.connect(str(DB_PATH)) as conn:
        report = build_validation_report(conn, trade_date=args.trade_date, days=args.days)
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
