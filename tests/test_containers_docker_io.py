#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for the block IO stats of the Docker engine."""

from datetime import datetime
from types import SimpleNamespace

from glances.plugins.containers.engines.docker import DockerStatsFetcher

READ = '2026-01-01T00:00:03Z'
SAMPLED_AT = datetime.fromisoformat(READ).timestamp()


def build_fetcher(entries, old_stats=None):
    """Build a DockerStatsFetcher without opening a live stats stream."""
    fetcher = DockerStatsFetcher.__new__(DockerStatsFetcher)
    fetcher._container = SimpleNamespace(id='deadbeef')
    fetcher._streamer = SimpleNamespace(
        stats={'read': READ, 'blkio_stats': {'io_service_bytes_recursive': entries}},
    )
    fetcher._old_computed_stats = old_stats or {}
    return fetcher


def device(minor, read, write, ops=('read', 'write')):
    """The entries Docker reports for one block device."""
    return [{'major': 8, 'minor': minor, 'op': op, 'value': value} for op, value in zip(ops, (read, write))]


def test_a_single_device():
    stats = build_fetcher(device(0, 100, 200))._get_io_stats()
    assert stats == {'sampled_at': SAMPLED_AT, 'cumulative_ior': 100, 'cumulative_iow': 200}


def test_the_devices_are_summed():
    """A container with its data on a second disk reports the IO of both disks."""
    # cgroup v1 capitalises the operations
    entries = device(0, 100, 200) + device(16, 5000, 7000, ops=('Read', 'Write'))
    old_io = {'sampled_at': SAMPLED_AT - 3, 'cumulative_ior': 100, 'cumulative_iow': 200}
    fetcher = build_fetcher(entries, old_stats={'io': old_io})
    stats = fetcher._get_io_stats()
    assert stats == {
        'sampled_at': SAMPLED_AT,
        'cumulative_ior': 5100,
        'cumulative_iow': 7200,
        'time_since_update': 3,
        'ior': 5000,
        'iow': 7000,
    }


def test_no_device_returns_none():
    assert build_fetcher(None)._get_io_stats() is None
    assert build_fetcher([])._get_io_stats() is None
