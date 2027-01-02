"""Scheduler idle mode: slow down without client, wake on the first request."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from glances.scheduler import AsyncScheduler


class _Config:
    def __init__(self, **glob):
        self.glob = glob

    def get(self, section, key, default=None):
        return self.glob.get(key, default) if section == "global" else default


def _scheduler(**glob):
    return AsyncScheduler(store=None, config=_Config(**glob))


def test_disabled_by_default():
    sch = _scheduler()
    sch._last_activity -= 1000
    assert not sch._is_idle()


def test_idle_after_delay_and_touch_resets():
    sch = _scheduler()
    sch.enable_idle_mode()
    assert not sch._is_idle()
    sch._last_activity = time.monotonic() - 1000
    assert sch._is_idle()
    sch.touch()
    assert not sch._is_idle()


def test_factor_one_disables():
    sch = _scheduler(idle_refresh_factor=1)
    sch.enable_idle_mode()
    sch._last_activity = time.monotonic() - 1000
    assert not sch._is_idle()


def test_touch_wakes_idle_sleep():
    async def run():
        sch = _scheduler(idle_refresh_factor=100)
        sch.enable_idle_mode()
        sch._last_activity = time.monotonic() - 1000
        sleeper = asyncio.create_task(sch._sleep(1.0))  # idle: would sleep 100 s
        await asyncio.sleep(0.05)
        assert not sleeper.done()
        sch.touch()
        await asyncio.wait_for(sleeper, 1.0)

    asyncio.run(run())


def test_requests_touch_but_probes_do_not():
    from fastapi.testclient import TestClient

    from glances.config import GlancesConfig
    from glances.stats_store import StatsStore
    from glances.webserver import build_app

    app = build_app(config=GlancesConfig(), store=StatsStore())
    hits = []
    app.state.on_activity = lambda: hits.append(1)
    client = TestClient(app)
    client.get("/status")
    client.get("/healthz")
    assert hits == []
    client.get("/api/5/pluginslist")
    assert hits == [1]


@pytest.mark.parametrize("during_resume", [False, True])
async def test_resume_before_queued_idle_hook_starts(monkeypatch, during_resume):
    scheduler = _scheduler()
    events = []
    plugin = SimpleNamespace(
        plugin_name="queued",
        on_idle=lambda: events.append("idle"),
        on_resume=lambda: events.append("resume"),
    )
    scheduler.register(plugin, refresh_time=1.0)
    scheduler.enable_idle_mode()
    scheduler._last_activity = time.monotonic() - 1000

    async def resume_then_run(func, *args, **kwargs):
        # Client activity arrives while the hook is queued for a worker.
        if during_resume:
            # Another plugin is still resuming when the worker gets its turn.
            later = SimpleNamespace(plugin_name="later", on_resume=lambda: func(*args, **kwargs))
            scheduler.register(later, refresh_time=1.0)
        scheduler.touch()
        if not during_resume:
            func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", resume_then_run)
    await scheduler._sleep(0.1)
    assert events == ["resume"]
