#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for the stats of the Windows processes, read at once (issue #3046)."""

import ctypes
import os
import subprocess
import sys
import threading
import time

import psutil
import pytest

from glances.globals import WINDOWS

if not WINDOWS:
    pytest.skip('Windows only', allow_module_level=True)

from glances import processes_windows
from glances.processes import GlancesProcesses
from glances.processes_windows import FIELDS, ProcessTable

ATTRS = ['status', 'num_threads', 'cpu_percent', 'memory_percent', 'cpu_times', 'io_counters', 'memory_info']


@pytest.fixture
def table():
    return ProcessTable()


@pytest.fixture
def processes(monkeypatch):
    """An engine which only sees the process of the test."""
    monkeypatch.setattr(psutil, 'process_iter', lambda: iter([psutil.Process()]))
    return GlancesProcesses()


def test_the_stats_of_the_table_are_not_asked_to_psutil(processes, monkeypatch):
    asked = set()
    as_dict = psutil.Process.as_dict

    def spy(self, attrs, ad_value=None):
        asked.update(attrs)
        return as_dict(self, attrs, ad_value)

    monkeypatch.setattr(psutil.Process, 'as_dict', spy)
    processes.update()
    assert 'name' in asked and not asked & set(ATTRS)
    me = processes.get_stats(os.getpid())
    assert me['status'] == 'R'
    assert me['num_threads'] >= 1
    assert me['memory_info']['rss'] > 0


def test_the_stats_are_the_ones_of_psutil(table):
    me = psutil.Process()
    before = me.as_dict(ATTRS)
    stats = table.read(ATTRS)[os.getpid()]
    after = me.as_dict(ATTRS)
    assert list(stats) == ATTRS
    assert stats['status'] == after['status']
    assert before['num_threads'] <= stats['num_threads'] <= after['num_threads']
    assert stats['memory_percent'] == pytest.approx(after['memory_percent'], rel=0.1)
    for attr in FIELDS:
        assert stats[attr]._fields == after[attr]._fields
    for attr in ('cpu_times', 'io_counters'):
        # The last digit of the CPU times depends on how the seconds are computed
        assert all(a - 1e-6 <= b <= c + 1e-6 for a, b, c in zip(before[attr], stats[attr], after[attr]))
    assert stats['memory_info'] == pytest.approx(after['memory_info'], rel=0.1)


def test_only_the_requested_stats_are_returned(table):
    assert set(table.read(['pid', 'name', 'status'])[os.getpid()]) == {'status'}


def test_cpu_percent_is_computed_since_the_last_read(table):
    me = psutil.Process()
    assert table.read(ATTRS)[os.getpid()]['cpu_percent'] == me.cpu_percent() == 0.0
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        pass
    assert table.read(ATTRS)[os.getpid()]['cpu_percent'] == pytest.approx(me.cpu_percent(), abs=10)


def test_cpu_percent_of_a_new_process_with_the_same_pid(table):
    table.read(ATTRS)
    table.cpu_old = {(pid, created - 1): -10 for pid, created in table.cpu_old}
    time.sleep(0.1)
    assert table.read(ATTRS)[os.getpid()]['cpu_percent'] == 0.0


def test_a_suspended_process_is_stopped(table):
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    try:
        process = psutil.Process(child.pid)
        assert table.read(ATTRS)[child.pid]['status'] == process.status() == psutil.STATUS_RUNNING
        process.suspend()
        deadline = time.monotonic() + 10
        while process.status() != psutil.STATUS_STOPPED and time.monotonic() < deadline:
            time.sleep(0.05)
        assert table.read(ATTRS)[child.pid]['status'] == process.status() == psutil.STATUS_STOPPED
    finally:
        child.kill()
        child.wait()


def test_the_buffer_grows(table):
    table.size = 16
    assert os.getpid() in table.read(ATTRS)


def test_psutil_is_used_if_the_table_can_not_be_read(processes, monkeypatch):
    monkeypatch.setattr(processes.process_table, 'query', lambda *args: 0xC0000022)  # STATUS_ACCESS_DENIED
    assert processes.process_table.read(ATTRS) == {}
    processes.update()
    assert processes.get_stats(os.getpid())['num_threads'] >= 1


@pytest.mark.parametrize('content', [0x00, 0xFF])
def test_psutil_is_used_if_the_table_is_garbage(table, content):
    table.query = lambda kind, buffer, size, returned: ctypes.memset(buffer, content, size) and 0
    assert table.read(ATTRS) == {}


@pytest.mark.parametrize('name', ['ProcessInformation', 'ThreadInformation'])
def test_psutil_is_used_if_the_layout_of_the_table_changes(table, monkeypatch, name):
    class Longer(getattr(processes_windows, name)):
        _fields_ = [('NewField', ctypes.c_int64)]

    monkeypatch.setattr(processes_windows, name, Longer)
    stop = threading.Event()
    threading.Thread(target=stop.wait).start()
    try:
        assert table.read(ATTRS) == {}
    finally:
        stop.set()


def test_psutil_is_used_for_a_named_tuple_with_an_unknown_field(monkeypatch):
    monkeypatch.delitem(FIELDS['memory_info'], 'rss')
    assert set(ATTRS) - set(ProcessTable().read(ATTRS)[os.getpid()]) == {'memory_info'}
