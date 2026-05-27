from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

import pandas as pd


@dataclass(frozen=True)
class BacktestParams:
    observation_start: str
    observation_end: str
    buy_start: str
    buy_end: str
    trade_end: str
    x_pct: float = 70.0
    take_profit_pct: float = 20.0
    stop_loss_pct: Optional[float] = None
    min_listing_days: int = 250
    liquidity_window: int = 60
    liquidity_amount_yuan: float = 30_000_000.0
    amount_unit: str = "thousand_yuan"
    exclude_st: bool = True
    exclude_bj: bool = True
    use_liquidity_filter: bool = True
    use_quality_filter: bool = True
    buy_ma_window: Optional[int] = None
    use_sell_confirmation: bool = False
    sell_confirmation_ma_window: int = 10
    sell_confirmation_pullback_pct: float = 10.0
    limit_tolerance_pct: float = 0.001
    benchmark_codes: Tuple[str, ...] = ("000300.SH", "000905.SH")


@dataclass(frozen=True)
class CycleTradingParams:
    buy_start: str
    buy_end: str
    trade_end: str
    x_pct: float = 70.0
    observation_years: int = 3
    buy_ma_window: Optional[int] = None
    entry_confirm_mode: str = "strict"
    cooling_days: int = 20
    max_trades_per_stock: int = 99
    max_trades_per_stock_per_year: int = 99
    take_profit_pct: float = 20.0
    stop_loss_pct: Optional[float] = None
    min_listing_days: int = 250
    liquidity_window: int = 60
    liquidity_amount_yuan: float = 30_000_000.0
    amount_unit: str = "thousand_yuan"
    exclude_st: bool = True
    exclude_bj: bool = True
    use_liquidity_filter: bool = True
    use_quality_filter: bool = True
    use_sell_confirmation: bool = False
    sell_confirmation_ma_window: int = 10
    sell_confirmation_pullback_pct: float = 10.0
    limit_tolerance_pct: float = 0.001
    benchmark_codes: Tuple[str, ...] = ("000300.SH", "000905.SH")

    @property
    def observation_start(self) -> str:
        return (
            pd.to_datetime(str(self.buy_start), format="%Y%m%d")
            - pd.Timedelta(days=int(self.observation_years) * 365)
        ).strftime("%Y%m%d")

    @property
    def observation_end(self) -> str:
        return pd.to_datetime(str(self.buy_start), format="%Y%m%d").strftime("%Y%m%d")


@dataclass(frozen=True)
class QualityThresholds:
    min_roe: float = 5.0
    min_revenue_yoy: float = -20.0
    min_profit_yoy: float = -30.0
    max_debt_to_assets: float = 80.0
    min_ocf_to_profit: float = -0.30
    use_min_roe: bool = True
    use_min_revenue_yoy: bool = True
    use_min_profit_yoy: bool = True
    use_max_debt_to_assets: bool = True
    use_min_ocf_to_profit: bool = True
    exclude_loss_companies: bool = True
    max_pe_industry_percentile: float = 0.90
    max_pb_industry_percentile: float = 0.90
    require_financial_snapshot: bool = True


@dataclass(frozen=True)
class CostModel:
    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    slippage_bps: float = 5.0

    def adjusted_buy_price(self, price: float) -> float:
        return price * (1 + self.slippage_bps / 10_000)

    def adjusted_sell_price(self, price: float) -> float:
        return price * (1 - self.slippage_bps / 10_000)

    def buy_fee(self, value: float) -> float:
        commission = max(value * self.commission_rate, self.min_commission)
        return commission + value * self.transfer_fee_rate

    def sell_fee(self, value: float) -> float:
        commission = max(value * self.commission_rate, self.min_commission)
        return commission + value * (self.transfer_fee_rate + self.stamp_duty_rate)


@dataclass
class DataBundle:
    prices: pd.DataFrame
    stock_basic: pd.DataFrame
    daily_basic: pd.DataFrame
    fina_indicator: pd.DataFrame
    income: pd.DataFrame
    balancesheet: pd.DataFrame
    cashflow: pd.DataFrame
    namechange: pd.DataFrame = field(default_factory=pd.DataFrame)
    historical_name_complete: bool = False

    @classmethod
    def empty(cls) -> "DataBundle":
        empty = pd.DataFrame()
        return cls(
            prices=empty.copy(),
            stock_basic=empty.copy(),
            daily_basic=empty.copy(),
            fina_indicator=empty.copy(),
            income=empty.copy(),
            balancesheet=empty.copy(),
            cashflow=empty.copy(),
            namechange=empty.copy(),
            historical_name_complete=False,
        )


@dataclass
class BacktestResult:
    layer: str
    layer_label: str
    trades: pd.DataFrame
    signals: pd.DataFrame
    funnel: pd.DataFrame
    logs: pd.DataFrame
    metrics: Dict[str, float]
    equity_curve: pd.DataFrame
    methodology: Dict[str, object] = field(default_factory=dict)
