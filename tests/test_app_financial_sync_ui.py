from __future__ import annotations

from pathlib import Path


APP_SOURCE = Path(__file__).resolve().parents[1] / "app.py"


def test_app_routes_core_financial_button_to_disclosure_incremental_sync():
    source = APP_SOURCE.read_text(encoding="utf-8")

    assert "按披露日期增量同步核心财务" in source
    assert "sync_financial_incremental" in source
    assert 'tables=("fina_indicator", "income")' not in source
    assert "历史财务全量补齐" in source or "全市场财务补全" in source


def test_only_historical_financial_backfill_uses_full_market_path():
    source = APP_SOURCE.read_text(encoding="utf-8")

    assert 'button("历史财务全量补齐"' in source
    assert 'button("全市场扩展财务补全"' not in source
    assert 'label="历史财务全量补齐"' in source


def test_app_warns_full_market_financial_backfill_is_long_running():
    source = APP_SOURCE.read_text(encoding="utf-8")

    assert "全市场股票逐个下载财务表" in source
    assert "不适合每日模拟盘更新" in source


def test_app_renders_disclosure_date_debug_output():
    source = APP_SOURCE.read_text(encoding="utf-8")

    assert "_render_financial_disclosure_debug" in source
    assert "查询天数" in source
    assert "总请求次数" in source
    assert "实际命中记录数" in source
    assert "actual_date 查询命中" in source
    assert "ann_date 查询命中" in source
    assert "前20条披露记录" in source
    assert "最终任务数" in source


def test_app_warns_long_disclosure_date_ranges_are_slow():
    source = APP_SOURCE.read_text(encoding="utf-8")

    assert "本次 disclosure_date 查询区间较长" in source
    assert "天数 × 2" in source
    assert "慢速顺序执行" in source
