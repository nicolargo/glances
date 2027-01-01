#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for the status letter of a process (S column, see docs/aoa/ps.rst)."""

import psutil
import pytest

from glances.processes import GlancesProcesses


@pytest.mark.parametrize(
    'status, letter',
    [
        (psutil.STATUS_RUNNING, 'R'),
        (psutil.STATUS_SLEEPING, 'S'),
        (psutil.STATUS_DISK_SLEEP, 'D'),
        (psutil.STATUS_ZOMBIE, 'Z'),
        (psutil.STATUS_STOPPED, 'T'),
        (psutil.STATUS_TRACING_STOP, 'T'),
        (psutil.STATUS_IDLE, 'I'),
    ],
)
def test_status_letter(status, letter):
    proc = GlancesProcesses().get_pid_time_and_status(1.0, {'pid': 1, 'status': status})

    assert proc['status'] == letter


def test_status_letter_of_a_process_without_status():
    proc = GlancesProcesses().get_pid_time_and_status(1.0, {'pid': 1})

    assert proc['status'] == '?'
