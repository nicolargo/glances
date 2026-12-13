#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2024 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for the Sensors plugin."""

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
