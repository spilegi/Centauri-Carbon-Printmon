"""Unscheduled AI tick rate limiting.

Regression: a persistently frozen camera (idle/static scene) or a run of
failing assessments (latest_ai never populates) used to spawn an AI request
on every CV / candidate tick, permanently saturating the AI queue — the
"AI request queue full (backpressure)" spam seen with slow models.
"""
import time
from types import SimpleNamespace

from app.monitoring.engine import PrinterWorker


def _make_worker(db):
    async def _empty_cfg():
        return {}

    record = SimpleNamespace(
        id="p1", name="t", ip="127.0.0.1", port=3030,
        settings={}, attributes={}, created_at=0.0,
    )
    return PrinterWorker(record, None, db, _empty_cfg, _empty_cfg,
                         object(), None, None, None, None)


async def test_ai_cooldown_blocks_rapid_fire(db):
    w = _make_worker(db)
    assert w._ai_cooldown_ok(60.0) is True    # first tick: allowed
    assert w._ai_cooldown_ok(60.0) is False   # inside the window: suppressed
    assert w._ai_cooldown_ok(60.0) is False   # still suppressed, window not reset
    w._last_ai_tick_at -= 61.0                # simulate the window elapsing
    assert w._ai_cooldown_ok(60.0) is True    # allowed again


async def test_scheduled_tick_refreshes_cooldown(db):
    """The monitor loop stamps _last_ai_tick_at when it fires a scheduled
    tick, so an event-driven tick right afterwards stays suppressed."""
    w = _make_worker(db)
    w._last_ai_tick_at = time.time()  # what _run() does for scheduled ticks
    assert w._ai_cooldown_ok(60.0) is False