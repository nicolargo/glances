#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Read the stats of all the Windows processes at once (issue #3046).

To get the status of one process, psutil reads the table of all the processes, and it reads it
again to get the number of threads. So the cost of a refresh of the process list grows with the
square of the number of processes. Here the table is read once per refresh, with the same system
call.

This module can be removed when psutil reads the table once for all the processes, see
https://github.com/giampaolo/psutil/issues/2463
"""

import ctypes
import os
import time
from ctypes import c_int64, c_long, c_size_t, c_ulong, c_ushort, c_void_p
from operator import attrgetter

import psutil

SYSTEM_PROCESS_INFORMATION = 5
STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
# ThreadState and WaitReason of a suspended thread
WAITING = 5
SUSPENDED = 5


class ThreadInformation(ctypes.Structure):
    """SYSTEM_THREAD_INFORMATION."""

    _fields_ = [
        ('KernelTime', c_int64),
        ('UserTime', c_int64),
        ('CreateTime', c_int64),
        ('WaitTime', c_ulong),
        ('StartAddress', c_void_p),
        ('ClientId', c_void_p * 2),
        ('Priority', c_long),
        ('BasePriority', c_long),
        ('ContextSwitches', c_ulong),
        ('ThreadState', c_ulong),
        ('WaitReason', c_ulong),
    ]


class ProcessInformation(ctypes.Structure):
    """SYSTEM_PROCESS_INFORMATION, followed in the table by the threads of the process."""

    _fields_ = [
        ('NextEntryOffset', c_ulong),
        ('NumberOfThreads', c_ulong),
        ('WorkingSetPrivateSize', c_int64),
        ('HardFaultCount', c_ulong),
        ('NumberOfThreadsHighWatermark', c_ulong),
        ('CycleTime', c_int64),
        ('CreateTime', c_int64),
        ('UserTime', c_int64),
        ('KernelTime', c_int64),
        ('ImageNameLength', c_ushort),
        ('ImageNameMaximumLength', c_ushort),
        ('ImageNameBuffer', c_void_p),
        ('BasePriority', c_long),
        ('UniqueProcessId', c_void_p),
        ('InheritedFromUniqueProcessId', c_void_p),
        ('HandleCount', c_ulong),
        ('SessionId', c_ulong),
        ('UniqueProcessKey', c_size_t),
        ('PeakVirtualSize', c_size_t),
        ('VirtualSize', c_size_t),
        ('PageFaultCount', c_ulong),
        ('PeakWorkingSetSize', c_size_t),
        ('WorkingSetSize', c_size_t),
        ('QuotaPeakPagedPoolUsage', c_size_t),
        ('QuotaPagedPoolUsage', c_size_t),
        ('QuotaPeakNonPagedPoolUsage', c_size_t),
        ('QuotaNonPagedPoolUsage', c_size_t),
        ('PagefileUsage', c_size_t),
        ('PeakPagefileUsage', c_size_t),
        ('PrivatePageCount', c_size_t),
        ('ReadOperationCount', c_int64),
        ('WriteOperationCount', c_int64),
        ('OtherOperationCount', c_int64),
        ('ReadTransferCount', c_int64),
        ('WriteTransferCount', c_int64),
        ('OtherTransferCount', c_int64),
    ]

    # Not available on Windows, psutil returns 0
    children = 0.0

    @property
    def user(self):
        """Return the user time in seconds."""
        return self.UserTime / 1e7

    @property
    def system(self):
        """Return the system time in seconds."""
        return self.KernelTime / 1e7


# Where the fields of the psutil named tuples are in the table
FIELDS = {
    'cpu_times': {'user': 'user', 'system': 'system', 'children_user': 'children', 'children_system': 'children'},
    'io_counters': {
        'read_count': 'ReadOperationCount',
        'write_count': 'WriteOperationCount',
        'read_bytes': 'ReadTransferCount',
        'write_bytes': 'WriteTransferCount',
        'other_count': 'OtherOperationCount',
        'other_bytes': 'OtherTransferCount',
    },
    'memory_info': {
        'rss': 'WorkingSetSize',
        'vms': 'PagefileUsage',
        'num_page_faults': 'PageFaultCount',
        'peak_wset': 'PeakWorkingSetSize',
        'wset': 'WorkingSetSize',
        'peak_paged_pool': 'QuotaPeakPagedPoolUsage',
        'paged_pool': 'QuotaPagedPoolUsage',
        'peak_nonpaged_pool': 'QuotaPeakNonPagedPoolUsage',
        'nonpaged_pool': 'QuotaNonPagedPoolUsage',
        'pagefile': 'PagefileUsage',
        'peak_pagefile': 'PeakPagefileUsage',
        'private': 'PrivatePageCount',
        # psutil 8
        'peak_rss': 'PeakWorkingSetSize',
        'peak_vms': 'PeakPagefileUsage',
    },
}


class ProcessTable:
    """The stats of all the processes, with the types and the values of psutil."""

    def __init__(self):
        """Init the system call, the psutil named tuples and the CPU times of the last read."""
        self.query = ctypes.WinDLL('ntdll').NtQuerySystemInformation
        self.query.restype = c_ulong
        self.size = 2**20
        # The fields depend on the version of psutil. A named tuple with an unknown one is left to psutil.
        self.tuples = {}
        for stat, sources in FIELDS.items():
            kind = type(getattr(psutil.Process(), stat)())
            if set(kind._fields) <= set(sources):
                self.tuples[stat] = (kind, attrgetter(*[sources[field] for field in kind._fields]))
        self.cpu_old = {}
        self.time_old = 0

    def read(self, attrs):
        """Return {pid: {stat: value}} for the stats of attrs which are in the table.

        Return an empty dict if the table can not be read, the stats are then read by psutil.
        """
        buffer = ctypes.create_string_buffer(self.size)
        while (
            error := self.query(SYSTEM_PROCESS_INFORMATION, buffer, len(buffer), None)
        ) == STATUS_INFO_LENGTH_MISMATCH:
            buffer = ctypes.create_string_buffer(2 * len(buffer))
        self.size = len(buffer)
        if error or not is_expected(buffer):
            return {}

        now = time.monotonic()
        elapsed = now - self.time_old
        cpu = {}
        total_memory = psutil.virtual_memory().total
        table = {}
        for process, threads in read_processes(buffer):
            pid = process.UniqueProcessId or 0
            # Windows gives the PID of a dead process to a new one: only its creation time is different
            key = (pid, process.CreateTime)
            cpu[key] = process.user + process.system
            # Same as psutil: a process without any thread is also suspended
            suspended = all((thread.ThreadState, thread.WaitReason) == (WAITING, SUSPENDED) for thread in threads)
            stats = {
                'status': psutil.STATUS_STOPPED if suspended else psutil.STATUS_RUNNING,
                'num_threads': process.NumberOfThreads,
                'cpu_percent': (
                    round((cpu[key] - self.cpu_old[key]) / elapsed * 100, 1) if elapsed and key in self.cpu_old else 0.0
                ),
                'memory_percent': process.WorkingSetSize / total_memory * 100,
            }
            for stat, (kind, values) in self.tuples.items():
                stats[stat] = kind._make(values(process))
            table[pid] = {stat: value for stat, value in stats.items() if stat in attrs}
        self.cpu_old, self.time_old = cpu, now
        return table


def read_processes(buffer):
    """Yield the processes of the table, each one with its threads."""
    offset = 0
    while True:
        process = ProcessInformation.from_buffer(buffer, offset)
        yield process, read_threads(buffer, offset, process)
        if not process.NextEntryOffset:
            break
        offset += process.NextEntryOffset


def read_threads(buffer, offset, process):
    """Yield the threads of a process, they follow it in the table."""
    offset += ctypes.sizeof(ProcessInformation)
    for i in range(process.NumberOfThreads):
        yield ThreadInformation.from_buffer(buffer, offset + i * ctypes.sizeof(ThreadInformation))


def is_expected(buffer):
    """Return True if the table has the layout above: Glances is in it, with its own threads."""
    pid = os.getpid()
    try:
        return any(
            process.UniqueProcessId == pid and all(thread.ClientId[0] == pid for thread in threads)
            for process, threads in read_processes(buffer)
        )
    except (OverflowError, ValueError):
        # Out of the buffer
        return False
