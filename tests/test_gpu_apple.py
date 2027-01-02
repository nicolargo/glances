#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Unit tests for the Apple Silicon GPU backend."""

from __future__ import annotations

import plistlib
import subprocess  # nosec B404
from types import SimpleNamespace

import pytest

from glances.plugins.gpu import model
from glances.plugins.gpu.cards import apple
from glances.plugins.gpu.cards.apple import AppleGPU

SAMPLE_M1_PRO = [
    {
        'model': 'Apple M1 Pro',
        'gpu-core-count': 16,
        'IOClass': 'AGXAcceleratorG13X',
        'PerformanceStatistics': {
            'In use system memory (driver)': 0,
            'Alloc system memory': 2326429696,
            'Device Utilization %': 12,
            'In use system memory': 164741120,
        },
    }
]

GIB_16 = 16 * 1024**3


def _completed(data: object, returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=list(apple.IOREG_ARGS),
        returncode=returncode,
        stdout=plistlib.dumps(data),
        stderr=b'',
    )


def _mock_vmem(monkeypatch, total: int = GIB_16) -> None:
    monkeypatch.setattr(apple.psutil, 'virtual_memory', lambda: SimpleNamespace(total=total))


def test_registered_in_model_and_interface():
    backends = model._build_backends()
    assert any(isinstance(b, AppleGPU) for b in backends)
    assert AppleGPU.TEMPERATURE_IN_SENSORS is False
    AppleGPU().exit()


def test_real_sample_stats(monkeypatch):
    monkeypatch.setattr(apple, 'MACOS', True)
    _mock_vmem(monkeypatch, GIB_16)
    captured = {}

    def fake_run(cmd, **kwargs):
        captured['cmd'] = cmd
        captured['kwargs'] = kwargs
        return _completed(SAMPLE_M1_PRO)

    monkeypatch.setattr(apple.subprocess, 'run', fake_run)

    stats = AppleGPU().get_device_stats()
    assert stats == [
        {
            'key': 'gpu_id',
            'gpu_id': 'apple0',
            'name': 'Apple M1 Pro',
            'mem': 1,
            'proc': 12,
            'temperature': None,
            'fan_speed': None,
        }
    ]
    assert isinstance(captured['cmd'], list)
    assert captured['cmd'][0] == '/usr/sbin/ioreg'
    assert captured['kwargs']['timeout'] > 0


def test_filters_non_apple_gpus(monkeypatch):
    monkeypatch.setattr(apple, 'MACOS', True)
    _mock_vmem(monkeypatch, GIB_16)
    data = [
        {'model': 'Intel(R) UHD Graphics 630', 'PerformanceStatistics': {'Device Utilization %': 5}},
        {'model': 'AMD Radeon Pro 5500M', 'PerformanceStatistics': {'Device Utilization %': 50}},
        {'model': 'Apple M2 Max', 'PerformanceStatistics': {'Device Utilization %': 33}},
        {'no_model': True},
        'not-a-dict',
    ]
    monkeypatch.setattr(apple.subprocess, 'run', lambda *a, **kw: _completed(data))

    stats = AppleGPU().get_device_stats()
    assert [(s['gpu_id'], s['name'], s['proc'], s['mem']) for s in stats] == [('apple0', 'Apple M2 Max', 33, None)]


def test_multiple_apple_gpus_indexed(monkeypatch):
    monkeypatch.setattr(apple, 'MACOS', True)
    _mock_vmem(monkeypatch, GIB_16)
    data = [
        {'model': 'Apple M1', 'PerformanceStatistics': {'Device Utilization %': 10}},
        {'model': 'Apple M2', 'PerformanceStatistics': {'Device Utilization %': 20}},
    ]
    monkeypatch.setattr(apple.subprocess, 'run', lambda *a, **kw: _completed(data))

    stats = AppleGPU().get_device_stats()
    assert [s['gpu_id'] for s in stats] == ['apple0', 'apple1']
    assert [s['name'] for s in stats] == ['Apple M1', 'Apple M2']


def test_skipped_on_non_macos(monkeypatch):
    monkeypatch.setattr(apple, 'MACOS', False)

    def should_not_run(*_args, **_kwargs):
        raise AssertionError('ioreg must not run on non-macOS')

    monkeypatch.setattr(apple.subprocess, 'run', should_not_run)
    assert AppleGPU().get_device_stats() == []


@pytest.mark.parametrize(
    'result',
    [
        subprocess.CompletedProcess(list(apple.IOREG_ARGS), 0, b'', b''),
        _completed([{'model': 'Intel Iris'}]),
    ],
)
def test_does_not_reprobe_when_first_probe_finds_no_apple_gpu(monkeypatch, result):
    monkeypatch.setattr(apple, 'MACOS', True)
    calls = 0

    def fake_run(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return result

    monkeypatch.setattr(apple.subprocess, 'run', fake_run)
    gpu = AppleGPU()
    assert gpu.get_device_stats() == []
    assert gpu.get_device_stats() == []
    assert gpu.get_device_stats() == []
    assert calls == 1


def test_does_not_reprobe_when_ioreg_is_missing(monkeypatch):
    monkeypatch.setattr(apple, 'MACOS', True)
    calls = 0

    def fake_run(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise FileNotFoundError('missing')

    monkeypatch.setattr(apple.subprocess, 'run', fake_run)
    gpu = AppleGPU()
    assert gpu.get_device_stats() == []
    assert gpu.get_device_stats() == []
    assert calls == 1


@pytest.mark.parametrize(
    'failure',
    [
        subprocess.TimeoutExpired(list(apple.IOREG_ARGS), apple.IOREG_TIMEOUT),
        OSError('permission denied'),
        subprocess.CompletedProcess(list(apple.IOREG_ARGS), 1, plistlib.dumps(SAMPLE_M1_PRO), b''),
        subprocess.CompletedProcess(list(apple.IOREG_ARGS), 0, b'<not a plist', b''),
    ],
)
def test_retries_after_first_probe_failure(monkeypatch, failure):
    monkeypatch.setattr(apple, 'MACOS', True)
    _mock_vmem(monkeypatch, GIB_16)
    calls = 0
    responses = iter([failure, _completed(SAMPLE_M1_PRO)])

    def fake_run(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        item = next(responses)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(apple.subprocess, 'run', fake_run)
    gpu = AppleGPU()
    assert gpu.get_device_stats() == []
    stats = gpu.get_device_stats()
    assert [(s['gpu_id'], s['proc']) for s in stats] == [('apple0', 12)]
    assert calls == 2


def test_stops_probing_after_failure_then_no_gpu(monkeypatch):
    monkeypatch.setattr(apple, 'MACOS', True)
    calls = 0
    responses = iter(
        [
            subprocess.TimeoutExpired(list(apple.IOREG_ARGS), apple.IOREG_TIMEOUT),
            subprocess.CompletedProcess(list(apple.IOREG_ARGS), 0, b'', b''),
        ]
    )

    def fake_run(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        item = next(responses)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(apple.subprocess, 'run', fake_run)
    gpu = AppleGPU()
    assert gpu.get_device_stats() == []
    assert gpu.get_device_stats() == []
    assert gpu.get_device_stats() == []
    assert calls == 2


def test_recovers_from_transient_failure_after_gpu_found(monkeypatch):
    monkeypatch.setattr(apple, 'MACOS', True)
    _mock_vmem(monkeypatch, GIB_16)
    responses = iter(
        [
            _completed(SAMPLE_M1_PRO),
            subprocess.TimeoutExpired(list(apple.IOREG_ARGS), apple.IOREG_TIMEOUT),
            _completed([{'model': 'Apple M1 Pro', 'PerformanceStatistics': {'Device Utilization %': 42}}]),
        ]
    )

    def fake_run(*_args, **_kwargs):
        item = next(responses)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(apple.subprocess, 'run', fake_run)
    gpu = AppleGPU()
    assert gpu.get_device_stats()[0]['proc'] == 12
    assert gpu.get_device_stats() == []
    assert gpu.get_device_stats()[0]['proc'] == 42


@pytest.mark.parametrize(
    'behavior',
    [
        FileNotFoundError('missing'),
        subprocess.TimeoutExpired(list(apple.IOREG_ARGS), apple.IOREG_TIMEOUT),
        OSError('permission denied'),
        subprocess.CompletedProcess(list(apple.IOREG_ARGS), 1, plistlib.dumps(SAMPLE_M1_PRO), b''),
        subprocess.CompletedProcess(list(apple.IOREG_ARGS), 0, b'', b''),
        subprocess.CompletedProcess(list(apple.IOREG_ARGS), 0, b'<not a plist', b''),
        _completed({'not': 'a list'}),
    ],
)
def test_failures_return_empty_list_never_raise(monkeypatch, behavior):
    monkeypatch.setattr(apple, 'MACOS', True)

    def fake_run(*_args, **_kwargs):
        if isinstance(behavior, Exception):
            raise behavior
        return behavior

    monkeypatch.setattr(apple.subprocess, 'run', fake_run)
    assert AppleGPU().get_device_stats() == []


def test_missing_or_invalid_stats_yield_none(monkeypatch):
    monkeypatch.setattr(apple, 'MACOS', True)
    _mock_vmem(monkeypatch, GIB_16)
    data = [
        {'model': 'Apple M1'},
        {
            'model': 'Apple M1 Pro',
            'PerformanceStatistics': {
                'Device Utilization %': True,
                'In use system memory': -10,
            },
        },
        {
            'model': 'Apple M1 Max',
            'PerformanceStatistics': {
                'Device Utilization %': 'bad',
                'In use system memory': False,
            },
        },
    ]
    monkeypatch.setattr(apple.subprocess, 'run', lambda *a, **kw: _completed(data))

    stats = AppleGPU().get_device_stats()
    for entry in stats:
        assert entry['proc'] is None
        assert entry['mem'] is None
        assert entry['temperature'] is None
        assert entry['fan_speed'] is None


def test_mem_is_none_when_virtual_memory_fails_or_zero(monkeypatch):
    monkeypatch.setattr(apple, 'MACOS', True)
    monkeypatch.setattr(apple.subprocess, 'run', lambda *a, **kw: _completed(SAMPLE_M1_PRO))

    def boom():
        raise OSError('no vm')

    monkeypatch.setattr(apple.psutil, 'virtual_memory', boom)
    stats = AppleGPU().get_device_stats()
    assert stats[0]['mem'] is None
    assert stats[0]['proc'] == 12

    _mock_vmem(monkeypatch, 0)
    stats = AppleGPU().get_device_stats()
    assert stats[0]['mem'] is None
    assert stats[0]['proc'] == 12


def test_percent_clamping(monkeypatch):
    monkeypatch.setattr(apple, 'MACOS', True)
    _mock_vmem(monkeypatch, 100)
    data = [
        {
            'model': 'Apple M3',
            'PerformanceStatistics': {'Device Utilization %': 150, 'In use system memory': 200},
        },
        {
            'model': 'Apple M3 Pro',
            'PerformanceStatistics': {'Device Utilization %': -5, 'In use system memory': 25},
        },
    ]
    monkeypatch.setattr(apple.subprocess, 'run', lambda *a, **kw: _completed(data))

    stats = AppleGPU().get_device_stats()
    assert (stats[0]['proc'], stats[0]['mem']) == (100, 100)
    assert (stats[1]['proc'], stats[1]['mem']) == (0, 25)
