#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2026 snowyukitty
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""GPU telemetry must not depend on hwmon device numbering."""

import pytest

from glances.plugins.gpu.cards import amd, arm


@pytest.mark.parametrize('index', [0, 9, 10, 123])
@pytest.mark.parametrize('backend', [amd, arm], ids=['amd', 'arm'])
def test_temperature_hwmon_index(tmp_path, index, backend):
    card = tmp_path / 'card0'
    device = card / 'device'
    hwmon = device / 'hwmon' / f'hwmon{index}'
    hwmon.mkdir(parents=True)
    (hwmon / 'temp1_input').write_text('40000')
    (hwmon / 'temp2_input').write_text('60000')

    assert backend.get_temperature(str(device if backend is amd else card)) == 50  # nosec B101


@pytest.mark.parametrize('index', [0, 9, 10, 123])
@pytest.mark.parametrize('integrated', [False, True], ids=['discrete', 'integrated'])
def test_amd_memory_hwmon_index(tmp_path, index, integrated):
    device = tmp_path / 'card0' / 'device'
    hwmon = device / 'hwmon' / f'hwmon{index}'
    hwmon.mkdir(parents=True)
    (device / 'gpu_busy_percent').write_text('10')
    (device / 'mem_info_vram_total').write_text('100')
    (device / 'mem_info_vram_used').write_text('20')
    (device / 'mem_info_gtt_total').write_text('300')
    (device / 'mem_info_gtt_used').write_text('180')
    if integrated:
        (hwmon / 'in1_input').write_text('900')

    stats = amd.AmdGPU(drm_root_folder=str(tmp_path)).get_device_stats()

    assert len(stats) == 1  # nosec B101
    assert stats[0]['mem'] == (50 if integrated else 20)  # nosec B101
    assert stats[0]['proc'] == 10  # nosec B101


@pytest.mark.parametrize('backend', [amd, arm], ids=['amd', 'arm'])
def test_temperature_without_hwmon(tmp_path, backend):
    assert backend.get_temperature(str(tmp_path)) is None  # nosec B101


def test_amd_temperature_skips_unreadable_and_invalid_sensors(tmp_path, monkeypatch):
    device = tmp_path / 'card0' / 'device'
    hwmon = device / 'hwmon' / 'hwmon0'
    hwmon.mkdir(parents=True)
    (hwmon / 'temp1_input').write_text('50000')
    (hwmon / 'temp2_input').write_text('')
    (hwmon / 'temp3_input').write_text('not-a-number')
    (hwmon / 'temp4_input').write_text('70000')
    unreadable = hwmon / 'temp5_input'
    unreadable.write_text('90000')

    orig_read_file = amd.read_file

    def fake_read_file(*segments):
        if segments[-1].endswith('temp5_input'):
            return None
        return orig_read_file(*segments)

    monkeypatch.setattr(amd, 'read_file', fake_read_file)

    assert amd.get_temperature(str(device)) == 60  # nosec B101


def test_amd_temperature_returns_none_when_all_sensors_unreadable(tmp_path):
    device = tmp_path / 'card0' / 'device'
    hwmon = device / 'hwmon' / 'hwmon0'
    hwmon.mkdir(parents=True)
    (hwmon / 'temp1_input').write_text('')
    (hwmon / 'temp2_input').write_text('invalid')

    assert amd.get_temperature(str(device)) is None  # nosec B101
