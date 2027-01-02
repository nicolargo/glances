#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Suspend container stats streams on web server idle and reopen on activity (#4062)."""

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from glances.config import GlancesConfig
from glances.plugins.containers.engines.docker import DockerEngineMonitor, DockerStatsFetcher
from glances.plugins.containers.engines.lxd import LxdEngineMonitor
from glances.plugins.containers.engines.podman import PodmanEngineMonitor
from glances.plugins.containers.model import PluginModel
from glances.scheduler import AsyncScheduler
from glances.stats_store import StatsStore
from glances.webserver import build_app


class _CloseableStream:
    """Blocking-style iterable exposing close() like a streaming HTTP response."""

    def __init__(self, sample):
        self._sample = sample
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self.closed:
            raise StopIteration
        return self._sample

    def close(self):
        self.closed = True


def _make_docker_container(cid: str, name: str, streams_created: list):
    sample = {
        "read": "2026-12-30T00:00:00+00:00",
        "cpu_stats": {
            "system_cpu_usage": 200,
            "cpu_usage": {"total_usage": 100, "percpu_usage": [100]},
            "online_cpus": 1,
        },
        "precpu_stats": {
            "system_cpu_usage": 100,
            "cpu_usage": {"total_usage": 50, "percpu_usage": [50]},
            "online_cpus": 1,
        },
        "memory_stats": {"usage": 1024, "limit": 4096},
    }

    def stats(decode=True):
        stream = _CloseableStream(sample)
        streams_created.append((cid, stream))
        return stream

    return SimpleNamespace(
        id=cid,
        name=name,
        attrs={
            "Created": "2026-12-30T00:00:00Z",
            "State": {"Status": "running", "StartedAt": "2026-12-30T00:00:00Z"},
            "Config": {"Entrypoint": ["app"], "Cmd": []},
            "HostConfig": {},
        },
        image=SimpleNamespace(tags=["demo:latest"]),
        ports={},
        stats=stats,
        reload=lambda: None,
    )


def _make_plugin_with_docker(suspend_on_idle: bool, containers_ref: list, streams_created: list):
    cfg = GlancesConfig()
    cfg._merged.setdefault("containers", {})["suspend_on_idle"] = suspend_on_idle
    store = StatsStore()
    plugin = PluginModel.__new__(PluginModel)
    super(PluginModel, plugin).__init__(store, cfg)
    plugin._disable_stats = []
    plugin._max_name_size = 20
    plugin._max_display = 0
    plugin._suspend_on_idle = suspend_on_idle
    plugin._suspended = False
    plugin._state_lock = threading.Lock()
    plugin._monitor_lock = threading.Lock()

    monitor = DockerEngineMonitor.__new__(DockerEngineMonitor)
    monitor.disable = False
    monitor.display_error = True
    monitor.ext_name = "containers (Docker)"
    monitor.url = None
    monitor.engine_url = None
    monitor.stats_fetchers = {}
    monitor.image_cache = {}
    monitor.client = SimpleNamespace(
        containers=SimpleNamespace(list=lambda all=False, sparse=True: list(containers_ref)),
    )
    plugin.monitors = [monitor]
    return plugin, monitor


def test_default_config_does_not_suspend_on_idle():
    streams_created = []
    c1 = _make_docker_container("aaa111111111", "web", streams_created)
    plugin, monitor = _make_plugin_with_docker(False, [c1], streams_created)
    try:
        asyncio.run(plugin.update())
        assert "aaa111111111" in monitor.stats_fetchers
        assert len(streams_created) == 1

        plugin.on_idle()
        assert "aaa111111111" in monitor.stats_fetchers
        assert not monitor.stats_fetchers["aaa111111111"]._streamer.stopped()
    finally:
        plugin.stop()


def test_suspend_on_idle_closes_streams_and_reopens_with_rediscovery():
    pytest.importorskip("docker")
    pytest.importorskip("dateutil")
    streams_created = []
    c1 = _make_docker_container("aaa111111111", "web", streams_created)
    c2 = _make_docker_container("bbb222222222", "worker", streams_created)
    active = [c1]
    plugin, monitor = _make_plugin_with_docker(True, active, streams_created)
    try:
        # Initial active update opens a stream for c1.
        asyncio.run(plugin.update())
        assert set(monitor.stats_fetchers) == {"aaa111111111"}
        first_fetcher = monitor.stats_fetchers["aaa111111111"]
        first_stream = streams_created[0][1]

        # Entering idle stops and clears streams and closes the iterable.
        plugin.on_idle()
        assert monitor.stats_fetchers == {}
        assert first_fetcher._streamer.stopped()
        assert first_stream.closed

        # While suspended, periodic idle updates do not reopen streams.
        asyncio.run(plugin.update())
        assert monitor.stats_fetchers == {}
        assert len(streams_created) == 1

        # During idle, c1 stops and c2 starts.
        active[:] = [c2]

        # Resuming re-enables updates, rediscovers c2, and drops c1.
        plugin.on_resume()
        asyncio.run(plugin.update())
        assert set(monitor.stats_fetchers) == {"bbb222222222"}
        assert len(streams_created) == 2
        assert [row["name"] for row in plugin.get_export()] == ["worker"]
    finally:
        plugin.stop()


def test_resume_while_on_idle_waits_for_lock_keeps_streams_open():
    streams_created = []
    c1 = _make_docker_container("aaa111111111", "web", streams_created)
    plugin, monitor = _make_plugin_with_docker(True, [c1], streams_created)
    try:
        asyncio.run(plugin.update())
        assert set(monitor.stats_fetchers) == {"aaa111111111"}

        # Hold _monitor_lock as if an update is in flight when on_idle starts,
        # then resume before on_idle acquires _monitor_lock.
        with plugin._monitor_lock:
            idle_thread = threading.Thread(target=plugin.on_idle)
            idle_thread.start()
            # Wait until on_idle marks _suspended before calling on_resume.
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                with plugin._state_lock:
                    if plugin._suspended:
                        break
                time.sleep(0.005)
            plugin.on_resume()
        idle_thread.join(timeout=2.0)

        assert not plugin._suspended
        assert set(monitor.stats_fetchers) == {"aaa111111111"}
        assert not monitor.stats_fetchers["aaa111111111"]._streamer.stopped()
    finally:
        plugin.stop()


def test_scheduler_notifies_idle_once_and_probes_do_not_wake():
    async def run():
        cfg = GlancesConfig()
        cfg._merged.setdefault("global", {})["idle_refresh_factor"] = 100
        store = StatsStore()
        events = []

        plugin = SimpleNamespace(
            plugin_name="dummy",
            SCHEDULE_AT_GLOBAL_REFRESH=False,
            DEFAULT_REFRESH_TIME=None,
            update=MagicMock(side_effect=lambda: asyncio.sleep(0)),
            stop=MagicMock(),
            on_idle=lambda: events.append("idle"),
            on_resume=lambda: events.append("resume"),
        )
        sch = AsyncScheduler(store=store, config=cfg)
        sch.register(plugin, refresh_time=1.0)
        sch.enable_idle_mode()
        sch._last_activity = time.monotonic() - 1000

        sleeper = asyncio.create_task(sch._sleep(1.0))
        await asyncio.sleep(0.05)
        assert events == ["idle"]

        # Calling _sleep again while still idle must not duplicate on_idle.
        sleeper2 = asyncio.create_task(sch._sleep(1.0))
        await asyncio.sleep(0.05)
        assert events == ["idle"]

        # Health probes via FastAPI must not wake the scheduler.
        app = build_app(config=cfg, store=store)
        app.state.on_activity = sch.touch
        client = TestClient(app)
        client.get("/status")
        client.get("/healthz")
        assert events == ["idle"]
        assert not sleeper.done()

        # A real API request wakes the scheduler and fires on_resume once.
        client.get("/api/5/pluginslist")
        await asyncio.wait_for(asyncio.gather(sleeper, sleeper2), 1.0)
        assert events == ["idle", "resume"]

    asyncio.run(run())


def test_engine_monitors_clear_fetchers_on_stop():
    # Docker
    dmon = DockerEngineMonitor.__new__(DockerEngineMonitor)
    df = MagicMock(spec=DockerStatsFetcher)
    dmon.stats_fetchers = {"c1": df}
    dmon.stop()
    df.stop.assert_called_once()
    assert dmon.stats_fetchers == {}

    # Podman
    pmon = PodmanEngineMonitor.__new__(PodmanEngineMonitor)
    pf = MagicMock()
    podf = MagicMock()
    pmon.container_stats_fetchers = {"p1": pf}
    pmon.pods_stats_fetcher = podf
    pmon.stop()
    pf.stop.assert_called_once()
    podf.stop.assert_called_once()
    assert pmon.container_stats_fetchers == {}
    assert pmon.pods_stats_fetcher is None

    # LXD
    lmon = LxdEngineMonitor.__new__(LxdEngineMonitor)
    lf = MagicMock()
    lmon.stats_fetchers = {"l1": lf}
    lmon.stop()
    lf.stop.assert_called_once()
    assert lmon.stats_fetchers == {}


async def test_resume_during_idle_dispatch_keeps_later_container_streams_open():
    streams = []
    container = _make_docker_container("aaa111111111", "web", streams)
    plugin, monitor = _make_plugin_with_docker(True, [container], streams)
    try:
        await plugin.update()
        assert set(monitor.stats_fetchers) == {container.id}

        scheduler = AsyncScheduler(store=StatsStore(), config=GlancesConfig())
        loop = asyncio.get_running_loop()
        # Simulate a client resuming the scheduler before the next plugin's turn.
        first = SimpleNamespace(plugin_name="first", on_idle=lambda: loop.call_soon_threadsafe(scheduler.touch))
        scheduler.register(first, refresh_time=1.0)
        scheduler.register(plugin, refresh_time=1.0)
        scheduler.enable_idle_mode()
        scheduler._last_activity = time.monotonic() - 1000
        await scheduler._sleep(0.1)

        assert not scheduler._is_idle()
        await plugin.update()
        assert set(monitor.stats_fetchers) == {container.id}
        assert len(streams) == 1
    finally:
        plugin.stop()
