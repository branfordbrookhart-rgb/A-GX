from __future__ import annotations

import argparse
import sys
from pathlib import Path
from time import monotonic
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from strategy_tool.tushare_client import (
    fetch_daily_bundle,
    fetch_financials,
    fetch_stock_basic,
    fetch_stock_namechanges,
    fetch_trade_cal,
)
from strategy_tool.sync_progress import SyncEtaClock, estimate_remaining, progress_counts


def _daily_progress_printer():
    eta_clock = SyncEtaClock()
    last_print_at = 0.0

    def print_progress(event: Dict[str, Any]) -> None:
        nonlocal last_print_at
        now = monotonic()
        if event.get("phase") not in {"prepare", "aggregate", "done"} and now - last_print_at < 1.0:
            return
        last_print_at = now
        counts = progress_counts(event, ("skipped_prices", "skipped_daily_basic"))
        total = counts["total"]
        completed = counts["completed"]
        active_total = counts["active_total"]
        active_completed = counts["active_completed"]
        elapsed = eta_clock.elapsed(event, now)
        remaining = estimate_remaining(elapsed, active_completed, active_total)
        phase_label = event.get("phase_label") or "同步中"
        item = event.get("item")
        current = f" 当前 {item}" if item else ""
        line = (
            f"\r{phase_label} {completed}/{total or '?'}{current} "
            f"本轮 {active_completed}/{active_total} "
            f"下载用时 {_format_duration(elapsed)} "
            f"预计剩余 {_format_duration(remaining)} "
            f"日线 {int(event.get('prices') or 0)} "
            f"指标 {int(event.get('daily_basic') or 0)} "
            f"跳过股票 {int(event.get('skipped_prices') or 0)} "
            f"跳过日期 {int(event.get('skipped_daily_basic') or 0)} "
            f"失败请求 {int(event.get('failed_requests') or 0)}"
        )
        print(line, end="", flush=True)
        if event.get("phase") == "done":
            print()

    return print_progress


def _financial_progress_printer():
    eta_clock = SyncEtaClock()
    last_print_at = 0.0

    def print_progress(event: Dict[str, Any]) -> None:
        nonlocal last_print_at
        now = monotonic()
        if event.get("action") not in {"skipped", "completed"} and now - last_print_at < 1.0:
            return
        last_print_at = now
        counts = progress_counts(event, ("skipped_items",))
        total = counts["total"]
        completed = counts["completed"]
        active_total = counts["active_total"]
        active_completed = counts["active_completed"]
        elapsed = eta_clock.elapsed(event, now)
        remaining = estimate_remaining(elapsed, active_completed, active_total)
        phase_label = event.get("phase_label") or "财务数据"
        item = event.get("item")
        current = f" 当前 {item}" if item else ""
        line = (
            f"\r{phase_label} {completed}/{total or '?'}{current} "
            f"本轮 {active_completed}/{active_total} "
            f"下载用时 {_format_duration(elapsed)} "
            f"预计剩余 {_format_duration(remaining)} "
            f"指标 {int(event.get('fina_indicator') or 0)} "
            f"利润 {int(event.get('income') or 0)} "
            f"资产 {int(event.get('balancesheet') or 0)} "
            f"现金流 {int(event.get('cashflow') or 0)} "
            f"跳过 {int(event.get('skipped_items') or 0)} "
            f"失败请求 {int(event.get('failed_requests') or 0)}"
        )
        print(line, end="", flush=True)

    return print_progress


def _format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "估算中"
    seconds = max(0, int(round(seconds)))
    minutes, second = divmod(seconds, 60)
    if minutes == 0:
        return f"{second}秒"
    hours, minute = divmod(minutes, 60)
    if hours == 0:
        return f"{minute}分{second:02d}秒"
    return f"{hours}小时{minute:02d}分"


def main() -> None:
    parser = argparse.ArgumentParser(description="同步 Tushare 数据到本地 DuckDB")
    parser.add_argument("--start", default="20100101", help="开始日期 YYYYMMDD")
    parser.add_argument("--end", required=True, help="结束日期 YYYYMMDD")
    parser.add_argument(
        "--module",
        choices=["all", "basic", "names", "calendar", "daily", "financial", "financial_core", "financial_extra"],
        default="all",
        help="同步模块",
    )
    args = parser.parse_args()

    if args.module in ("all", "basic"):
        print("同步股票基础信息...")
        print(fetch_stock_basic())
    if args.module in ("all", "names"):
        print("同步历史名称...")
        print(fetch_stock_namechanges(args.start, args.end))
    if args.module in ("all", "calendar"):
        print("同步交易日历...")
        print(fetch_trade_cal(args.start, args.end))
    if args.module in ("all", "daily"):
        print("同步日线、复权、涨跌停和每日指标...")
        print(fetch_daily_bundle(args.start, args.end, progress=_daily_progress_printer()))
    if args.module == "financial_core":
        print("同步核心财务数据（财务指标 + 利润表）...")
        print(
            fetch_financials(
                args.start,
                args.end,
                progress=_financial_progress_printer(),
                tables=("fina_indicator", "income"),
            )
        )
    if args.module in ("all", "financial", "financial_extra"):
        extra_tables = ("balancesheet", "cashflow") if args.module == "financial_extra" else None
        message = (
            "同步财务指标和三张表..."
            if args.module in ("all", "financial")
            else "同步扩展财务数据（资产负债表 + 现金流量表）..."
        )
        print(message)
        print(
            fetch_financials(
                args.start,
                args.end,
                progress=_financial_progress_printer(),
                tables=extra_tables,
            )
        )


if __name__ == "__main__":
    main()
