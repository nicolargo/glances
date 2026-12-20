"""Tests for the GlancesProcesses internal cache eviction."""

import pytest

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


# GHSA-hc9m-hfrw-vxm9: [processlist] disable_stats must also apply to the
# cached attributes (cmdline, username), on every refresh, not only the first.


@pytest.fixture
def secret_proc():
    import subprocess
    import sys

    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', '--password=FAKE_SECRET'])
    yield p
    p.kill()
    p.wait()


def _refresh_twice(processes):
    # First refresh fills the cache, the second one goes through the cached path
    processes.update()
    return {p['pid']: p for p in processes.update()}


@pytest.mark.parametrize('disabled', [['cmdline'], ['username'], ['cmdline', 'username']])
def test_disabled_cached_stats_never_collected(processes, secret_proc, disabled):
    processes.disable_stats = disabled
    procs = _refresh_twice(processes)
    assert secret_proc.pid in procs
    for stat in disabled:
        assert all(stat not in p for p in procs.values()), stat
        assert all(stat not in c for c in processes.processlist_cache.values()), stat
    # psutil's as_dict(attrs=[]) returns every field: environ must never leak
    assert all('environ' not in p for p in procs.values())


def test_enabled_cached_stats_still_collected(processes, secret_proc):
    procs = _refresh_twice(processes)
    assert 'FAKE_SECRET' in ' '.join(procs[secret_proc.pid]['cmdline'])
    assert 'username' in procs[secret_proc.pid]


def test_all_cached_stats_disabled_new_process_leaks_nothing(processes):
    # A process born between two refreshes goes through the cached path with an
    # empty attrs list: psutil's as_dict(attrs=[]) would return environ, cmdline...
    import subprocess
    import sys

    processes.disable_stats = ['cmdline', 'username']
    processes.update()
    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', '--password=FAKE_SECRET'])
    try:
        procs = {i['pid']: i for i in processes.update()}
    finally:
        p.kill()
        p.wait()
    assert p.pid in procs
    for leaked in ('environ', 'cmdline', 'username'):
        assert leaked not in procs[p.pid]
