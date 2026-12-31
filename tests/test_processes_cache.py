"""Tests for the GlancesProcesses internal cache eviction."""

import os
import time
import warnings
from types import SimpleNamespace

import psutil
import pytest

import glances.processes
from glances.processes import GlancesProcesses


@pytest.fixture
def processes():
    processes = GlancesProcesses()
    # The process table of Windows has the real processes: one of them may have the PID of a fake one
    processes.process_table = None
    return processes


def test_remove_non_running_procs_keeps_running_pids(processes):
    processes.processlist_cache = {1: {'cmdline': 'a'}, 2: {'cmdline': 'b'}, 3: {'cmdline': 'c'}}
    processes.remove_non_running_procs([{'pid': 1}, {'pid': 3}])
    assert set(processes.processlist_cache) == {1, 3}


def test_remove_non_running_procs_evicts_everything_when_no_proc_runs(processes):
    processes.processlist_cache = {1: {'cmdline': 'a'}, 2: {'cmdline': 'b'}}
    processes.remove_non_running_procs([])
    assert processes.processlist_cache == {}


def test_remove_non_running_procs_is_noop_when_all_running(processes):
    cache = {1: {'cmdline': 'a'}, 2: {'cmdline': 'b'}}
    processes.processlist_cache = dict(cache)
    processes.remove_non_running_procs([{'pid': 1}, {'pid': 2}])
    assert processes.processlist_cache == cache


def test_remove_non_running_procs_ignores_running_pids_absent_from_cache(processes):
    processes.processlist_cache = {1: {'cmdline': 'a'}}
    processes.remove_non_running_procs([{'pid': 1}, {'pid': 42}])
    assert set(processes.processlist_cache) == {1}


def test_remove_non_running_procs_evicts_io_old_of_gone_pids(processes):
    processes.io_old = {1: [10, 20], 2: [30, 40], 3: [50, 60]}
    processes.remove_non_running_procs([{'pid': 1}, {'pid': 3}])
    assert processes.io_old == {1: [10, 20], 3: [50, 60]}


def test_io_old_stays_bounded_across_cycles_of_short_lived_pids(processes):
    # One new pid per cycle, each gone at the next one: io_old must only ever
    # hold the pids of the current cycle, not every pid seen since startup.
    for pid in range(100, 200):
        proc = {'pid': pid, 'io_counters': [0, 0, pid, pid]}
        processes.get_io_counters(proc)
        processes.remove_non_running_procs([proc])
    assert set(processes.io_old) == {199}


def _raise_system_error_for(monkeypatch, pid):
    # psutil 7.2.2 on macOS raises SystemError instead of NoSuchProcess when a
    # process is reaped while its cmdline is read (see psutil issue #3024)
    real_as_dict = psutil.Process.as_dict

    def as_dict(self, *args, **kwargs):
        if self.pid == pid:
            raise SystemError('<built-in function proc_cmdline> returned a result with an exception set')
        return real_as_dict(self, *args, **kwargs)

    monkeypatch.setattr(psutil.Process, 'as_dict', as_dict)


def test_maybe_add_cached_stats_skips_a_process_raising_system_error(processes, monkeypatch):
    pid = os.getpid()
    _raise_system_error_for(monkeypatch, pid)
    proc = processes.maybe_add_cached_stats(True, processes.get_cached_attrs(), {'pid': pid})
    assert proc == {'pid': pid}
    assert pid not in processes.processlist_cache


def test_build_process_list_skips_only_the_process_raising_system_error(processes, monkeypatch):
    failing_pid = os.getppid()
    _raise_system_error_for(monkeypatch, failing_pid)
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()
    pids = {p['pid'] for p in processes.build_process_list(attrs)}
    assert os.getpid() in pids
    assert failing_pid not in pids


def test_build_process_list_raises_no_psutil_deprecation_warning(processes):
    # psutil 8.0 deprecates setting and reading Process.info
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()
    with warnings.catch_warnings():
        warnings.simplefilter('error', DeprecationWarning)
        assert processes.build_process_list(attrs)


def _cpu_time(fn):
    # perf_counter: process_time() only ticks every ~15.6 ms on Windows, which is
    # as coarse as the quantity being measured here
    start = time.perf_counter()
    fn()
    return time.perf_counter() - start


@pytest.mark.performance
def test_process_iter_uses_no_more_cpu_than_psutil_process_iter(processes):
    attrs = list(dict.fromkeys(processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()))

    def native():
        return list(psutil.process_iter(attrs=attrs, ad_value=None))

    def helper():
        return list(processes.process_iter(attrs))

    # Interleave the samples so both iterators see the same system load, and keep
    # the best sample of each to filter out the scheduler noise
    native_times, helper_times = [], []
    for _ in range(7):
        native_times.append(_cpu_time(native))
        helper_times.append(_cpu_time(helper))
    native_time, helper_time = min(native_times), min(helper_times)
    # The helper runs the same loop as psutil, so the CPU time should be on par.
    # The margin and the 10 ms slack keep the test stable on loaded CI runners
    # while still catching a regression.
    assert helper_time <= native_time * 1.5 + 0.01, (helper_time, native_time)


class _FakeProcess:
    """A psutil.Process look-alike with a scripted `is_running()`."""

    def __init__(self, pid, name, running=True, raises=None):
        self.pid = pid
        self.name = name
        self._running = running
        self._raises = raises

    def as_dict(self, attrs, ad_value=None):
        return {'pid': self.pid, 'name': self.name, 'status': 'sleeping', 'num_threads': 1, 'gids': None}

    def is_running(self):
        if self._raises is not None:
            raise self._raises
        return self._running


def test_build_process_list_keeps_a_process_whose_is_running_raises_type_error(processes, monkeypatch):
    procs = [
        _FakeProcess(1, 'init'),
        _FakeProcess(4242, 'uncheckable', raises=TypeError("__init__() should return None, not 'NoneType'")),
        _FakeProcess(9, 'nginx'),
    ]
    monkeypatch.setattr(psutil, 'process_iter', lambda: iter(procs))
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()
    assert [proc['name'] for proc in processes.build_process_list(attrs)] == ['init', 'uncheckable', 'nginx']


def test_build_process_list_keeps_every_process_when_is_running_always_raises_type_error(processes, monkeypatch):
    procs = [
        _FakeProcess(1, 'init', raises=TypeError("__init__() should return None, not 'NoneType'")),
        _FakeProcess(2, 'nginx', raises=TypeError("__init__() should return None, not 'NoneType'")),
    ]
    monkeypatch.setattr(psutil, 'process_iter', lambda: iter(procs))
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()
    assert [proc['name'] for proc in processes.build_process_list(attrs)] == ['init', 'nginx']


def test_build_process_list_drops_a_process_that_is_not_running(processes, monkeypatch):
    procs = [_FakeProcess(1, 'init'), _FakeProcess(2, 'gone', running=False)]
    monkeypatch.setattr(psutil, 'process_iter', lambda: iter(procs))
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()
    assert [proc['name'] for proc in processes.build_process_list(attrs)] == ['init']


class _FakeListProcess:
    """A psutil.Process look-alike with a scripted `as_dict()`."""

    def __init__(self, pid, name, running=True, raises_as_dict=None, gids=None, without_gids_key=False):
        self.pid = pid
        self.name = name
        self._running = running
        self._raises_as_dict = raises_as_dict
        self._gids = gids
        self._without_gids_key = without_gids_key

    def as_dict(self, attrs, ad_value=None):
        if self._raises_as_dict is not None:
            raise self._raises_as_dict
        info = {'pid': self.pid, 'name': self.name, 'status': 'sleeping', 'num_threads': 1}
        if not self._without_gids_key:
            info['gids'] = self._gids
        return info

    def is_running(self):
        return self._running


def _fake_process_iter(monkeypatch, procs):
    monkeypatch.setattr(psutil, 'process_iter', lambda: iter(procs))


def _only_linux(monkeypatch):
    monkeypatch.setattr(glances.processes, 'LINUX', True)
    monkeypatch.setattr(glances.processes, 'BSD', False)
    monkeypatch.setattr(glances.processes, 'WINDOWS', False)
    monkeypatch.setattr(glances.processes, 'MACOS', False)


def _fake_proc_stat(monkeypatch, tmp_path, stats):
    """Make psutil.PROCFS_PATH a folder with the given `/proc/<pid>/stat` files."""
    monkeypatch.setattr(psutil, 'PROCFS_PATH', str(tmp_path), raising=False)
    for pid, stat in stats.items():
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / 'stat').write_text(stat)


def test_build_process_list_keeps_a_process_without_gids(processes, monkeypatch, tmp_path):
    # gids is None when psutil could not read it (ad_value=None)
    _only_linux(monkeypatch)
    _fake_proc_stat(monkeypatch, tmp_path, {})
    processes.no_kernel_threads = True
    _fake_process_iter(
        monkeypatch,
        [
            _FakeListProcess(1, 'init', gids=SimpleNamespace(real=1000)),
            _FakeListProcess(4242, 'unknown-gids', gids=None),
        ],
    )
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()
    assert [proc['name'] for proc in processes.build_process_list(attrs)] == ['init', 'unknown-gids']


def test_build_process_list_keeps_a_process_when_gids_is_not_collected(processes, monkeypatch, tmp_path):
    # with disable_gids the attribute is not requested at all
    _only_linux(monkeypatch)
    _fake_proc_stat(monkeypatch, tmp_path, {})
    processes.no_kernel_threads = True
    _fake_process_iter(monkeypatch, [_FakeListProcess(1, 'init', without_gids_key=True)])
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()
    assert [proc['name'] for proc in processes.build_process_list(attrs)] == ['init']


@pytest.mark.parametrize(
    ('no_kernel_threads', 'expected'),
    [
        (True, ['systemd', 'x) S 2 0', 'sshd']),
        (False, ['systemd', 'kthreadd', 'kworker/0:0-events', 'x) S 2 0', 'sshd']),
    ],
)
def test_build_process_list_drops_only_the_kernel_threads(
    processes, monkeypatch, tmp_path, no_kernel_threads, expected
):
    # The processes of root have the same group id (0) as the kernel threads
    _only_linux(monkeypatch)
    processes.no_kernel_threads = no_kernel_threads
    root = SimpleNamespace(real=0)
    _fake_process_iter(
        monkeypatch,
        [
            _FakeListProcess(1, 'systemd', gids=root),
            _FakeListProcess(2, 'kthreadd', gids=root),
            _FakeListProcess(9, 'kworker/0:0-events', gids=root),
            _FakeListProcess(500, 'x) S 2 0', gids=root),
            # Exited since: no stat file
            _FakeListProcess(501, 'sshd', gids=root),
        ],
    )
    _fake_proc_stat(
        monkeypatch,
        tmp_path,
        {
            1: '1 (systemd) S 0 1 1 0 -1 4194560 11209 210466 74 1058 24 42 330 220 20 0 1 0 6 22495232 3330',
            2: '2 (kthreadd) S 0 0 0 0 -1 2129984 0 0 0 0 0 0 0 0 20 0 1 0 6 0 0',
            9: '9 (kworker/0:0-events) I 2 0 0 0 -1 69238880 0 0 0 0 0 0 0 0 20 0 1 0 6 0 0',
            500: '500 (x) S 2 0) S 1 500 500 0 -1 4194304 120 0 0 0 0 0 0 0 20 0 1 0 900 3112960 480',
        },
    )
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()
    assert [proc['name'] for proc in processes.build_process_list(attrs)] == expected


def test_maybe_add_cached_stats_skips_a_process_raising_type_error(processes, monkeypatch):
    pid = os.getpid()
    real_as_dict = psutil.Process.as_dict

    def as_dict(self, *args, **kwargs):
        if self.pid == pid:
            raise TypeError("__init__() should return None, not 'NoneType'")
        return real_as_dict(self, *args, **kwargs)

    monkeypatch.setattr(psutil.Process, 'as_dict', as_dict)
    proc = processes.maybe_add_cached_stats(True, processes.get_cached_attrs(), {'pid': pid})
    assert proc == {'pid': pid}
    assert pid not in processes.processlist_cache


class _CountingProcess(_FakeProcess):
    """A _FakeProcess that records each is_running() call on itself."""

    def __init__(self, pid, name, **kwargs):
        super().__init__(pid, name, **kwargs)
        self.calls = 0

    def is_running(self):
        self.calls += 1
        return super().is_running()


def test_build_process_list_calls_is_running_once_per_process(processes, monkeypatch):
    # The guard replaced a comprehension that called is_running() exactly once per
    # process, and the refresh runs this on every process every couple of seconds. Count
    # the calls instead of timing them: the count is the cost model, and it cannot flake.
    procs = [_CountingProcess(pid, f'p{pid}') for pid in range(50)]
    pairs = [(p, {'pid': p.pid, 'name': p.name}) for p in procs]
    monkeypatch.setattr(GlancesProcesses, 'process_iter', staticmethod(lambda attrs: iter(pairs)))
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()

    assert [proc['pid'] for proc in processes.build_process_list(attrs)] == [p.pid for p in procs]
    assert [p.calls for p in procs] == [1] * len(procs)


def test_build_process_list_calls_is_running_once_for_a_process_that_raises(processes, monkeypatch):
    # A process that cannot be checked keeps its place in the list, and is still asked
    # exactly once: the guard catches the error, it does not retry or skip the call.
    # One process per caught type: psutil.Error, SystemError (psutil issue #3024, the
    # C-extension failure the comment in processes.py names) and TypeError (issue #3935).
    procs = [
        _CountingProcess(1, 'init'),
        _CountingProcess(2, 'psutil-error', raises=psutil.Error('process no longer exists')),
        _CountingProcess(3, 'system-error', raises=SystemError('psutil #3024')),
        _CountingProcess(4, 'type-error', raises=TypeError("__init__() should return None, not 'NoneType'")),
        _CountingProcess(5, 'nginx'),
    ]
    pairs = [(p, {'pid': p.pid, 'name': p.name}) for p in procs]
    monkeypatch.setattr(GlancesProcesses, 'process_iter', staticmethod(lambda attrs: iter(pairs)))
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()

    assert [proc['pid'] for proc in processes.build_process_list(attrs)] == [1, 2, 3, 4, 5]
    assert [p.calls for p in procs] == [1, 1, 1, 1, 1]


class _AskedProcess(_FakeProcess):
    """A _FakeProcess with the given stats that records which ones are asked for."""

    def __init__(self, pid, name, **stats):
        super().__init__(pid, name)
        self.stats = {'pid': pid, 'name': name, **stats}
        self.asked = []

    def as_dict(self, attrs, ad_value=None):
        self.asked.append(set(attrs))
        return {k: self.stats.get(k, ad_value) for k in attrs}


_KTHREAD_STAT = '9 (kworker/0:0-events) I 2 0 0 0 -1 69238880 0 0 0 0 0 0 0 0 20 0 1 0 6 0 0'
_SSHD_STAT = '500 (sshd) S 1 500 500 0 -1 4194560 120 0 0 0 0 0 0 0 20 0 1 0 900 3112960 480'


@pytest.fixture
def kworker_and_sshd(monkeypatch, tmp_path):
    _only_linux(monkeypatch)
    _fake_proc_stat(monkeypatch, tmp_path, {9: _KTHREAD_STAT, 500: _SSHD_STAT})
    procs = [
        _AskedProcess(9, 'kworker/0:0-events', memory_percent=0.0, num_threads=1, gids='root', io_counters=(1, 2)),
        _AskedProcess(500, 'sshd', memory_percent=1.5, num_threads=1, gids='root', io_counters=None),
    ]
    _fake_process_iter(monkeypatch, procs)
    return procs


_ATTRS = ['pid', 'name', 'cpu_percent', 'memory_percent', 'num_threads', 'gids', 'io_counters']


def test_fixed_stats_are_read_only_once(processes, kworker_and_sshd):
    kworker, sshd = kworker_and_sshd
    first = processes.build_process_list(_ATTRS)
    assert processes.build_process_list(_ATTRS) == first
    # The memory, the threads and the groups of a kernel thread never change
    assert kworker.asked == [set(_ATTRS), {'pid', 'name', 'cpu_percent', 'io_counters'}]
    # The IO counters of sshd can not be read (None)
    assert sshd.asked == [set(_ATTRS), set(_ATTRS) - {'io_counters'}]


def test_fixed_stats_are_read_again_when_the_cache_is_renewed(processes, kworker_and_sshd):
    processes.build_process_list(_ATTRS)
    # The timer of a new instance is finished
    assert processes.maybe_add_cached_attrs([], [])[0] is False
    processes.build_process_list(_ATTRS)
    assert [p.asked for p in kworker_and_sshd] == [[set(_ATTRS)] * 2] * 2


def test_fixed_stats_of_a_gone_pid_are_evicted(processes, kworker_and_sshd):
    processes.remove_non_running_procs(processes.build_process_list(_ATTRS)[1:])
    assert set(processes.fixed_stats) == {500}


def test_hidden_kernel_threads_are_not_read(processes, kworker_and_sshd):
    kworker, _ = kworker_and_sshd
    processes.no_kernel_threads = True
    assert [proc['name'] for proc in processes.build_process_list(_ATTRS)] == ['sshd']
    assert kworker.asked == []


@pytest.fixture
def init_and_nginx(monkeypatch, tmp_path):
    _only_linux(monkeypatch)
    _fake_proc_stat(monkeypatch, tmp_path, {1: '', 9: ''})
    procs = [_CountingProcess(1, 'init'), _CountingProcess(9, 'nginx')]
    _fake_process_iter(monkeypatch, procs)
    return procs


def test_is_running_is_asked_again_only_when_the_pid_is_used_again(processes, init_and_nginx, tmp_path):
    init, nginx = init_and_nginx
    for _ in range(3):
        assert [proc['name'] for proc in processes.build_process_list(_ATTRS)] == ['init', 'nginx']
    assert [p.calls for p in init_and_nginx] == [1, 1]

    # Another process gets the PID of nginx: its /proc/<pid> is a new folder
    (tmp_path / 'new').mkdir()
    (tmp_path / '9').rename(tmp_path / 'old')
    (tmp_path / 'new').rename(tmp_path / '9')
    nginx._running = False
    for _ in range(2):
        assert [proc['name'] for proc in processes.build_process_list(_ATTRS)] == ['init']
    assert [p.calls for p in init_and_nginx] == [1, 3]


def test_a_process_without_proc_folder_is_dropped(processes, init_and_nginx, tmp_path):
    _, nginx = init_and_nginx
    processes.build_process_list(_ATTRS)
    (tmp_path / '9').rename(tmp_path / 'gone')
    nginx._running = False
    assert [proc['name'] for proc in processes.build_process_list(_ATTRS)] == ['init']


def test_is_running_is_always_asked_when_there_is_no_proc_folder(processes, init_and_nginx, monkeypatch):
    # As on macOS and Windows
    monkeypatch.setattr(glances.processes, 'LINUX', False)
    for _ in range(3):
        processes.build_process_list(_ATTRS)
    assert [p.calls for p in init_and_nginx] == [3, 3]
