"""Tests for the SystemV AMP parsing of the `service --status-all` output."""

import sys
from argparse import Namespace

import pytest

from glances.amps.systemv import Amp

pytestmark = pytest.mark.skipif(sys.platform.startswith('win'), reason='needs a POSIX shell')

# As /usr/sbin/service on Debian and Ubuntu: the unknown services go to stderr
SERVICE = """#!/bin/sh
echo " [ + ]  cron"
echo " [ ? ]  hwclock.sh" 1>&2
echo " [ - ]  rsync"
echo " [ + ]  ssh"
"""


@pytest.mark.parametrize('disable_config_exec', [False, True])
def test_unknown_services_do_not_hide_the_others(tmp_path, disable_config_exec):
    service = tmp_path / 'service'
    service.write_text(SERVICE)
    service.chmod(0o755)
    amp = Amp(name='systemv', args=Namespace(disable_config_exec=disable_config_exec))
    amp.configs['service_cmd'] = f'{service} --status-all'

    assert amp.update([]) == 'Services\nrunning: 2\nstopped: 1\nupstart: 1\n'
