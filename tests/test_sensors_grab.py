#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2024 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for the Sensors plugin."""

import warnings

import pytest

from glances.globals import LINUX
from glances.plugins.sensors.grab import GlancesGrabSensors


@pytest.mark.skipif(not LINUX, reason="GlancesGrabSensors only fully works on Linux")
class TestGlancesGrabSensors:
    """Test GlancesGrabSensors class."""

    def test_cpu_temp_sensor_init(self):
        """Test CPU temperature sensor initialization."""
        sensor_def = {'type': 'temperature_core', 'unit': 'C'}
        try:
            sensor = GlancesGrabSensors(sensor_def)
            # init may be True or False depending on hardware
            assert hasattr(sensor, 'init')
        except Exception as e:
            # May fail on systems without temperature sensors
            print(f"Sensor init failed: {e}")

    def test_fan_speed_sensor_init(self):
        """Test fan speed sensor initialization."""
        sensor_def = {'type': 'fan_speed', 'unit': 'R'}
        try:
            sensor = GlancesGrabSensors(sensor_def)
            assert hasattr(sensor, 'init')
        except Exception as e:
            # May fail on systems without fan sensors
            print(f"Sensor init failed: {e}")

    def test_sensor_update_returns_list(self):
        """Test that sensor update returns a list."""
        sensor_def = {'type': 'temperature_core', 'unit': 'C'}
        try:
            sensor = GlancesGrabSensors(sensor_def)
            if sensor.init:
                result = sensor.update()
                assert isinstance(result, list)
        except Exception as e:
            # May fail on systems without sensors
            print(f"Sensor init failed: {e}")


def test_sensor_labels_keep_existing_suffix_order(monkeypatch):
    """Existing numbered and blank labels keep their order across chips."""
    from types import SimpleNamespace

    import glances.plugins.sensors.grab as grab_mod

    def feature(label):
        return SimpleNamespace(label=label, current=40, high=None, critical=None)

    chips = {
        'chip_a': [feature('temperature'), feature('temperature 2')],
        'chip_b': [feature('temperature'), feature('temperature')],
        'chip_c': [feature('temperature 1'), feature('temperature')],
        'chip_d': [feature(''), feature('chip_d 0')],
    }
    monkeypatch.setattr(grab_mod.psutil, 'sensors_temperatures', lambda: chips, raising=False)

    stats = GlancesGrabSensors({'type': 'temperature_core', 'unit': 'C'}).update()

    assert [sensor['label'] for sensor in stats] == [
        'temperature',
        'temperature 2',
        'temperature 1',
        'temperature 3',
        'temperature 1 1',
        'temperature 4',
        'chip_d 0',
        'chip_d 0 1',
    ]


def test_labels_stay_unique_across_chips(monkeypatch):
    """A label used by several chips is numbered once per sensor: it is the primary key of the plugin."""
    from types import SimpleNamespace

    import glances.plugins.sensors.grab as grab_mod

    # The Linux sfp driver registers one chip per module, all with the same label
    chips = {
        name: [SimpleNamespace(label='temperature', current=current, high=None, critical=None)]
        for name, current in (('sfp_1', 40), ('sfp_2', 41), ('sfp_3', 42), ('sfp_4', 43))
    }
    monkeypatch.setattr(grab_mod.psutil, 'sensors_temperatures', lambda: chips, raising=False)

    stats = GlancesGrabSensors({'type': 'temperature_core', 'unit': 'C'}).update()

    assert [(s['label'], s['value']) for s in stats] == [
        ('temperature', 40),
        ('temperature 1', 41),
        ('temperature 2', 42),
        ('temperature 3', 43),
    ]


def test_temperature_sensor_warning_filter_does_not_escape(monkeypatch):
    """Only psutil's known OSError warning is hidden while reading temperatures."""
    import glances.plugins.sensors.grab as grab_mod

    def temperatures():
        warnings.warn("ignoring OSError(5, 'sensor unavailable')", RuntimeWarning)
        warnings.warn('other sensor warning', UserWarning)
        return {}

    monkeypatch.setattr(grab_mod.psutil, 'sensors_temperatures', temperatures, raising=False)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        sensor = GlancesGrabSensors({'type': 'temperature_core', 'unit': 'C'})
        sensor.update()
        warnings.warn('later warning', UserWarning)

    assert [str(warning.message) for warning in caught] == [
        'other sensor warning',
        'other sensor warning',
        'later warning',
    ]


def test_batpercent_queries_sensors_battery_once(monkeypatch):
    """GlancesGrabBat.update should query sensors_battery() once per refresh."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    import glances.plugins.sensors.sensor.glances_batpercent as bat_mod

    monkeypatch.setattr(bat_mod, 'batinfo_tag', False)
    monkeypatch.setattr(bat_mod, 'psutil_tag', True)

    fake_bat = SimpleNamespace(percent=85.7, power_plugged=True)
    mock_psutil = SimpleNamespace(sensors_battery=Mock(return_value=fake_bat))

    grab = bat_mod.GlancesGrabBat()
    grab.bat = mock_psutil
    grab.update()

    mock_psutil.sensors_battery.assert_called_once()
    assert grab.get() == [
        {
            'label': 'Battery',
            'value': 85,
            'unit': '%',
            'status': 'Charging',
        }
    ]


def test_batpercent_handles_none_battery(monkeypatch):
    """GlancesGrabBat.update should handle sensors_battery() returning None."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    import glances.plugins.sensors.sensor.glances_batpercent as bat_mod

    monkeypatch.setattr(bat_mod, 'batinfo_tag', False)
    monkeypatch.setattr(bat_mod, 'psutil_tag', True)

    mock_psutil = SimpleNamespace(sensors_battery=Mock(return_value=None))

    grab = bat_mod.GlancesGrabBat()
    grab.bat = mock_psutil
    grab.update()

    mock_psutil.sensors_battery.assert_called_once()
    assert grab.get() == []
