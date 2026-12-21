"""Tests for the default AMP summary of the matching processes."""

from argparse import Namespace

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
