#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2026 Glances contributors
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Intel GPU temperature with runtime power management (issue #4073)."""

import pytest

from glances.plugins.gpu.cards import intel


@pytest.fixture
def card(tmp_path, monkeypatch):
    """A discrete card, with the reads of its temperature and a clock to move."""
    device = tmp_path / 'card0' / 'device'
    hwmon = device / 'hwmon' / 'hwmon0'
    hwmon.mkdir(parents=True)
    (device / 'power').mkdir()
    (tmp_path / 'card0' / intel.PCI_ACT_FRQ_MHZ).write_text('0')

    class Card:
        now = 1000.0
        reads = 0
        gpu = None

        def set(self, status=None, control='auto', celsius=50):
            (hwmon / 'temp1_input').write_text(str(celsius * 1000))
            (device / 'power' / 'control').write_text(control)
            if status is not None:
                (device / 'power' / 'runtime_status').write_text(status)

        def temperature(self):
            return self.gpu.get_device_stats()[0]['temperature']

    card = Card()
    read_file = intel.read_file

    def count_reads(*path):
        card.reads += path[-1] == 'temp1_input'
        return read_file(*path)

    monkeypatch.setattr(intel, 'LINUX', True)
    monkeypatch.setattr(intel, 'read_file', count_reads)
    monkeypatch.setattr(intel.time, 'monotonic', lambda: card.now)
    card.gpu = intel.IntelGPU(drm_root_folder=str(tmp_path), proc_root_folder=str(tmp_path / 'proc'))
    return card


@pytest.mark.parametrize('status', ['suspended', 'suspending'])
def test_suspended_card_is_not_read(card, status):
    card.set(status)
    assert card.temperature() is None
    assert card.reads == 0


def test_active_card_is_read_once_per_interval(card):
    card.set('active', celsius=50)
    assert card.temperature() == 50
    card.set('active', celsius=60)
    card.now += intel.TEMPERATURE_REFRESH - 1
    assert card.temperature() == 50
    assert card.reads == 1
    card.now += 1
    assert card.temperature() == 60
    assert card.reads == 2


def test_temperature_comes_back_after_the_card_resumes(card):
    card.set('active', celsius=70)
    assert card.temperature() == 70
    card.set('suspended')
    assert card.temperature() is None
    card.set('active', celsius=40)
    assert card.temperature() == 40


@pytest.mark.parametrize(('status', 'control'), [(None, 'auto'), ('unsupported', 'auto'), ('active', 'on')])
def test_card_which_never_suspends_is_read_every_time(card, status, control):
    card.set(status, control, celsius=50)
    assert card.temperature() == 50
    card.set(status, control, celsius=60)
    assert card.temperature() == 60
