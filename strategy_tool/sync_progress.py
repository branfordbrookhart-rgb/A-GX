from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Any, Iterable, Mapping


@dataclass
class SyncEtaClock:
    started_at: float | None = None
    paused_started_at: float | None = None
    paused_seconds: float = 0.0

    def elapsed(self, event: Mapping[str, Any], now: float | None = None) -> float:
        now = monotonic() if now is None else now
        if self.started_at is None:
            self.started_at = now

        if event.get("action") == "paused":
            if self.paused_started_at is None:
                self.paused_started_at = now
        elif self.paused_started_at is not None:
            self.paused_seconds += now - self.paused_started_at
            self.paused_started_at = None

        current_pause = 0.0
        if self.paused_started_at is not None:
            current_pause = now - self.paused_started_at
        return max(0.0, now - self.started_at - self.paused_seconds - current_pause)


def progress_counts(
    event: Mapping[str, Any],
    skipped_keys: Iterable[str] = (),
) -> dict[str, int]:
    total = _to_int(event.get("total"))
    completed = _to_int(event.get("completed"))
    skipped_total = event.get("skipped_total")
    if skipped_total is None:
        skipped_total = sum(_to_int(event.get(key)) for key in skipped_keys)
    skipped_total = _to_int(skipped_total)

    active_total = event.get("active_total")
    if active_total is None:
        active_total = max(0, total - skipped_total)
    active_total = _to_int(active_total)

    active_completed = event.get("active_completed")
    if active_completed is None:
        active_completed = max(0, completed - skipped_total)
    active_completed = min(_to_int(active_completed), active_total)

    active_remaining = event.get("active_remaining")
    if active_remaining is None:
        active_remaining = max(0, active_total - active_completed)
    active_remaining = _to_int(active_remaining)

    return {
        "total": total,
        "completed": completed,
        "skipped_total": skipped_total,
        "active_total": active_total,
        "active_completed": active_completed,
        "active_remaining": active_remaining,
    }


def estimate_remaining(elapsed: float, completed: int, total: int) -> float | None:
    if total <= 0:
        return 0.0
    if completed <= 0:
        return None
    if completed >= total:
        return 0.0
    return elapsed / completed * (total - completed)


def _to_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
