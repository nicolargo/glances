"""Tests for the GlancesProcesses internal cache eviction."""

import os
import subprocess  # nosec B404 - the tests start a child Python process
import sys
import time
import warnings
from types import SimpleNamespace

import psutil
import pytest

import glances.processes
from glances.processes import GlancesProcesses


@pytest.fixture
def processes():
    return GlancesProcesses()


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


def test_process_iter_uses_no_more_cpu_than_psutil_process_iter(processes):
    attrs = list(dict.fromkeys(processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()))

    def native():
        return list(psutil.process_iter(attrs=attrs, ad_value=None))

    def helper():
        return list(GlancesProcesses.process_iter(attrs))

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


def test_build_process_list_keeps_a_process_without_gids(processes, monkeypatch):
    # gids is None when psutil could not read it (ad_value=None)
    _only_linux(monkeypatch)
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


def test_build_process_list_keeps_a_process_when_gids_is_not_collected(processes, monkeypatch):
    # with disable_gids the attribute is not requested at all
    _only_linux(monkeypatch)
    processes.no_kernel_threads = True
    _fake_process_iter(monkeypatch, [_FakeListProcess(1, 'init', without_gids_key=True)])
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()
    assert [proc['name'] for proc in processes.build_process_list(attrs)] == ['init']


def test_build_process_list_drops_a_kernel_thread(processes, monkeypatch):
    # control: a real kernel thread is still filtered out
    _only_linux(monkeypatch)
    processes.no_kernel_threads = True
    _fake_process_iter(
        monkeypatch,
        [
            _FakeListProcess(1, 'init', gids=SimpleNamespace(real=1000)),
            _FakeListProcess(2, 'kthreadd', gids=SimpleNamespace(real=0)),
        ],
    )
    attrs = processes.get_sorted_attrs() + ['pid'] + processes.get_cached_attrs()
    assert [proc['name'] for proc in processes.build_process_list(attrs)] == ['init']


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


# ------------------------------------------------ `[processlist] disable_stats`


@pytest.fixture
def start_child():
    """Start processes with a recognisable argument, killed at the end of the test."""
    children = []

    def start():
        child = subprocess.Popen(  # nosec B603 - fixed command, no outside input
            [sys.executable, '-c', 'import time; time.sleep(60)', '--password=FAKE_SECRET']
        )
        children.append(child)
        return child.pid

    yield start
    for child in children:
        child.kill()
        child.wait()


@pytest.fixture(params=['running_at_first_refresh', 'started_between_refreshes'])
def refresh_twice(request, processes, start_child):
    """Refresh twice, the second time from the cache; return every process and the child's pid."""
    # A process running at the first refresh and one started after it reach the cache by different paths.

    def run(disable_stats):
        processes.disable_stats = disable_stats
        if request.param == 'running_at_first_refresh':
            pid = start_child()
            processes.update()
        else:
            processes.update()
            pid = start_child()
        return {p['pid']: p for p in processes.update()}, pid

    return run


@pytest.mark.parametrize('disabled', [['cmdline'], ['username'], ['cmdline', 'username']])
def test_a_disabled_cached_stat_is_never_collected(processes, refresh_twice, disabled):
    procs, pid = refresh_twice(disabled)
    assert pid in procs
    for stat in disabled:
        assert all(stat not in p for p in procs.values()), stat
        assert all(stat not in c for c in processes.processlist_cache.values()), stat
    # Nothing left to cache must fetch nothing: psutil's as_dict(attrs=[]) returns every field.
    assert all('environ' not in p for p in procs.values())


def test_the_other_cached_stat_is_still_collected(refresh_twice):
    procs, pid = refresh_twice(['cmdline'])
    assert procs[pid]['username'] == psutil.Process(pid).username()


def test_cached_stats_are_collected_by_default(refresh_twice):
    procs, pid = refresh_twice([])
    assert '--password=FAKE_SECRET' in procs[pid]['cmdline']
    assert procs[pid]['username'] == psutil.Process(pid).username()


def test_disabling_a_stat_forgets_the_values_already_cached(processes, start_child):
    # The engine is shared by every GlancesAPI object of a Python process: a first one, without the
    # option, may have filled the cache.
    pid = start_child()
    processes.update()
    processes.disable_stats = ['cmdline']
    procs = {p['pid']: p for p in processes.update()}
    assert 'cmdline' not in procs[pid]
    assert 'username' in procs[pid]
