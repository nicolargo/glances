"""Tests for the default AMP when its command cannot run."""

from argparse import Namespace

from glances.amps.default import Amp as DefaultAmp


def test_a_command_that_cannot_start_sets_the_error_as_result():
    amp = DefaultAmp(name='foo', args=Namespace(disable_config_exec=False))
    amp.configs = {'enable': 'true', 'refresh': '3', 'command': 'glances-no-such-command status'}

    result = amp.update([])

    # Windows reports [WinError 2] and leaves the command name out
    assert result.startswith(('[Errno 2]', '[WinError 2]'))
    assert amp.result() == result
