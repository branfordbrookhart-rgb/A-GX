from __future__ import annotations

from strategy_tool.sync_progress import SyncEtaClock, estimate_remaining, progress_counts


def test_resume_eta_uses_active_download_work_only():
    event = {
        "total": 100,
        "completed": 20,
        "skipped_total": 15,
        "active_total": 85,
        "active_completed": 5,
    }

    counts = progress_counts(event)
    remaining = estimate_remaining(
        elapsed=50,
        completed=counts["active_completed"],
        total=counts["active_total"],
    )

    assert counts["completed"] == 20
    assert counts["active_completed"] == 5
    assert counts["active_total"] == 85
    assert remaining == 800


def test_pause_time_is_excluded_from_elapsed_time():
    clock = SyncEtaClock()

    assert clock.elapsed({"action": "fetching"}, now=100) == 0
    assert clock.elapsed({"action": "paused"}, now=110) == 10
    assert clock.elapsed({"action": "paused"}, now=130) == 10
    assert clock.elapsed({"action": "completed"}, now=150) == 10
    assert clock.elapsed({"action": "completed"}, now=160) == 20


def test_progress_counts_falls_back_to_skipped_keys():
    event = {
        "total": 10,
        "completed": 7,
        "skipped_prices": 4,
        "skipped_daily_basic": 1,
    }

    counts = progress_counts(event, ("skipped_prices", "skipped_daily_basic"))

    assert counts["skipped_total"] == 5
    assert counts["active_total"] == 5
    assert counts["active_completed"] == 2
    assert counts["active_remaining"] == 3
