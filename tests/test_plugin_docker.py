#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for the Docker container engine (issue #3559 performance fix)."""

from threading import Lock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from glances.plugins.containers.engines import docker as docker_engine


class FakeImage:
    def __init__(self, tags):
        self.tags = tags


class FakeContainer:
    """Minimal container double counting image lookups and inspects (reload)."""

    def __init__(self, cid, status="exited", tags=None):
        self.id = cid
        self.name = f"name-{cid}"
        self.attrs = {
            "State": {"Status": status},
            "Created": "2026-01-01T00:00:00Z",
            "Config": {"Entrypoint": None, "Cmd": ["sh"]},
            "HostConfig": {},
        }
        self._tags = tags if tags is not None else [f"img-{cid}:latest"]
        self.ports = {}
        self.image_access_count = 0
        self.reload_count = 0

    @property
    def image(self):
        # container.image performs an inspect_image API call in docker-py
        self.image_access_count += 1
        return FakeImage(self._tags)

    def reload(self):
        # reload() performs the per-container inspect in docker-py
        self.reload_count += 1


def make_cpu_fetcher(system_delta):
    """Build a stats fetcher from two Docker CPU snapshots without a daemon."""
    fetcher = docker_engine.DockerStatsFetcher.__new__(docker_engine.DockerStatsFetcher)
    fetcher._container = SimpleNamespace(id="test", attrs={"HostConfig": {}})
    fetcher._streamer = SimpleNamespace(
        stats={
            "cpu_stats": {
                "system_cpu_usage": 1000 + system_delta,
                "cpu_usage": {"total_usage": 20, "percpu_usage": [10, 10]},
                "online_cpus": 2,
            },
            "precpu_stats": {
                "system_cpu_usage": 1000,
                "cpu_usage": {"total_usage": 10},
            },
        },
        result_lock=Lock(),
    )
    return fetcher


def test_zero_system_cpu_delta_defaults_to_zero_usage():
    fetcher = make_cpu_fetcher(0)
    with (
        patch.object(fetcher, "_get_io_stats", return_value=None),
        patch.object(fetcher, "_get_memory_stats", return_value=None),
        patch.object(fetcher, "_get_network_stats", return_value=None),
    ):
        assert fetcher._compute_activity_stats()["cpu"] == {"total": 0.0}


def test_nonzero_system_cpu_delta_keeps_cpu_usage_and_limit():
    assert make_cpu_fetcher(1000)._get_cpu_stats() == {"total": 2.0, "limit": 2.0}


def make_monitor(containers, url=None):
    """Build a DockerEngineMonitor without connecting to a real daemon."""
    from glances.secure import secure_option

    monitor = docker_engine.DockerEngineMonitor.__new__(docker_engine.DockerEngineMonitor)
    monitor.disable = False
    monitor.display_error = True
    monitor.ext_name = "containers (Docker)"
    monitor.url = url
    monitor.engine_url = secure_option('url', url) if url else None
    monitor.stats_fetchers = {}
    monitor.image_cache = {}
    monitor.client = MagicMock()
    monitor.client.containers.list.return_value = containers
    return monitor


def test_list_is_sparse():
    """The list must be fetched sparse (single API call, no per-container inspect)."""
    containers = [FakeContainer("a"), FakeContainer("b")]
    monitor = make_monitor(containers)
    with patch.object(docker_engine, "DockerStatsFetcher", MagicMock()):
        monitor.update(all_tag=True)
    monitor.client.containers.list.assert_called_once_with(all=True, sparse=True)


def test_containers_are_inspected_every_cycle():
    """Each container is inspected (reload) once per update cycle (fresh status/uptime)."""
    containers = [FakeContainer("a"), FakeContainer("b"), FakeContainer("c")]
    monitor = make_monitor(containers)
    with patch.object(docker_engine, "DockerStatsFetcher", MagicMock()):
        monitor.update(all_tag=True)
        monitor.update(all_tag=True)
    assert all(c.reload_count == 2 for c in containers)


def test_image_is_cached_across_cycles():
    """Issue #3559: image (inspect_image) must be looked up once, then cached."""
    containers = [FakeContainer("a"), FakeContainer("b")]
    monitor = make_monitor(containers)
    with patch.object(docker_engine, "DockerStatsFetcher", MagicMock()):
        monitor.update(all_tag=True)
        monitor.update(all_tag=True)
        monitor.update(all_tag=True)
    # 3 cycles, but the immutable image is only fetched once per container
    assert all(c.image_access_count == 1 for c in containers)


def test_image_field_format_preserved():
    """The exposed image field keeps its historical shape (tuple of joined tags)."""
    containers = [FakeContainer("a", tags=["redis:7"])]
    monitor = make_monitor(containers)
    with patch.object(docker_engine, "DockerStatsFetcher", MagicMock()):
        _, stats = monitor.update(all_tag=True)
    assert stats[0]["image"] == ("redis:7",)


def test_engine_url_in_stats():
    """Custom url is recorded in container stats, and credentials are redacted."""
    containers = [FakeContainer("a")]
    monitor = make_monitor(containers, url="tcp://127.0.0.1:2375")
    with patch.object(docker_engine, "DockerStatsFetcher", MagicMock()):
        _, stats = monitor.update(all_tag=True)
    assert stats[0]["engine"] == "docker"
    assert stats[0]["engine_url"] == "tcp://127.0.0.1:2375"

    monitor = make_monitor(containers, url="https://user:secret@127.0.0.1:2375")
    with patch.object(docker_engine, "DockerStatsFetcher", MagicMock()):
        _, stats = monitor.update(all_tag=True)
    assert stats[0]["engine_url"] == "https://********@127.0.0.1:2375"


def test_connect_with_url():
    """Connect uses DockerClient(base_url=...) when url is set."""
    with patch.object(docker_engine, "docker", MagicMock(), create=True) as mock_docker:
        monitor = docker_engine.DockerEngineMonitor.__new__(docker_engine.DockerEngineMonitor)
        monitor.url = "tcp://10.0.0.1:2375"
        monitor.connect()
        mock_docker.DockerClient.assert_called_once_with(base_url="tcp://10.0.0.1:2375")


def test_image_cache_evicts_removed_containers():
    """Image cache must not grow unbounded: entries for gone containers are dropped."""
    first = [FakeContainer("a"), FakeContainer("b")]
    monitor = make_monitor(first)
    with patch.object(docker_engine, "DockerStatsFetcher", MagicMock()):
        monitor.update(all_tag=True)
        assert set(monitor.image_cache) == {"a", "b"}
        # Container "b" disappears
        monitor.client.containers.list.return_value = [FakeContainer("a")]
        monitor.update(all_tag=True)
    assert set(monitor.image_cache) == {"a"}


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
