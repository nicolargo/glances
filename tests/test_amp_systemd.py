"""Tests for the Systemd AMP: parsing of the systemctl output, and systemctl failures."""

from argparse import Namespace
from subprocess import CalledProcessError, TimeoutExpired

import pytest

import glances.amps.systemd as systemd_amp

HEADER = 'UNIT LOAD ACTIVE SUB DESCRIPTION\n'
UNITS = (
    'cron.service loaded active running Regular background program processing daemon\n'
    'nginx.service loaded failed failed A high performance web server\n'
    'swap.target loaded active active Swaps\n'
)
LEGEND = (
    '\n'
    'LOAD   = Reflects whether the unit definition was properly loaded.\n'
    'ACTIVE = The high-level unit activation state, i.e. generalization of SUB.\n'
    'SUB    = The low-level unit activation state, values depend on unit type.\n'
)
LEGEND_V255 = (
    '\n'
    'Legend: LOAD   → Reflects whether the unit definition was properly loaded.\n'
    '        ACTIVE → The high-level unit activation state, i.e. generalization of SUB.\n'
    '        SUB    → The low-level unit activation state, values depend on unit type.\n'
    '\n'
)
JOB = 'JOB    = Pending job for the unit.\n'
COUNT = '3 loaded units listed. Pass --all to see loaded but inactive units, too.\n'
HINT = "To show all installed unit files use 'systemctl list-unit-files'.\n"


def run_amp(monkeypatch, output):
    monkeypatch.setattr(systemd_amp, 'check_output', lambda *args, **kwargs: output.encode())
    amp = systemd_amp.Amp(name='systemd', args=Namespace())
    amp.configs = {'enable': 'true', 'refresh': '3', 'systemctl_cmd': 'systemctl --plain'}
    return amp.update([])


@pytest.mark.parametrize(
    'output',
    [
        pytest.param(HEADER + UNITS + LEGEND + '\n' + COUNT + HINT, id='systemd 245 and older'),
        pytest.param(HEADER + UNITS + LEGEND + COUNT + HINT, id='systemd 247 and newer'),
        pytest.param(HEADER + UNITS + LEGEND + JOB + COUNT + HINT, id='pending job'),
        pytest.param(HEADER + UNITS + LEGEND_V255 + COUNT + HINT, id='systemd 255 and newer'),
        pytest.param(HEADER + UNITS + LEGEND + '3 loaded units listed.\n', id='--state, without the hint'),
        pytest.param(UNITS, id='--no-legend'),
    ],
)
def test_every_unit_is_counted_whatever_the_footer(monkeypatch, output):
    assert run_amp(monkeypatch, output) == 'Services\nloaded: 3\nactive: 2\nfailed: 1\n'


def test_a_status_mark_before_the_unit_name_is_skipped(monkeypatch):
    output = (
        '  UNIT LOAD ACTIVE SUB DESCRIPTION\n'
        '  cron.service loaded active running Regular background program processing daemon\n'
        '● nginx.service loaded failed failed A high performance web server\n' + LEGEND + COUNT + HINT
    )

    assert run_amp(monkeypatch, output) == 'Services\nloaded: 2\nactive: 1\nfailed: 1\n'


def test_no_unit_listed_gives_no_count(monkeypatch):
    assert run_amp(monkeypatch, HEADER + '0 loaded units listed.\n') == 'Services\n'


SYSTEMCTL_CMD = 'systemctl --plain --host=admin@private-host'
HEALTHY = 'Services\nloaded: 3\nactive: 2\nfailed: 1\n'
UNAVAILABLE = 'Systemd status unavailable'
FAILURES = [
    pytest.param(CalledProcessError(1, SYSTEMCTL_CMD.split()), id='exit 1'),
    pytest.param(TimeoutExpired(SYSTEMCTL_CMD.split(), 3), id='timeout'),
    pytest.param(FileNotFoundError(2, 'No such file or directory', 'systemctl'), id='missing command'),
]


def systemctl_works(*args, **kwargs):
    return (HEADER + UNITS + LEGEND + COUNT + HINT).encode()


def systemctl_fails(error):
    def fail(*args, **kwargs):
        raise error

    return fail


@pytest.fixture
def healthy_amp(monkeypatch):
    """A Systemd AMP which already shows the units of a working systemctl."""
    monkeypatch.setattr(systemd_amp, 'check_output', systemctl_works)
    amp = systemd_amp.Amp(name='systemd', args=Namespace())
    amp.configs = {'enable': 'true', 'refresh': '3', 'systemctl_cmd': SYSTEMCTL_CMD}
    assert amp.update([]) == HEALTHY
    return amp


@pytest.mark.parametrize('error', FAILURES)
def test_a_systemctl_failure_replaces_the_last_units(monkeypatch, healthy_amp, error):
    monkeypatch.setattr(systemd_amp, 'check_output', systemctl_fails(error))

    # The result is public: it must not hold the command, unlike the exception
    assert healthy_amp.update([]) == UNAVAILABLE
    assert healthy_amp.result() == UNAVAILABLE


@pytest.mark.parametrize('error', FAILURES)
def test_the_units_come_back_when_systemctl_works_again(monkeypatch, healthy_amp, error):
    monkeypatch.setattr(systemd_amp, 'check_output', systemctl_fails(error))
    healthy_amp.update([])

    monkeypatch.setattr(systemd_amp, 'check_output', systemctl_works)

    assert healthy_amp.update([]) == HEALTHY
