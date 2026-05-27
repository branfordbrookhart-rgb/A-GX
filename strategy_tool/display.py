from __future__ import annotations

from typing import Mapping

import pandas as pd


TABLE_LABELS = {
    "stock_basic": "基础信息",
    "namechange": "历史名称",
    "trade_cal": "交易日历",
    "prices": "日线数据",
    "weekly_prices": "周线数据",
    "monthly_prices": "月线数据",
    "daily_basic": "每日指标",
    "fina_indicator": "财务指标",
    "income": "利润表",
    "balancesheet": "资产负债表",
    "cashflow": "现金流量表",
    "update_log": "同步日志",
    "sync_progress": "同步进度",
    "index_prices": "指数行情",
}

METRIC_LABELS = {
    "trade_count": "交易数",
    "open_count": "未平仓数量",
    "total_buy_cost": "累计买入金额",
    "total_pnl": "总净收益",
    "total_fee": "交易费用合计",
    "capital_weighted_return": "资金加权收益率",
    "max_capital_return": "最大资金收益率",
    "annualized_return": "账户年化收益率",
    "return_period_days": "收益计算天数",
    "equal_weight_return": "等权单笔收益率",
    "win_rate": "胜率",
    "profit_loss_ratio": "盈亏比",
    "avg_holding_days": "平均持有天数",
    "max_capital_used": "最大资金占用",
    "max_drawdown": "最大回撤",
}

FUNNEL_COLUMN_LABELS = {
    "stage": "筛选阶段",
    "count": "剩余数量",
    "淘汰数": "淘汰数",
    "阶段通过率": "阶段通过率",
}

LOG_COLUMN_LABELS = {
    "ts_code": "股票代码",
    "name": "股票名称",
    "stage": "淘汰阶段",
    "reason": "淘汰原因",
    "count": "数量",
}

TRADE_COLUMN_LABELS = {
    "ts_code": "股票代码",
    "name": "股票名称",
    "industry": "行业",
    "stock_trade_round": "交易轮次",
    "is_repeat_trade": "是否重复交易",
    "signal_date": "信号日",
    "buy_date": "买入日",
    "buy_signal_date": "买入信号日",
    "entry_confirm_date": "均线确认日",
    "entry_confirm_mode": "买入确认模式",
    "actual_buy_date": "实际买入日",
    "actual_buy_price": "实际买入价",
    "exit_date": "卖出/盯市日",
    "actual_sell_date": "实际卖出日",
    "actual_sell_price": "实际卖出价",
    "sell_signal_date": "卖出信号日",
    "first_touch_date": "首次触价日",
    "signal_wait_days": "信号期时长",
    "previous_sell_date": "上一轮卖出日",
    "cooling_start_date": "冷却开始日",
    "cooling_end_date": "冷却结束日",
    "buy_ma_window": "均线确认",
    "buy_ma_value": "买入日均线",
    "use_sell_confirmation": "卖出确认",
    "sell_confirmation_ma_window": "卖出确认MA",
    "sell_confirmation_pullback_pct": "卖出回落%",
    "observation_high_date": "观察期高点日",
    "observation_high": "观察期最高价",
    "rolling_observation_high": "滚动观察高",
    "trigger_price": "回撤触发价",
    "buy_price": "买入价",
    "exit_price": "卖出/盯市价",
    "exit_type": "退出类型",
    "shares": "买入股数",
    "buy_value": "买入金额",
    "sell_value": "卖出/盯市金额",
    "buy_fee": "买入费用",
    "sell_fee": "卖出费用",
    "gross_pnl": "毛收益",
    "net_pnl": "净收益",
    "gross_return": "毛收益率",
    "net_return": "净收益率",
    "trade_return_pct": "交易收益率",
    "trade_profit": "交易收益",
    "exit_reason": "退出原因",
    "is_open": "是否未平仓",
    "holding_days": "持有天数",
    "avg_amount_yuan": "近60日均成交额",
    "quality_score": "质量得分",
    "profitability_score": "盈利能力得分",
    "growth_score": "成长得分",
    "valuation_score": "估值得分",
    "roe": "ROE",
    "revenue_yoy": "营收同比",
    "profit_yoy": "利润同比",
    "ocf_to_profit": "现金流/利润",
    "debt_to_assets": "资产负债率",
    "pe_ttm": "PE_TTM",
    "pb": "PB",
    "financial_ann_date": "财务公告日",
    "financial_end_date": "财务报告期",
    "income_ann_date": "利润表公告日",
    "income_end_date": "利润表报告期",
    "loss_filter_source": "亏损筛选来源",
    "loss_filter_value": "亏损筛选值",
    "listing_eligible_date": "上市资格生效日",
    "status_check_date": "状态判定日",
    "historical_name": "买入时历史名称",
}

EQUITY_COLUMN_LABELS = {
    "date": "日期",
    "net_pnl": "当日净收益",
    "cumulative_pnl": "累计净收益",
    "return_on_max_capital": "最大资金收益率",
}

STATUS_COLUMN_LABELS = {
    "table": "数据表",
    "table_name": "内部表名",
    "rows": "行数",
    "module": "数据",
    "start_date": "开始日期",
    "end_date": "结束日期",
    "row_count": "行数",
    "updated_at": "同步时间",
}


def table_label(name: object) -> str:
    text = "" if pd.isna(name) else str(name)
    return TABLE_LABELS.get(text, text)


def rename_columns(df: pd.DataFrame, labels: Mapping[str, str]) -> pd.DataFrame:
    if df is None or df.empty:
        return df.copy() if df is not None else pd.DataFrame()
    return df.rename(columns={key: value for key, value in labels.items() if key in df.columns})


def metrics_to_chinese(metrics: Mapping[str, object]) -> dict[str, object]:
    return {METRIC_LABELS.get(key, key): value for key, value in metrics.items()}


def dataframe_with_chinese_columns(
    df: pd.DataFrame,
    labels: Mapping[str, str],
) -> pd.DataFrame:
    return rename_columns(df, labels)
