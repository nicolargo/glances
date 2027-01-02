#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2022 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Battery plugin."""

from pathlib import Path

import psutil

from glances.globals import LINUX
from glances.logger import logger

# Batinfo library (optional; Linux-only)
if LINUX:
    batinfo_tag = True
    try:
        import batinfo
    except ImportError:
        logger.debug("batinfo library not found. Fallback to psutil.")
        batinfo_tag = False
else:
    batinfo_tag = False

# PsUtil Sensors_battery available on Linux, Windows, FreeBSD, macOS
psutil_tag = True
try:
    psutil.sensors_battery()
except Exception as e:
    logger.error(f"Cannot grab battery status {e}.")
    psutil_tag = False


POWER_SUPPLY = Path("/sys/class/power_supply")


def _battery_watts(battery: Path) -> float:
    """Linux reports power in µW, current in µA and voltage in µV."""
    try:
        return int((battery / "power_now").read_text()) / 1_000_000
    except (OSError, ValueError):
        current = int((battery / "current_now").read_text())
        voltage = int((battery / "voltage_now").read_text())
        return current * voltage / 1_000_000_000_000


def battery_power() -> list[dict]:
    """Read Linux battery power independently of the capacity backend."""
    if not LINUX:
        return []
    rows = []
    batteries = 0
    for supply in POWER_SUPPLY.glob("*"):
        try:
            if (supply / "type").read_text().strip() != "Battery":
                continue
            batteries += 1
            watts = _battery_watts(supply)
        except (OSError, ValueError):
            # The supply may disappear between reads or lack an instantaneous measurement.
            continue
        rows.append({"label": f"{supply.name} Power", "unit": "W", "value": watts})
    if batteries == 1 and rows:
        rows[0]["label"] = "Power"
    return rows


class GlancesGrabBat:
    """Get batteries stats using the batinfo library."""

    def __init__(self):
        """Init batteries stats."""
        self.bat_list = []
        self.bat = None

        if batinfo_tag:
            try:
                self.bat = batinfo.batteries()
            except OSError as e:
                # No /sys/class/power_supply, e.g. in a container on Synology DSM
                logger.debug(f"Cannot grab battery status with batinfo {e}.")
        elif psutil_tag:
            self.bat = psutil

    def update(self):
        """Update the stats."""
        self.bat_list = []
        if self.bat is None:
            return
        if batinfo_tag:
            # Use the batinfo lib to grab the stats
            # Compatible with multiple batteries
            self.bat.update()
            # Batinfo support multiple batteries
            # ... so take it into account (see #1920)
            # self.bat_list = [{
            #     'label': 'Battery',
            #     'value': self.battery_percent,
            #     'unit': '%'}]
            for b in self.bat.stat:
                self.bat_list.append(
                    {
                        'label': 'BAT {}'.format(b.path.split('/')[-1]),
                        'value': b.capacity,
                        'unit': '%',
                        'status': b.status,
                    }
                )
        elif psutil_tag:
            bat = self.bat.sensors_battery()
            if bat is not None and hasattr(bat, 'percent'):
                # Use psutil to grab the stats
                # Give directly the battery percent
                self.bat_list = [
                    {
                        'label': 'Battery',
                        'value': int(bat.percent),
                        'unit': '%',
                        'status': 'Charging' if bat.power_plugged else 'Discharging',
                    }
                ]

    def get(self):
        """Get the stats."""
        return self.bat_list

    @property
    def battery_percent(self):
        """Get batteries capacity percent."""
        if not batinfo_tag or self.bat is None or not self.bat.stat:
            return []

        # Init the b_sum (sum of percent)
        # and Loop over batteries (yes a computer could have more than 1 battery)
        b_sum = 0
        for b in self.bat.stat:
            try:
                b_sum += int(b.capacity)
            except ValueError:
                return []

        # Return the global percent
        return int(b_sum / len(self.bat.stat))
