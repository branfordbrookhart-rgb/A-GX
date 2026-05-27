import pandas as pd
from pandas.testing import assert_frame_equal
import pytest

from strategy_tool import CycleTradingParams, DataBundle, run_cycle_trading
import strategy_tool.backtest as backtest
import strategy_tool.cycle_trading as cycle_trading
from strategy_tool.cycle_trading import _add_cycle_price_features, _find_cycle_exit
from strategy_tool.display import TRADE_COLUMN_LABELS


def test_cycle_price_features_use_natural_day_rolling_high_without_recalculation():
    prices = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20230102", "close_adj": 100.0, "low_adj": 100.0},
            {"ts_code": "000001.SZ", "trade_date": "20230103", "close_adj": 80.0, "low_adj": 80.0},
            {"ts_code": "000001.SZ", "trade_date": "20230104", "close_adj": 70.0, "low_adj": 70.0},
            {"ts_code": "000001.SZ", "trade_date": "20230105", "close_adj": 60.0, "low_adj": 60.0},
        ]
    )
    params = _params(
        buy_start="20230102",
        buy_end="20230105",
        observation_years=0.006,
        x_pct=70,
    )

    featured = _add_cycle_price_features(prices, params)

    assert pd.isna(featured.loc[0, "rolling_observation_high"])
    assert featured.loc[1, "rolling_observation_high"] == 100.0
    assert featured.loc[1, "rolling_observation_high_date"] == "20230102"
    assert featured.loc[2, "rolling_observation_high"] == 100.0
    assert featured.loc[3, "rolling_observation_high"] == 80.0
    assert featured.loc[3, "rolling_observation_high_date"] == "20230103"
    assert featured.loc[3, "cycle_trigger_price"] == 56.0


def test_cycle_state_machine_reads_precomputed_observation_features(monkeypatch):
    bundle = _cycle_bundle([10, 20, 14, 30, 16])
    bundle.prices.loc[bundle.prices["trade_date"] == "20230105", "low"] = 14.0
    params = _params(
        buy_start="20230104",
        buy_end="20230105",
        trade_end="20230106",
        x_pct=70,
        take_profit_pct=100,
    )

    def fail_if_called(*args, **kwargs):
        raise AssertionError("rolling observation should be precomputed once per stock")

    monkeypatch.setattr(cycle_trading, "_rolling_observation", fail_if_called)

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    assert not result.trades.empty


def test_cycle_returns_no_data_result_when_price_bundle_is_empty():
    result = run_cycle_trading(
        DataBundle.empty(),
        _params(),
        thresholds=_no_quality_thresholds(),
    )

    assert result.trades.empty
    assert result.logs.iloc[0]["reason"] == "没有价格数据"


def test_cycle_uses_prior_days_for_rolling_observation_high_and_buys_next_open():
    bundle = _cycle_bundle([10, 20, 14, 30, 16])
    bundle.prices.loc[bundle.prices["trade_date"] == "20230105", "open"] = 15.0
    bundle.prices.loc[bundle.prices["trade_date"] == "20230105", "low"] = 14.0
    bundle.prices.loc[bundle.prices["trade_date"] == "20230105", "down_limit"] = 13.5
    params = _params(
        buy_start="20230104",
        buy_end="20230105",
        trade_end="20230106",
        x_pct=70,
        take_profit_pct=100,
    )

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    trade = result.trades.iloc[0]
    assert trade["first_touch_date"] == "20230104"
    assert trade["buy_signal_date"] == "20230104"
    assert trade["actual_buy_date"] == "20230105"
    assert trade["buy_date"] == "20230105"
    assert trade["rolling_observation_high"] == 20.0
    assert trade["trigger_price"] == 14.0
    assert trade["actual_buy_price"] == 14.0
    assert trade["buy_price"] == 14.0


def test_cycle_loose_confirmation_does_not_require_second_touch():
    bundle = _cycle_bundle([10, 11, 12, 13, 20, 14, 21, 22])
    bundle.prices.loc[bundle.prices["trade_date"] == "20230111", "low"] = 14.0
    params = _params(
        buy_start="20230109",
        buy_end="20230112",
        trade_end="20230112",
        x_pct=70,
        buy_ma_window=5,
        entry_confirm_mode="loose",
        take_profit_pct=100,
    )

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    trade = result.trades.iloc[0]
    assert trade["first_touch_date"] == "20230109"
    assert trade["entry_confirm_date"] == "20230110"
    assert trade["actual_buy_date"] == "20230111"


def test_cycle_strict_confirmation_requires_second_touch():
    bundle = _cycle_bundle([10, 11, 12, 13, 20, 14, 21, 18, 19])
    bundle.prices.loc[bundle.prices["trade_date"] == "20230111", "low"] = 14.0
    bundle.prices.loc[bundle.prices["trade_date"] == "20230112", "low"] = 14.0
    params = _params(
        buy_start="20230109",
        buy_end="20230112",
        trade_end="20230112",
        x_pct=70,
        buy_ma_window=5,
        entry_confirm_mode="strict",
        take_profit_pct=100,
    )

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    trade = result.trades.iloc[0]
    assert trade["first_touch_date"] == "20230109"
    assert trade["entry_confirm_date"] == "20230111"
    assert trade["actual_buy_date"] == "20230112"


def test_cycle_discards_signal_when_actual_buy_day_exceeds_buy_end():
    bundle = _cycle_bundle([10, 20, 14, 15])
    params = _params(
        buy_start="20230104",
        buy_end="20230104",
        trade_end="20230105",
        x_pct=70,
        take_profit_pct=100,
    )

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    assert result.trades.empty


def test_cycle_admits_stock_listed_after_buy_window_starts_once_it_is_eligible():
    bundle = _cycle_bundle([20, 14, 15, 16])
    bundle.stock_basic.loc[0, "ts_code"] = "688001.SH"
    bundle.stock_basic.loc[0, "list_date"] = "20230102"
    bundle.prices["ts_code"] = "688001.SH"
    bundle.prices.loc[bundle.prices["trade_date"] == "20230104", "low"] = 14.0
    params = _params(
        buy_start="20230101",
        buy_end="20230105",
        trade_end="20230105",
        min_listing_days=1,
        x_pct=70,
        take_profit_pct=100,
    )

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    assert result.trades.iloc[0]["ts_code"] == "688001.SH"
    assert result.trades.iloc[0]["actual_buy_date"] == "20230104"
    assert result.trades.iloc[0]["listing_eligible_date"] == "20230103"
    assert "买入期内可参与(上市满250天)" in result.funnel["stage"].tolist()


def test_cycle_actual_buy_day_historical_st_fails_eligibility_stage():
    bundle = _cycle_bundle([20, 14, 14, 16])
    bundle.prices.loc[bundle.prices["trade_date"] == "20230104", "low"] = 14.0
    bundle.namechange = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "name": "*ST买入日",
                "start_date": "20230104",
                "end_date": "20230104",
            }
        ]
    )
    params = _params(
        buy_start="20230103",
        buy_end="20230104",
        trade_end="20230105",
        x_pct=70,
        take_profit_pct=100,
    )

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    assert result.trades.empty
    assert result.signals.iloc[0]["first_failure_stage"] == "上市资格"
    stage = result.funnel[result.funnel["stage"] == "候选日通过上市资格"].iloc[0]
    assert stage["count"] == 0


def test_cycle_reenters_only_after_cooling_and_new_touch():
    bundle = _cycle_bundle([10, 20, 14, 17, 19, 20, 14, 17, 18])
    bundle.prices.loc[bundle.prices["trade_date"] == "20230105", "low"] = 14.0
    bundle.prices.loc[bundle.prices["trade_date"] == "20230111", "low"] = 14.0
    params = _params(
        buy_start="20230104",
        buy_end="20230112",
        trade_end="20230112",
        x_pct=70,
        take_profit_pct=10,
        stop_loss_pct=None,
        cooling_days=1,
        max_trades_per_stock_per_year=5,
    )

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    assert result.trades["actual_buy_date"].tolist() == ["20230105", "20230111"]
    assert result.trades["stock_trade_round"].tolist() == [1, 2]
    second = result.trades.iloc[1]
    assert bool(second["is_repeat_trade"])
    assert second["previous_sell_date"] == "20230106"
    assert second["cooling_start_date"] == "20230106"
    assert second["cooling_end_date"] == "20230109"
    assert second["first_touch_date"] == "20230110"


def test_cycle_respects_total_and_yearly_trade_limits():
    bundle = _cycle_bundle([10, 20, 14, 17, 13, 20, 14, 17, 13, 20, 14, 17])
    bundle.prices.loc[bundle.prices["trade_date"] == "20230105", "low"] = 14.0
    params = _params(
        buy_start="20230104",
        buy_end="20230117",
        trade_end="20230117",
        x_pct=70,
        take_profit_pct=10,
        cooling_days=0,
        max_trades_per_stock=5,
        max_trades_per_stock_per_year=1,
    )

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    assert len(result.trades) == 1


def test_cycle_keeps_managing_position_after_buy_window_ends():
    bundle = _cycle_bundle([10, 20, 14, 15, 16, 18])
    bundle.prices.loc[bundle.prices["trade_date"] == "20230105", "low"] = 14.0
    params = _params(
        buy_start="20230104",
        buy_end="20230105",
        trade_end="20230109",
        x_pct=70,
        take_profit_pct=15,
        stop_loss_pct=None,
    )

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    trade = result.trades.iloc[0]
    assert trade["actual_buy_date"] == "20230105"
    assert trade["actual_sell_date"] == "20230109"
    assert trade["exit_reason"] == "止盈"


def test_cycle_reuses_quality_sources_for_repeated_failed_signals(monkeypatch):
    bundle = _cycle_bundle([10, 20, 14, 13, 12, 11, 10])
    bundle.fina_indicator = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "ann_date": "20230103",
                "roe": 1.0,
                "revenue_yoy": 10.0,
                "profit_yoy": 10.0,
                "debt_to_assets": 20.0,
                "ocf_to_profit": 1.0,
            }
        ]
    )
    params = _params(
        buy_start="20230104",
        buy_end="20230110",
        trade_end="20230110",
        use_quality_filter=True,
        take_profit_pct=100,
    )
    counts = {"financial": 0}
    target = cycle_trading if hasattr(cycle_trading, "_normalize_financial_frame") else backtest
    original = target._normalize_financial_frame

    def counted_normalize(*args, **kwargs):
        counts["financial"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(target, "_normalize_financial_frame", counted_normalize)

    result = run_cycle_trading(bundle, params)

    assert result.trades.empty
    assert counts["financial"] == 1


def test_cycle_jumps_to_next_liquidity_pass_after_liquidity_failure():
    bundle = _cycle_bundle([10, 20, 14, 13, 12, 11, 10])
    bundle.prices["amount"] = [10000, 10000, 10000, 10000, 50000, 50000, 50000]
    params = _params(
        buy_start="20230104",
        buy_end="20230110",
        trade_end="20230110",
        liquidity_window=2,
        liquidity_amount_yuan=30_000_000,
        use_liquidity_filter=True,
        take_profit_pct=100,
    )

    result = run_cycle_trading(bundle, params, thresholds=_no_quality_thresholds())

    assert result.signals["first_touch_date"].tolist() == ["20230104", "20230109"]
    assert result.signals["first_failure_stage"].tolist()[0] == "流动性"
    assert result.trades["actual_buy_date"].tolist() == ["20230110"]


def test_cycle_exit_scan_avoids_materializing_holding_records(monkeypatch):
    stock_prices = pd.DataFrame(
        [
            {"trade_date": "20230104", "open_adj": 10.0, "high_adj": 10.0, "low_adj": 10.0, "close_adj": 10.0},
            {"trade_date": "20230105", "open_adj": 10.5, "high_adj": 10.8, "low_adj": 10.4, "close_adj": 10.7},
            {"trade_date": "20230106", "open_adj": 10.9, "high_adj": 12.2, "low_adj": 10.8, "close_adj": 12.0},
        ]
    )
    params = _params(
        buy_start="20230104",
        buy_end="20230104",
        trade_end="20230106",
        take_profit_pct=20,
    )
    original_to_dict = pd.DataFrame.to_dict

    def fail_records_materialization(self, orient="dict", *args, **kwargs):
        if orient == "records":
            raise AssertionError("exit scan should not materialize one dict per holding day")
        return original_to_dict(self, orient=orient, *args, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "to_dict", fail_records_materialization)

    exit_info = _find_cycle_exit(stock_prices=stock_prices, buy_index=0, buy_price=10.0, params=params)

    assert exit_info["exit_date"] == "20230106"
    assert exit_info["exit_reason"] == "止盈"


def test_cycle_trade_labels_include_new_fields():
    assert TRADE_COLUMN_LABELS["stock_trade_round"] == "交易轮次"
    assert TRADE_COLUMN_LABELS["actual_buy_date"] == "实际买入日"
    assert TRADE_COLUMN_LABELS["trade_profit"] == "交易收益"


def test_cycle_params_expose_compat_observation_window():
    params = _params(
        buy_start="20240104",
        buy_end="20240131",
        trade_end="20240229",
        observation_years=3,
    )

    assert params.observation_start == "20210104"
    assert params.observation_end == "20240104"


def test_cycle_parallel_execution_matches_serial_result_and_reports_progress():
    bundle = _two_stock_cycle_bundle()
    params = _params(
        buy_start="20230104",
        buy_end="20230105",
        trade_end="20230106",
        take_profit_pct=100,
    )
    events = []

    serial = run_cycle_trading(
        bundle,
        params,
        thresholds=_no_quality_thresholds(),
        process_count=1,
    )
    parallel = run_cycle_trading(
        bundle,
        params,
        thresholds=_no_quality_thresholds(),
        progress=events.append,
        process_count=2,
    )

    assert_frame_equal(parallel.trades, serial.trades)
    assert_frame_equal(parallel.signals, serial.signals)
    assert_frame_equal(parallel.funnel, serial.funnel)
    assert_frame_equal(parallel.equity_curve, serial.equity_curve)
    assert parallel.metrics == serial.metrics
    progress = [event for event in events if event.get("sub_total")]
    assert progress[-1]["sub_completed"] == progress[-1]["sub_total"] == 2


@pytest.mark.parametrize("process_count", [0, 5])
def test_cycle_rejects_invalid_process_count(process_count):
    with pytest.raises(ValueError, match="process_count"):
        run_cycle_trading(
            _cycle_bundle([10, 20, 14, 17]),
            _params(),
            thresholds=_no_quality_thresholds(),
            process_count=process_count,
        )


def test_cycle_exit_no_confirmation_open_above_take_price():
    """未启用确认模式，open_adj > take_price，退出价应为 open_adj"""
    prices = pd.DataFrame([
        {"trade_date": "20230104", "open_adj": 10.0, "high_adj": 10.0, "low_adj": 10.0, "close_adj": 10.0},
        {"trade_date": "20230105", "open_adj": 13.0, "high_adj": 14.0, "low_adj": 12.5, "close_adj": 13.5},
    ])
    params = _params(take_profit_pct=20, trade_end="20230105")
    exit_info = _find_cycle_exit(stock_prices=prices, buy_index=0, buy_price=10.0, params=params)

    assert exit_info["exit_reason"] == "止盈"
    assert exit_info["exit_date"] == "20230105"
    assert exit_info["exit_price"] == 13.0  # max(open=13, take_price=12)
    assert not exit_info["is_open"]


def test_cycle_exit_no_confirmation_intraday_dip_to_take_price():
    """未启用确认模式，open_adj < take_price 但 high_adj >= take_price，退出价应为 take_price"""
    prices = pd.DataFrame([
        {"trade_date": "20230104", "open_adj": 10.0, "high_adj": 10.0, "low_adj": 10.0, "close_adj": 10.0},
        {"trade_date": "20230105", "open_adj": 11.0, "high_adj": 13.0, "low_adj": 10.8, "close_adj": 12.5},
    ])
    params = _params(take_profit_pct=20, trade_end="20230105")
    exit_info = _find_cycle_exit(stock_prices=prices, buy_index=0, buy_price=10.0, params=params)

    assert exit_info["exit_reason"] == "止盈"
    assert exit_info["exit_date"] == "20230105"
    assert exit_info["exit_price"] == 12.0  # take_price, since open=11 < 12
    assert not exit_info["is_open"]


def test_cycle_exit_no_confirmation_high_below_take_price():
    """未启用确认模式，high_adj < take_price，不应触发止盈"""
    prices = pd.DataFrame([
        {"trade_date": "20230104", "open_adj": 10.0, "high_adj": 10.0, "low_adj": 10.0, "close_adj": 10.0},
        {"trade_date": "20230105", "open_adj": 11.0, "high_adj": 11.8, "low_adj": 10.8, "close_adj": 11.5},
        {"trade_date": "20230106", "open_adj": 11.5, "high_adj": 11.9, "low_adj": 11.2, "close_adj": 11.7},
    ])
    params = _params(take_profit_pct=20, trade_end="20230106")
    exit_info = _find_cycle_exit(stock_prices=prices, buy_index=0, buy_price=10.0, params=params)

    assert exit_info["exit_reason"] == "未平仓盯市"
    assert exit_info["is_open"]
    assert exit_info["exit_price"] == 11.7  # last close_adj


def test_cycle_exit_confirmation_close_above_take_price():
    """启用确认模式，close_adj >= take_price，退出价应为 close_adj"""
    prices = pd.DataFrame([
        {"trade_date": "20230104", "open_adj": 10.0, "high_adj": 10.0, "low_adj": 10.0, "close_adj": 10.0},
        {"trade_date": "20230105", "open_adj": 11.0, "high_adj": 11.5, "low_adj": 10.8, "close_adj": 12.5},
    ])
    params = _params(take_profit_pct=20, trade_end="20230105", use_sell_confirmation=True)
    exit_info = _find_cycle_exit(stock_prices=prices, buy_index=0, buy_price=10.0, params=params)

    assert exit_info["exit_reason"] == "止盈-收盘确认"
    assert exit_info["exit_date"] == "20230105"
    assert exit_info["exit_price"] == 12.5  # close_adj, not max(open, take_price)
    assert not exit_info["is_open"]


def test_cycle_exit_confirmation_high_above_but_close_below_take_price():
    """启用确认模式，high_adj >= take_price 但 close_adj < take_price，不应触发止盈"""
    prices = pd.DataFrame([
        {"trade_date": "20230104", "open_adj": 10.0, "high_adj": 10.0, "low_adj": 10.0, "close_adj": 10.0},
        {"trade_date": "20230105", "open_adj": 12.5, "high_adj": 13.0, "low_adj": 11.8, "close_adj": 11.9},
        {"trade_date": "20230106", "open_adj": 11.8, "high_adj": 12.0, "low_adj": 11.5, "close_adj": 11.7},
    ])
    params = _params(take_profit_pct=20, trade_end="20230106", use_sell_confirmation=True)
    exit_info = _find_cycle_exit(stock_prices=prices, buy_index=0, buy_price=10.0, params=params)

    # 确认模式下以 close 判断，即使 high 达标但 close 未达标也不触发
    assert exit_info["exit_reason"] == "未平仓盯市"
    assert exit_info["is_open"]
    assert exit_info["exit_price"] == 11.7  # last close_adj


def test_cycle_exit_confirmation_open_above_uses_close():
    """启用确认模式时，即使 open_adj > take_price，也应以 close_adj 作为退出价"""
    prices = pd.DataFrame([
        {"trade_date": "20230104", "open_adj": 10.0, "high_adj": 10.0, "low_adj": 10.0, "close_adj": 10.0},
        {"trade_date": "20230105", "open_adj": 13.0, "high_adj": 14.0, "low_adj": 12.0, "close_adj": 12.5},
    ])
    params = _params(take_profit_pct=20, trade_end="20230105", use_sell_confirmation=True)
    exit_info = _find_cycle_exit(stock_prices=prices, buy_index=0, buy_price=10.0, params=params)

    assert exit_info["exit_reason"] == "止盈-收盘确认"
    assert exit_info["exit_date"] == "20230105"
    assert exit_info["exit_price"] == 12.5  # close_adj, not max(open=13, take_price=12)
    assert not exit_info["is_open"]


def _params(**overrides):
    values = {
        "buy_start": "20230104",
        "buy_end": "20230131",
        "trade_end": "20230131",
        "x_pct": 70,
        "observation_years": 3,
        "take_profit_pct": 20,
        "stop_loss_pct": None,
        "liquidity_amount_yuan": 0,
        "use_liquidity_filter": False,
        "use_quality_filter": False,
    }
    values.update(overrides)
    return CycleTradingParams(**values)


def _cycle_bundle(closes):
    dates = pd.bdate_range("2023-01-02", periods=len(closes))
    prices = []
    for date, close in zip(dates, closes):
        prices.append(
            {
                "ts_code": "000001.SZ",
                "trade_date": date.strftime("%Y%m%d"),
                "open": float(close),
                "high": float(close),
                "low": float(close),
                "close": float(close),
                "pre_close": float(close),
                "vol": 100000,
                "amount": 50000,
                "adj_factor": 1,
                "up_limit": float(close) * 1.1,
                "down_limit": float(close) * 0.9,
            }
        )
    stock_basic = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "name": "样本股份",
                "industry": "软件服务",
                "market": "主板",
                "list_date": "20000101",
                "list_status": "L",
            }
        ]
    )
    return DataBundle(
        prices=pd.DataFrame(prices),
        stock_basic=stock_basic,
        daily_basic=pd.DataFrame(),
        fina_indicator=pd.DataFrame(),
        income=pd.DataFrame(),
        balancesheet=pd.DataFrame(),
        cashflow=pd.DataFrame(),
    )


def _two_stock_cycle_bundle():
    first = _cycle_bundle([10, 20, 14, 17, 18])
    second_prices = first.prices.copy()
    second_prices["ts_code"] = "000002.SZ"
    second_prices[["open", "high", "low", "close", "pre_close", "up_limit", "down_limit"]] *= 2
    second_stock = first.stock_basic.copy()
    second_stock["ts_code"] = "000002.SZ"
    second_stock["name"] = "双倍样本"
    return DataBundle(
        prices=pd.concat([first.prices, second_prices], ignore_index=True),
        stock_basic=pd.concat([first.stock_basic, second_stock], ignore_index=True),
        daily_basic=pd.DataFrame(),
        fina_indicator=pd.DataFrame(),
        income=pd.DataFrame(),
        balancesheet=pd.DataFrame(),
        cashflow=pd.DataFrame(),
    )


def _no_quality_thresholds():
    from strategy_tool import QualityThresholds

    return QualityThresholds(require_financial_snapshot=False)
