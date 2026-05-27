import unittest

import pandas as pd

from strategy_tool import BacktestParams, CostModel, QualityThresholds, run_backtest, run_decomposition
from strategy_tool.backtest import _latest_records_by_signal, _prepare_price_frame
from strategy_tool.models import DataBundle


class BacktestRulesTest(unittest.TestCase):
    def test_sample_full_strategy_runs(self):
        bundle = _sample_bundle()
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230331",
            buy_start="20230403",
            buy_end="20230531",
            trade_end="20230630",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=None,
        )
        result = run_backtest(bundle, params)
        self.assertGreaterEqual(result.metrics["trade_count"], 1)
        self.assertIn("实际买入", result.funnel["stage"].tolist())
        self.assertFalse(result.trades.empty)

    def test_stop_loss_blank_keeps_position_open_until_trade_end(self):
        bundle = _single_stock_path([10, 20, 14, 13, 12, 11])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=100,
            stop_loss_pct=None,
            liquidity_amount_yuan=0,
        )
        result = run_backtest(bundle, params)
        self.assertEqual(result.trades.iloc[0]["exit_reason"], "未平仓盯市")
        self.assertTrue(bool(result.trades.iloc[0]["is_open"]))

    def test_ma_confirmation_disabled_keeps_original_buy_price(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=100,
            stop_loss_pct=None,
            liquidity_amount_yuan=0,
            buy_ma_window=None,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["buy_date"], "20230104")
        self.assertEqual(result.trades.iloc[0]["buy_price"], 14.0)

    def test_ma_confirmation_requires_price_touch_again_on_confirmation_day(self):
        bundle = _single_stock_path([10, 11, 12, 13, 20, 13, 16, 10, 10, 14, 18])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230106",
            buy_start="20230109",
            buy_end="20230113",
            trade_end="20230116",
            x_pct=70,
            take_profit_pct=100,
            stop_loss_pct=None,
            liquidity_amount_yuan=0,
            buy_ma_window=5,
        )

        result = run_backtest(bundle, params)

        trade = result.trades.iloc[0]
        self.assertEqual(trade["buy_date"], "20230113")
        self.assertEqual(trade["signal_date"], "20230113")
        self.assertEqual(trade["first_touch_date"], "20230109")
        self.assertEqual(trade["buy_price"], 14.0)
        self.assertLessEqual(trade["buy_price"], trade["trigger_price"])
        ma_row = result.funnel[result.funnel["stage"] == "均线过滤(收盘>MA)"].iloc[0]
        self.assertEqual(ma_row["count"], 1)

    def test_ma_confirmation_rejects_when_history_is_insufficient(self):
        bundle = _single_stock_path([20, 13, 16, 18])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230102",
            buy_start="20230103",
            buy_end="20230105",
            trade_end="20230105",
            x_pct=70,
            take_profit_pct=100,
            stop_loss_pct=None,
            liquidity_amount_yuan=0,
            buy_ma_window=5,
        )

        result = run_backtest(bundle, params)

        self.assertTrue(result.trades.empty)
        self.assertEqual(result.logs.iloc[0]["stage"], "均线过滤")
        self.assertEqual(result.logs.iloc[0]["reason"], "均线未站上")

    def test_ma_confirmation_rejects_when_not_crossed_inside_buy_window(self):
        bundle = _single_stock_path([10, 11, 12, 13, 20, 13, 13, 13, 18])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230106",
            buy_start="20230109",
            buy_end="20230111",
            trade_end="20230112",
            x_pct=70,
            take_profit_pct=100,
            stop_loss_pct=None,
            liquidity_amount_yuan=0,
            buy_ma_window=5,
        )

        result = run_backtest(bundle, params)

        self.assertTrue(result.trades.empty)
        ma_row = result.funnel[result.funnel["stage"] == "均线过滤(收盘>MA)"].iloc[0]
        self.assertEqual(ma_row["count"], 0)
        self.assertEqual(result.logs.iloc[0]["stage"], "均线过滤")

    def test_ma_confirmation_ignores_cross_after_buy_window(self):
        bundle = _single_stock_path([10, 11, 12, 13, 20, 13, 13, 13, 18])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230106",
            buy_start="20230109",
            buy_end="20230111",
            trade_end="20230112",
            x_pct=70,
            take_profit_pct=100,
            stop_loss_pct=None,
            liquidity_amount_yuan=0,
            buy_ma_window=5,
        )

        result = run_backtest(bundle, params)

        self.assertTrue(result.trades.empty)
        self.assertNotIn("20230112", result.signals["signal_date"].tolist())

    def test_stop_loss_sells_after_t_plus_one(self):
        bundle = _single_stock_path([10, 20, 14, 12, 11, 10])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=100,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )
        result = run_backtest(bundle, params)
        self.assertEqual(result.trades.iloc[0]["exit_reason"], "止损")
        self.assertEqual(result.trades.iloc[0]["exit_date"], "20230105")

    def test_take_profit_sells_after_t_plus_one(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )
        result = run_backtest(bundle, params)
        self.assertEqual(result.trades.iloc[0]["exit_reason"], "止盈")
        self.assertEqual(result.trades.iloc[0]["exit_date"], "20230105")

    def test_sell_confirmation_waits_after_take_price_until_confirmation(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
            use_sell_confirmation=True,
            sell_confirmation_ma_window=3,
            sell_confirmation_pullback_pct=10,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["exit_reason"], "未平仓盯市")
        self.assertEqual(result.trades.iloc[0]["exit_date"], "20230109")
        self.assertTrue(bool(result.trades.iloc[0]["is_open"]))

    def test_sell_confirmation_exits_when_close_falls_below_ma_after_take_price(self):
        bundle = _single_stock_path([20, 20, 14, 17, 16.2, 19])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
            use_sell_confirmation=True,
            sell_confirmation_ma_window=5,
            sell_confirmation_pullback_pct=10,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["exit_reason"], "止盈确认-跌破均线")
        self.assertEqual(result.trades.iloc[0]["exit_date"], "20230106")
        self.assertAlmostEqual(result.trades.iloc[0]["exit_price"], 16.2)

    def test_sell_confirmation_exits_when_close_falls_below_pullback_line(self):
        bundle = _single_stock_path([10, 20, 14, 17, 15.0, 19])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
            use_sell_confirmation=True,
            sell_confirmation_ma_window=10,
            sell_confirmation_pullback_pct=10,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["exit_reason"], "止盈确认-回落")
        self.assertEqual(result.trades.iloc[0]["exit_date"], "20230106")
        self.assertAlmostEqual(result.trades.iloc[0]["exit_price"], 15.0)

    def test_sell_confirmation_records_both_confirmation_reasons(self):
        bundle = _single_stock_path([20, 20, 14, 17, 14, 19])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
            use_sell_confirmation=True,
            sell_confirmation_ma_window=5,
            sell_confirmation_pullback_pct=10,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["exit_reason"], "止盈确认-跌破均线及回落")
        self.assertEqual(result.trades.iloc[0]["exit_date"], "20230106")
        self.assertAlmostEqual(result.trades.iloc[0]["exit_price"], 14.0)

    def test_stop_loss_still_wins_over_sell_confirmation(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        hit_day = bundle.prices["trade_date"] == "20230105"
        bundle.prices.loc[hit_day, "open"] = 14
        bundle.prices.loc[hit_day, "high"] = 20
        bundle.prices.loc[hit_day, "low"] = 12
        bundle.prices.loc[hit_day, "close"] = 14
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
            use_sell_confirmation=True,
            sell_confirmation_ma_window=3,
            sell_confirmation_pullback_pct=10,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["exit_reason"], "止损")
        self.assertEqual(result.trades.iloc[0]["exit_date"], "20230105")
        self.assertEqual(result.trades.iloc[0]["exit_price"], 12.6)

    def test_stop_loss_wins_when_stop_and_take_profit_hit_same_day(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        hit_day = bundle.prices["trade_date"] == "20230105"
        bundle.prices.loc[hit_day, "open"] = 14
        bundle.prices.loc[hit_day, "high"] = 20
        bundle.prices.loc[hit_day, "low"] = 12
        bundle.prices.loc[hit_day, "close"] = 16
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["exit_reason"], "止损")
        self.assertEqual(result.trades.iloc[0]["exit_date"], "20230105")
        self.assertEqual(result.trades.iloc[0]["exit_price"], 12.6)

    def test_missing_t_plus_one_data_marks_to_last_available_price(self):
        bundle = _single_stock_path([10, 20, 14])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["exit_reason"], "缺少T+1数据盯市")
        self.assertEqual(result.trades.iloc[0]["exit_date"], "20230104")
        self.assertTrue(bool(result.trades.iloc[0]["is_open"]))

    def test_financial_future_data_is_not_used(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        bundle.fina_indicator = pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "ann_date": "20230110",
                    "end_date": "20221231",
                    "roe": 20,
                    "revenue_yoy": 30,
                    "profit_yoy": 30,
                    "debt_to_assets": 20,
                    "ocf_to_profit": 1,
                }
            ]
        )
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )
        result = run_backtest(bundle, params)
        self.assertTrue(result.trades.empty)
        self.assertIn("财务数据", result.logs["stage"].tolist())

    def test_latest_records_by_signal_batches_mixed_codes_and_dates(self):
        source = pd.DataFrame(
            [
                {"ts_code": "000002.SZ", "ann_date": "20230101", "roe": 8},
                {"ts_code": "000001.SZ", "ann_date": "20230101", "roe": 10},
                {"ts_code": "000001.SZ", "ann_date": "20230105", "roe": 15},
                {"ts_code": "000002.SZ", "ann_date": "20230110", "roe": 18},
                {"ts_code": "000003.SZ", "ann_date": "20230101", "roe": 99},
            ]
        )
        signals = pd.DataFrame(
            [
                {"ts_code": "000001.SZ", "signal_date": "20230104"},
                {"ts_code": "000002.SZ", "signal_date": "20230104"},
                {"ts_code": "000001.SZ", "signal_date": "20230106"},
                {"ts_code": "000004.SZ", "signal_date": "20230106"},
            ]
        )

        result = _latest_records_by_signal(source, signals, "ann_date", "fin_")

        self.assertEqual(result["fin_roe"].tolist()[:3], [10, 8, 15])
        self.assertTrue(pd.isna(result.loc[3, "fin_roe"]))

    def test_sequential_quality_filter_logs_first_failure_only(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        bundle.fina_indicator = pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "ann_date": "20230103",
                    "end_date": "20221231",
                    "roe": 1,
                    "revenue_yoy": -80,
                    "profit_yoy": -90,
                    "debt_to_assets": 95,
                    "ocf_to_profit": -2,
                }
            ]
        )
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )

        result = run_backtest(bundle, params)

        self.assertTrue(result.trades.empty)
        self.assertEqual(len(result.logs), 1)
        self.assertEqual(result.logs.iloc[0]["stage"], "ROE")

    def test_disabled_roe_filter_does_not_reject_low_roe(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        bundle.fina_indicator.loc[0, "roe"] = 1
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )

        enabled_result = run_backtest(bundle, params)
        disabled_result = run_backtest(
            bundle,
            params,
            thresholds=QualityThresholds(use_min_roe=False),
        )

        self.assertTrue(enabled_result.trades.empty)
        self.assertEqual(enabled_result.logs.iloc[0]["stage"], "ROE")
        self.assertFalse(disabled_result.trades.empty)
        self.assertNotIn("ROE", disabled_result.logs["stage"].tolist())

    def test_disabled_financial_snapshot_requirement_allows_missing_financials(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        bundle.fina_indicator = pd.DataFrame()
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )

        result = run_backtest(
            bundle,
            params,
            thresholds=QualityThresholds(require_financial_snapshot=False),
        )

        self.assertFalse(result.trades.empty)
        self.assertNotIn("财务数据", result.logs["stage"].tolist())

    def test_stage_columns_stay_monotonic_after_early_failure(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        bundle.fina_indicator = pd.DataFrame()
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )

        result = run_backtest(bundle, params)
        signal = result.signals.iloc[0]

        self.assertEqual(signal["first_failure_stage"], "财务数据")
        self.assertFalse(bool(signal["stage_financial_pass"]))
        for column in [
            "stage_roe_pass",
            "stage_revenue_pass",
            "stage_profit_pass",
            "stage_ocf_pass",
            "stage_debt_pass",
            "stage_loss_pass",
        ]:
            self.assertFalse(bool(signal[column]))
        self.assertFalse(bool(signal["quality_pass"]))
        self.assertNotIn("ROE", result.logs["stage"].tolist())

    def test_loss_company_filter_uses_parent_net_profit_first(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        bundle.income = pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "ann_date": "20230103",
                    "end_date": "20221231",
                    "n_income_attr_p": -100.0,
                }
            ]
        )
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )

        result = run_backtest(bundle, params)

        self.assertTrue(result.trades.empty)
        self.assertEqual(result.logs.iloc[0]["stage"], "亏损公司")
        self.assertEqual(result.signals.iloc[0]["loss_filter_source"], "归母净利润")

    def test_loss_company_filter_falls_back_to_eps(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        bundle.fina_indicator["eps"] = -0.1
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )

        result = run_backtest(bundle, params)

        self.assertTrue(result.trades.empty)
        self.assertEqual(result.logs.iloc[0]["stage"], "亏损公司")
        self.assertEqual(result.signals.iloc[0]["loss_filter_source"], "EPS兜底")

    def test_disabled_loss_company_filter_allows_negative_profit(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        bundle.income = pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "ann_date": "20230103",
                    "end_date": "20221231",
                    "n_income_attr_p": -100.0,
                }
            ]
        )
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )

        result = run_backtest(
            bundle,
            params,
            thresholds=QualityThresholds(exclude_loss_companies=False),
        )

        self.assertFalse(result.trades.empty)
        self.assertNotIn("亏损公司", result.logs["stage"].tolist())

    def test_backtest_progress_reports_stages(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )
        events = []

        run_backtest(bundle, params, progress=events.append)

        labels = [event["phase_label"] for event in events]
        self.assertIn("股价回撤触发", labels)
        self.assertIn("交易模拟", labels)
        self.assertIn("结果汇总", labels)

    def test_basic_universe_rejections_are_logged(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18, 19])
        bundle.stock_basic = pd.concat(
            [
                bundle.stock_basic,
                pd.DataFrame(
                    [
                        {
                            "ts_code": "000002.SZ",
                            "name": "无行情股份",
                            "industry": "软件服务",
                            "market": "主板",
                            "list_date": "20000101",
                            "list_status": "L",
                        },
                        {
                            "ts_code": "000003.BJ",
                            "name": "北交股份",
                            "industry": "软件服务",
                            "market": "北交所",
                            "list_date": "20000101",
                            "list_status": "L",
                        },
                        {
                            "ts_code": "000004.SZ",
                            "name": "*ST样本",
                            "industry": "软件服务",
                            "market": "主板",
                            "list_date": "20000101",
                            "list_status": "L",
                        },
                        {
                            "ts_code": "000005.SZ",
                            "name": "新股样本",
                            "industry": "软件服务",
                            "market": "主板",
                            "list_date": "20230101",
                            "list_status": "L",
                        },
                        {
                            "ts_code": "000006.SZ",
                            "name": "未来上市样本",
                            "industry": "软件服务",
                            "market": "主板",
                            "list_date": "20260515",
                            "list_status": "L",
                        },
                    ]
                ),
            ],
            ignore_index=True,
        )
        extra_prices = []
        for code in ["000003.BJ", "000004.SZ", "000005.SZ"]:
            stock_prices = bundle.prices.copy()
            stock_prices["ts_code"] = code
            extra_prices.append(stock_prices)
        bundle.prices = pd.concat([bundle.prices, *extra_prices], ignore_index=True)
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230109",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=10,
            liquidity_amount_yuan=0,
        )

        result = run_backtest(bundle, params)

        basic_logs = result.logs[result.logs["stage"] == "基础股票池"]
        reasons = dict(zip(basic_logs["ts_code"], basic_logs["reason"]))
        self.assertEqual(reasons["000002.SZ"], "本地行情数据缺失")
        self.assertEqual(reasons["000003.BJ"], "北交所股票已排除")
        self.assertEqual(reasons["000006.SZ"], "本地行情数据缺失")
        qualification_logs = result.logs[result.logs["stage"] == "上市资格"]
        qualification_reasons = dict(zip(qualification_logs["ts_code"], qualification_logs["reason"]))
        self.assertEqual(qualification_reasons["000004.SZ"], "买入期内仅处于 ST、*ST 或退市名称状态")
        self.assertEqual(qualification_reasons["000005.SZ"], "买入期结束前上市未满 250 天")

    def test_stock_becomes_eligible_during_buy_window_and_later_touch_can_trade(self):
        bundle = _single_stock_path([20, 20, 14, 14, 18])
        bundle.stock_basic.loc[0, "list_date"] = "20230102"
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230105",
            trade_end="20230106",
            min_listing_days=3,
            x_pct=70,
            take_profit_pct=100,
            stop_loss_pct=None,
            liquidity_amount_yuan=0,
            use_liquidity_filter=False,
            use_quality_filter=False,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["buy_date"], "20230105")
        self.assertEqual(result.trades.iloc[0]["listing_eligible_date"], "20230105")
        self.assertIn("买入期内可参与(上市满250天)", result.funnel["stage"].tolist())

    def test_historical_name_is_used_for_st_qualification_on_signal_date(self):
        bundle = _single_stock_path([10, 20, 14, 17, 18])
        bundle.stock_basic.loc[0, "name"] = "*ST当前名称"
        bundle.namechange = pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "name": "历史正常名称",
                    "start_date": "20200101",
                    "end_date": "20230131",
                }
            ]
        )
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230103",
            buy_start="20230104",
            buy_end="20230104",
            trade_end="20230106",
            x_pct=70,
            take_profit_pct=100,
            liquidity_amount_yuan=0,
            use_liquidity_filter=False,
            use_quality_filter=False,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["historical_name"], "历史正常名称")
        self.assertEqual(result.trades.iloc[0]["status_check_date"], "20230104")

    def test_decomposition_has_four_layers(self):
        bundle = _sample_bundle()
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230331",
            buy_start="20230403",
            buy_end="20230531",
            trade_end="20230630",
            x_pct=70,
            take_profit_pct=20,
            stop_loss_pct=None,
        )
        result = run_decomposition(bundle, params)
        self.assertEqual(set(result.keys()), {"price", "liquidity", "quality", "full"})

    def test_tushare_qfq_uses_trade_end_adj_factor_not_database_latest_anchor(self):
        prices = pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "trade_date": "20230102",
                    "open": 100.0,
                    "high": 100.0,
                    "low": 100.0,
                    "close": 100.0,
                    "pre_close": 100.0,
                    "amount": 10000.0,
                    "adj_factor": 2.0,
                    "latest_adj_factor": 4.0,
                    "up_limit": 110.0,
                    "down_limit": 90.0,
                },
                {
                    "ts_code": "000001.SZ",
                    "trade_date": "20230103",
                    "open": 70.0,
                    "high": 70.0,
                    "low": 70.0,
                    "close": 70.0,
                    "pre_close": 100.0,
                    "amount": 10000.0,
                    "adj_factor": 2.0,
                    "latest_adj_factor": 4.0,
                    "up_limit": 77.0,
                    "down_limit": 60.0,
                },
                {
                    "ts_code": "000001.SZ",
                    "trade_date": "20230104",
                    "open": 80.0,
                    "high": 80.0,
                    "low": 80.0,
                    "close": 80.0,
                    "pre_close": 70.0,
                    "amount": 10000.0,
                    "adj_factor": 2.0,
                    "latest_adj_factor": 4.0,
                    "up_limit": 88.0,
                    "down_limit": 72.0,
                },
            ]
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
        bundle = DataBundle(
            prices=prices,
            stock_basic=stock_basic,
            daily_basic=pd.DataFrame(),
            fina_indicator=pd.DataFrame(),
            income=pd.DataFrame(),
            balancesheet=pd.DataFrame(),
            cashflow=pd.DataFrame(),
        )
        params = BacktestParams(
            observation_start="20230102",
            observation_end="20230102",
            buy_start="20230103",
            buy_end="20230103",
            trade_end="20230104",
            x_pct=70,
            take_profit_pct=100,
            stop_loss_pct=None,
            liquidity_amount_yuan=0,
            use_liquidity_filter=False,
            use_quality_filter=False,
        )

        result = run_backtest(bundle, params)

        self.assertEqual(result.trades.iloc[0]["observation_high"], 100.0)
        self.assertEqual(result.trades.iloc[0]["buy_price"], 70.0)

    def test_tushare_qfq_uses_adj_factor_ratio(self):
        prices = pd.DataFrame(
            [
                {
                    "ts_code": "688399.SH",
                    "trade_date": "20200713",
                    "open": 448.0,
                    "high": 476.76,
                    "low": 415.57,
                    "close": 469.0,
                    "pre_close": 414.5,
                    "amount": 1.0,
                    "adj_factor": 1.007,
                },
                {
                    "ts_code": "688399.SH",
                    "trade_date": "20201231",
                    "open": 190.2,
                    "high": 197.0,
                    "low": 188.5,
                    "close": 192.34,
                    "pre_close": 190.82,
                    "amount": 1.0,
                    "adj_factor": 1.0129,
                },
            ]
        )
        params = BacktestParams(
            observation_start="20190101",
            observation_end="20210101",
            buy_start="20210104",
            buy_end="20210104",
            trade_end="20210104",
        )

        prepared = _prepare_price_frame(prices, params)

        row = prepared[prepared["trade_date"] == "20200713"].iloc[0]
        self.assertAlmostEqual(row["close_adj"], 466.2681, places=4)


def _single_stock_path(closes):
    dates = pd.bdate_range("2023-01-02", periods=len(closes))
    prices = []
    for date, close in zip(dates, closes):
        prices.append(
            {
                "ts_code": "000001.SZ",
                "trade_date": date.strftime("%Y%m%d"),
                "open": close,
                "high": close * 1.01,
                "low": close * 0.99,
                "close": close,
                "pre_close": close,
                "vol": 100000,
                "amount": 50000,
                "adj_factor": 1,
                "up_limit": close * 1.1,
                "down_limit": close * 0.9,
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
    fina = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "ann_date": "20230103",
                "end_date": "20221231",
                "roe": 12,
                "revenue_yoy": 20,
                "profit_yoy": 20,
                "debt_to_assets": 30,
                "ocf_to_profit": 0.8,
                "grossprofit_margin": 40,
                "netprofit_margin": 15,
            }
        ]
    )
    daily_basic = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": "20230103",
                "pe_ttm": 20,
                "pb": 2,
                "total_mv": 100,
            }
        ]
    )
    return DataBundle(
        prices=pd.DataFrame(prices),
        stock_basic=stock_basic,
        daily_basic=daily_basic,
        fina_indicator=fina,
        income=pd.DataFrame(),
        balancesheet=pd.DataFrame(),
        cashflow=pd.DataFrame(),
    )


def _sample_bundle():
    dates = pd.bdate_range("2023-01-02", "2023-06-30")
    prices = pd.concat(
        [
            _price_path("000001.SZ", dates, start=10, peak=20, trough=13.5, finish=17),
            _price_path("000002.SZ", dates, start=8, peak=16, trough=11.2, finish=9),
            _price_path("688001.SH", dates, start=30, peak=60, trough=40, finish=72),
        ],
        ignore_index=True,
    )
    stock_basic = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "symbol": "000001",
                "name": "样例银行",
                "industry": "银行",
                "market": "主板",
                "list_date": "19910403",
                "list_status": "L",
            },
            {
                "ts_code": "000002.SZ",
                "symbol": "000002",
                "name": "样例地产",
                "industry": "房地产",
                "market": "主板",
                "list_date": "19910129",
                "list_status": "L",
            },
            {
                "ts_code": "688001.SH",
                "symbol": "688001",
                "name": "样例科技",
                "industry": "软件服务",
                "market": "科创板",
                "list_date": "20190722",
                "list_status": "L",
            },
        ]
    )
    daily_basic = pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "trade_date": "20230331", "pe_ttm": 6, "pb": 0.7, "total_mv": 1000},
            {"ts_code": "000002.SZ", "trade_date": "20230331", "pe_ttm": 30, "pb": 2.5, "total_mv": 500},
            {"ts_code": "688001.SH", "trade_date": "20230331", "pe_ttm": 45, "pb": 4.0, "total_mv": 800},
        ]
    )
    fina_indicator = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "ann_date": "20230325",
                "end_date": "20221231",
                "roe": 12,
                "revenue_yoy": 8,
                "profit_yoy": 10,
                "debt_to_assets": 92,
                "ocf_to_profit": 0.8,
                "grossprofit_margin": 40,
                "netprofit_margin": 25,
            },
            {
                "ts_code": "000002.SZ",
                "ann_date": "20230325",
                "end_date": "20221231",
                "roe": 2,
                "revenue_yoy": -35,
                "profit_yoy": -80,
                "debt_to_assets": 88,
                "ocf_to_profit": -1,
                "grossprofit_margin": 10,
                "netprofit_margin": 2,
            },
            {
                "ts_code": "688001.SH",
                "ann_date": "20230325",
                "end_date": "20221231",
                "roe": 18,
                "revenue_yoy": 35,
                "profit_yoy": 42,
                "debt_to_assets": 25,
                "ocf_to_profit": 0.6,
                "grossprofit_margin": 55,
                "netprofit_margin": 21,
            },
        ]
    )
    return DataBundle(
        prices=prices,
        stock_basic=stock_basic,
        daily_basic=daily_basic,
        fina_indicator=fina_indicator,
        income=pd.DataFrame(),
        balancesheet=pd.DataFrame(),
        cashflow=pd.DataFrame(),
    )


def _price_path(
    ts_code: str,
    dates: pd.DatetimeIndex,
    start: float,
    peak: float,
    trough: float,
    finish: float,
) -> pd.DataFrame:
    values = []
    n = len(dates)
    for idx, day in enumerate(dates):
        if idx < n * 0.35:
            t = idx / (n * 0.35)
            close = start + (peak - start) * t
        elif idx < n * 0.62:
            t = (idx - n * 0.35) / (n * 0.27)
            close = peak + (trough - peak) * t
        else:
            t = (idx - n * 0.62) / (n * 0.38)
            close = trough + (finish - trough) * t
        open_price = close * 1.005
        values.append(
            {
                "ts_code": ts_code,
                "trade_date": day.strftime("%Y%m%d"),
                "open": round(open_price, 2),
                "high": round(max(open_price, close) * 1.02, 2),
                "low": round(min(open_price, close) * 0.98, 2),
                "close": round(close, 2),
                "pre_close": round(close * 0.99, 2),
                "change": 0,
                "pct_chg": 0,
                "vol": 1000000,
                "amount": 80_000,
                "adj_factor": 1.0,
                "up_limit": round(close * 1.10, 2),
                "down_limit": round(close * 0.90, 2),
            }
        )
    return pd.DataFrame(values)


if __name__ == "__main__":
    unittest.main()
