"""Tests for the default AMP summary of the matching processes."""

from argparse import Namespace

import pytest

from glances.amps.default import Amp as DefaultAmp


def test_summary_skips_a_stat_psutil_could_not_read():
    # Glances reads processes with ad_value=None: on macOS the CPU and memory
    # of a system process are None for a user without privileges.
    amp = DefaultAmp(name='kernel', args=Namespace(disable_config_exec=False))
    amp.configs = {'enable': 'true', 'refresh': '3'}

    amp.update(
        [
            {'pid': 0, 'cpu_percent': None, 'memory_percent': None},
            {'pid': 1, 'cpu_percent': 1.5, 'memory_percent': 2.0},
        ]
    )

    assert amp.result() == 'CPU: 1.5% | MEM: 2.0%'


@pytest.mark.parametrize(
    'one_line, expected',
    [('true', 'count = 5 max = 65536'), ('false', 'count = 5\nmax = 65536')],
)
def test_one_line_keeps_the_lines_of_a_command_apart(monkeypatch, one_line, expected):
    monkeypatch.setattr('glances.amps.default.secure_popen', lambda *args, **kwargs: 'count = 5\nmax = 65536\n')
    amp = DefaultAmp(name='conntrack', args=Namespace(disable_config_exec=False))
    amp.configs = {'enable': 'true', 'refresh': '30', 'one_line': one_line, 'command': 'sysctl'}

    assert amp.update([]) == expected
