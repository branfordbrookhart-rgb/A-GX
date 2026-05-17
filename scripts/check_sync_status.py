from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from strategy_tool.config import DB_PATH
from strategy_tool.storage import (
    annual_data_status_report,
    backtest_readiness_report,
    data_coverage_report,
)


def _print_section(title: str) -> None:
    print()
    print(title)
    print("=" * len(title))


def _print_frame(frame: pd.DataFrame, limit: int | None = None) -> None:
    if frame.empty:
        print("无")
        return
    display = frame.head(limit) if limit else frame
    print(display.to_string(index=False))
    if limit and len(frame) > limit:
        print(f"... 还有 {len(frame) - limit} 行未显示")


def _annual_matrix(details: pd.DataFrame) -> pd.DataFrame:
    if details.empty:
        return pd.DataFrame()
    display = details.copy()
    display["cell"] = display.apply(
        lambda row: f"{row['display_text']} ({row['status']})",
        axis=1,
    )
    ordered_items = display["item"].drop_duplicates().tolist()
    ordered_years = sorted(display["year"].astype(int).unique().tolist())
    matrix = display.pivot(index="item", columns="year", values="cell")
    matrix = matrix.reindex(index=ordered_items, columns=ordered_years).fillna("")
    matrix = matrix.reset_index().rename(columns={"item": "下载项目"})
    matrix.columns = [
        "下载项目" if column == "下载项目" else str(column)
        for column in matrix.columns
    ]
    return matrix


def main() -> None:
    parser = argparse.ArgumentParser(description="查看本地 DuckDB 下载进度和缺口")
    parser.add_argument("--start", default="20100101", help="开始日期 YYYYMMDD")
    parser.add_argument(
        "--end",
        default=date.today().strftime("%Y%m%d"),
        help="结束日期 YYYYMMDD，默认今天",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="缺失/不完整明细最多显示多少行",
    )
    args = parser.parse_args()

    print(f"数据库文件: {DB_PATH}")
    print("读取方式: 只读模式（数据库被其他进程占用时也能查看）")
    print(f"检查范围: {args.start} 至 {args.end}")

    readiness = backtest_readiness_report(args.start, args.end)
    coverage = data_coverage_report(args.start, args.end)
    annual = annual_data_status_report()

    _print_section("总体判断")
    print(f"{readiness['overall_status']}：{readiness['overall_message']}")

    _print_section("回测必需数据")
    _print_frame(readiness["required"])

    _print_section("可选财务表")
    _print_frame(readiness["optional"])

    _print_section("覆盖率摘要")
    _print_frame(coverage["summary"])

    _print_section("缺失开市日")
    _print_frame(coverage["missing_dates"], limit=args.limit)

    _print_section("疑似不完整日期")
    _print_frame(coverage["incomplete_dates"], limit=args.limit)

    _print_section("按年下载状态")
    stock_basic = annual.get("stock_basic", {})
    print(
        f"股票基础信息: {stock_basic.get('status', '未同步')} / "
        f"股票数量 {int(stock_basic.get('stock_count') or 0)} / "
        f"最近同步 {stock_basic.get('latest_update') or '未同步'}"
    )
    _print_frame(_annual_matrix(annual.get("details", pd.DataFrame())))


if __name__ == "__main__":
    main()
