"""Tests for SystemV AMP failure handling and recovery."""

from argparse import Namespace

import pytest

import glances.amps.systemv as systemv_amp

SERVICE_CMD = 'service --status-all --secret=private-token'
SERVICE_OUTPUT = ' [ + ]  cron\n [ - ]  rsync\n [ ? ]  hwclock.sh\n'
HEALTHY = 'Services\nrunning: 1\nstopped: 1\nupstart: 1\n'
UNAVAILABLE = 'SystemV status unavailable'


def service_works(*args, **kwargs):
    return SERVICE_OUTPUT


@pytest.fixture
def healthy_amp(monkeypatch):
    """A SystemV AMP which already shows the counts of a working service command."""
    monkeypatch.setattr(systemv_amp, 'secure_popen', service_works)
    amp = systemv_amp.Amp(name='systemv', args=Namespace(disable_config_exec=False))
    amp.configs = {'enable': 'true', 'refresh': '3', 'service_cmd': SERVICE_CMD}
    assert amp.update([]) == HEALTHY
    return amp


@pytest.mark.parametrize(
    'error',
    [
        pytest.param(FileNotFoundError(2, 'No such file or directory', SERVICE_CMD), id='missing command'),
        pytest.param(PermissionError(13, 'Permission denied', SERVICE_CMD), id='permission denied'),
        pytest.param(TypeError('expected str, bytes or os.PathLike object, not NoneType'), id='missing service_cmd'),
    ],
)
def test_a_service_exception_replaces_the_last_counts(monkeypatch, healthy_amp, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(systemv_amp, 'secure_popen', fail)

    # The result is public: it must not hold the command, unlike the exception
    assert healthy_amp.update([]) == UNAVAILABLE
    assert healthy_amp.result() == UNAVAILABLE


@pytest.mark.parametrize(
    'error_output',
    [
        pytest.param('Glances error: command timeout after 3s', id='timeout'),
        pytest.param('Glances error: Only one file redirection allowed', id='redirect error'),
    ],
)
def test_a_secure_popen_error_string_replaces_the_last_counts(monkeypatch, healthy_amp, error_output):
    monkeypatch.setattr(systemv_amp, 'secure_popen', lambda *args, **kwargs: error_output)

    assert healthy_amp.update([]) == UNAVAILABLE
    assert healthy_amp.result() == UNAVAILABLE


def test_the_counts_come_back_when_service_works_again(monkeypatch, healthy_amp):
    def fail(*args, **kwargs):
        raise FileNotFoundError(2, 'No such file or directory', SERVICE_CMD)

    monkeypatch.setattr(systemv_amp, 'secure_popen', fail)
    assert healthy_amp.update([]) == UNAVAILABLE

    monkeypatch.setattr(systemv_amp, 'secure_popen', service_works)
    assert healthy_amp.update([]) == HEALTHY
