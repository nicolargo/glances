#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for the Podman engine stats stream and parsing."""

from threading import Event
from types import SimpleNamespace

import pytest

from glances.plugins.containers.engines.podman import (
    PodmanContainerStatsFetcher,
    PodmanEngineMonitor,
    PodmanPodStatsFetcher,
)


def build_fetcher():
    """Build a PodmanPodStatsFetcher without opening a live stats stream."""
    fetcher = PodmanPodStatsFetcher.__new__(PodmanPodStatsFetcher)
    fetcher._log_debug = lambda msg, exception=None: None
    return fetcher


class TestPodmanContainerStatsFetcher:
    def test_stats_are_available_after_the_first_stream_sample(self, caplog):
        release_sample = Event()
        sample_published = Event()
        api_stats = {
            'CPU': 1.5,
            'MemUsage': 20,
            'MemLimit': 50,
            'BlockInput': 1,
            'BlockOutput': 2,
            'NetInput': 3,
            'NetOutput': 4,
            'SystemNano': 10_000_000_000,
        }

        def stream_stats(*, decode):
            assert decode is True
            release_sample.wait()
            yield {'Stats': [api_stats]}
            # The streamer requests the next item after publishing the sample.
            sample_published.set()

        container = SimpleNamespace(
            id='deadbeef',
            inspect=lambda: {'HostConfig': {'NanoCpus': 2_000_000_000}},
            stats=stream_stats,
        )
        fetcher = PodmanContainerStatsFetcher(container)
        try:
            caplog.set_level('ERROR')
            assert fetcher.activity_stats == {'cpu': {}, 'memory': {}, 'io': {}, 'network': {}}
            assert not caplog.records

            release_sample.set()
            assert sample_published.wait(timeout=5)
            assert fetcher.activity_stats == {
                'cpu': {'total': 1.5, 'limit': 2.0},
                'memory': {'usage': 20, 'limit': 50},
                # Totals since the container start: no rate before the second sample
                'io': {'sampled_at': 10_000_000_000, 'cumulative_ior': 1, 'cumulative_iow': 2},
                'network': {'sampled_at': 10_000_000_000, 'cumulative_rx': 3, 'cumulative_tx': 4},
            }
        finally:
            release_sample.set()
            fetcher.stop()

    @pytest.mark.parametrize('raw_stats', [None, {'Error': 'stats unavailable'}])
    def test_failed_stream_sample_returns_empty_stats(self, raw_stats, caplog):
        fetcher = PodmanContainerStatsFetcher.__new__(PodmanContainerStatsFetcher)
        fetcher._container = SimpleNamespace(id='deadbeef')
        fetcher._streamer = SimpleNamespace(stats=raw_stats, stopped=lambda: False)

        assert fetcher.activity_stats == {'cpu': {}, 'memory': {}, 'io': {}, 'network': {}}
        assert 'Stats fetching failed' in caplog.text

    @pytest.mark.parametrize(
        'network',
        [
            # Podman 4 and older
            lambda rx, tx: {'NetInput': rx, 'NetOutput': tx},
            # Podman 5
            lambda rx, tx: {'Network': {'eth0': {'RxBytes': rx, 'TxBytes': tx}}},
        ],
    )
    def test_io_and_network_are_rates_between_two_samples(self, network):
        def sample(second, ior, iow, rx, tx):
            stats = {'CPU': 1.5, 'MemUsage': 20, 'MemLimit': 50, 'SystemNano': second * 1_000_000_000}
            stats.update({'BlockInput': ior, 'BlockOutput': iow})
            return {'Stats': [{**stats, **network(rx, tx)}]}

        fetcher = PodmanContainerStatsFetcher.__new__(PodmanContainerStatsFetcher)
        fetcher._container = SimpleNamespace(
            id='deadbeef',
            name='db',
            attrs={'State': 'running', 'Created': '', 'StartedAt': 1_700_000_000},
            image=SimpleNamespace(tags=['db:latest']),
            ports={},
        )
        fetcher._inspect_data = {'HostConfig': {}}
        fetcher._has_healthcheck = False
        fetcher._old_computed_stats = {}
        monitor = PodmanEngineMonitor.__new__(PodmanEngineMonitor)
        monitor.engine_url = 'unix:///podman.sock'
        monitor.image_cache = {}
        monitor.container_stats_fetchers = {'deadbeef': fetcher}

        def rates(raw_stats):
            fetcher._streamer = SimpleNamespace(stats=raw_stats, stopped=lambda: False)
            stats = monitor.generate_stats(fetcher._container)
            return stats['io_rx'], stats['io_wx'], stats['network_rx'], stats['network_tx']

        assert rates(sample(10, 5_000_000, 8_000_000, 1_000_000, 2_000_000)) == (None, None, None, None)
        # 5 seconds later: 5000, 10000, 15000 and 20000 more bytes
        second = sample(15, 5_005_000, 8_010_000, 1_015_000, 2_020_000)
        assert rates(second) == (1000, 2000, 3000, 4000)
        # Glances refreshes faster than Podman: same sample, same rates
        assert rates(second) == (1000, 2000, 3000, 4000)
        # Idle container
        assert rates(sample(20, 5_005_000, 8_010_000, 1_015_000, 2_020_000)) == (0, 0, 0, 0)
        # Restarted container: the counters start again from 0
        assert rates(sample(25, 100, 100, 100, 100)) == (0, 0, 0, 0)

        # A sample without a timestamp breaks the interval for both rates.
        untimed = sample(30, 200, 200, 200, 200)
        del untimed["Stats"][0]["SystemNano"]
        assert rates(untimed) == (None, None, None, None)
        assert rates(sample(35, 300, 300, 300, 300)) == (None, None, None, None)
        assert rates(sample(40, 350, 400, 450, 500)) == (10, 20, 30, 40)

    def test_a_failed_inspect_keeps_the_stats(self):
        """The CPU limit is unknown then: the number of cores is used."""

        def inspect():
            raise ConnectionError('timeout')

        sample = {'CPU': 1.5, 'MemUsage': 20, 'MemLimit': 50, 'SystemNano': 1, 'NetInput': 3, 'NetOutput': 4}
        sample.update({'BlockInput': 1, 'BlockOutput': 2})
        container = SimpleNamespace(id='deadbeef', inspect=inspect, stats=lambda decode: iter(()))
        fetcher = PodmanContainerStatsFetcher(container)
        fetcher.stop()
        fetcher._streamer = SimpleNamespace(stats={'Stats': [sample]}, stopped=lambda: False)
        stats = fetcher.activity_stats
        assert stats['cpu']['total'] == 1.5
        assert stats['cpu']['limit'] > 0
        assert stats['memory'] == {'usage': 20, 'limit': 50}


class TestPodmanStatsParsing:
    """The three parsing helpers keep working on the values Podman sends."""

    def test_memory_usage(self):
        stats = build_fetcher()._get_memory_stats({'MemUsage': '1.5MB / 5GB'})
        assert stats['usage'] == 1500000.0
        assert stats['limit'] == 5000000000.0

    def test_network_usage(self):
        stats = build_fetcher()._get_network_stats({'NetIO': '1.2kB / 3.4kB'})
        assert stats['rx'] == 1200.0
        assert stats['tx'] == 3400.0

    def test_block_io(self):
        stats = build_fetcher()._get_io_stats({'BlockIO': '3 kB / 4 kB'})
        assert stats['ior'] == 3000.0
        assert stats['iow'] == 4000.0

    def test_cpu_usage(self):
        assert build_fetcher()._get_cpu_stats({'CPU': '12.5%'}) == {'total': 12.5}

    def test_missing_fields(self):
        fetcher = build_fetcher()
        assert fetcher._get_memory_stats({}) is None
        assert fetcher._get_network_stats({}) is None
        assert fetcher._get_io_stats({}) is None
        assert fetcher._get_cpu_stats({}) is None

    def test_missing_separator(self):
        assert build_fetcher()._get_memory_stats({'MemUsage': '1MB'}) is None

    @pytest.mark.parametrize('value', [None, 'N/A / N/A'])
    def test_invalid_usage_pair(self, value):
        fetcher = build_fetcher()
        assert fetcher._get_memory_stats({'MemUsage': value}) is None
        assert fetcher._get_network_stats({'NetIO': value}) is None
        assert fetcher._get_io_stats({'BlockIO': value}) is None

    def test_cpu_usage_with_an_unknown_unit(self):
        # '5 XYZ' used to raise KeyError('XYZ') out of _get_cpu_stats()
        assert build_fetcher()._get_cpu_stats({'CPU': '5 XYZ'}) is None

    @pytest.mark.parametrize('stats', [{'CPU': 'n/a'}, {'CPU': '12,5%'}])
    def test_cpu_usage_with_an_unparsable_value(self, stats):
        # these do not raise; string_value_to_float() returns None and the
        # helper keeps its normal return shape (same as before this change)
        assert build_fetcher()._get_cpu_stats(stats) == {'total': None}


class TestPodmanStatsUnknownUnit:
    """string_value_to_float() raises KeyError for a unit token it does not know
    (it only maps B/KB/MB/GB/TB/PB). The three helpers must degrade to None, the
    same way they already do for ValueError, instead of letting the KeyError
    escape and break the whole stats collection."""

    @pytest.mark.parametrize(
        'stats',
        [
            {'MemUsage': '1.5 MB / 5 %'},
            {'MemUsage': '1 MB extra / 2 MB'},
        ],
    )
    def test_memory_stats_with_an_unknown_unit(self, stats):
        assert build_fetcher()._get_memory_stats(stats) is None

    @pytest.mark.parametrize(
        'stats',
        [
            {'NetIO': '1 MB extra / 2 MB'},
            {'NetIO': '1 % / 2 MB'},
        ],
    )
    def test_network_stats_with_an_unknown_unit(self, stats):
        assert build_fetcher()._get_network_stats(stats) is None

    @pytest.mark.parametrize(
        'stats',
        [
            {'BlockIO': '3 kB / 4 %'},
            {'BlockIO': '3 MB extra / 4 kB'},
        ],
    )
    def test_io_stats_with_an_unknown_unit(self, stats):
        assert build_fetcher()._get_io_stats(stats) is None

    @pytest.mark.parametrize(
        ('method_name', 'stats'),
        [
            ('_get_memory_stats', {'MemUsage': 'MB / GB'}),
            ('_get_network_stats', {'NetIO': ' / '}),
            ('_get_io_stats', {'BlockIO': 'kB / kB'}),
        ],
    )
    def test_an_unparsable_value_still_returns_the_stats_dict(self, method_name, stats):
        # A pure unit or an empty half does not raise; string_value_to_float()
        # returns None and the helper keeps its normal return shape.
        result = getattr(build_fetcher(), method_name)(stats)
        assert result is not None
        # every parsed field is None; only the hard-coded rate window and the
        # hard-coded inactive_file counter carry a value
        assert all(value is None for key, value in result.items() if key not in {'time_since_update', 'inactive_file'})

    def test_a_negative_value_is_not_an_unit_error(self):
        stats = build_fetcher()._get_memory_stats({'MemUsage': '-3 MB / 2 MB'})
        assert stats['usage'] is None
        assert stats['limit'] == 2000000.0
