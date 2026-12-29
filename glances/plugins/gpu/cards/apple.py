#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Apple Silicon GPU Extension for Glances' GPU plugin.

Reads GPU utilization and unified memory usage on macOS via
``/usr/sbin/ioreg -a -r -d 1 -c IOAccelerator`` (no root required).
Temperature and fan speed are not exposed without root.
"""

from __future__ import annotations

import plistlib
import subprocess  # nosec B404 - only runs the fixed ioreg command
from xml.parsers.expat import ExpatError

import psutil

from glances.globals import MACOS
from glances.logger import logger

IOREG_PATH: str = '/usr/sbin/ioreg'
IOREG_ARGS: tuple[str, ...] = (IOREG_PATH, '-a', '-r', '-d', '1', '-c', 'IOAccelerator')
IOREG_TIMEOUT: float = 2.0


class AppleGPU:
    """Apple Silicon GPU card class (macOS IOAccelerator via ioreg)."""

    # Temperature is not exposed without root, so the sensors plugin cannot hide it.
    TEMPERATURE_IN_SENSORS = False

    def __init__(self):
        """Init Apple GPU card class."""
        # None until first probe on macOS; False skips ioreg on subsequent refreshes.
        self._available: bool | None = None if MACOS else False

    def exit(self):
        """Close Apple GPU class."""

    def get_device_stats(self) -> list[dict]:
        """Get Apple Silicon GPU stats."""
        if self._available is False:
            return []

        accelerators = get_apple_accelerators()
        if accelerators is None:
            return []
        if self._available is None:
            self._available = bool(accelerators)
        if not accelerators:
            return []

        total_mem = _get_total_memory()
        stats = []
        for index, entry in enumerate(accelerators):
            perf = entry.get('PerformanceStatistics')
            if not isinstance(perf, dict):
                perf = {}
            stats.append(
                {
                    'key': 'gpu_id',
                    'gpu_id': f'apple{index}',
                    'name': entry['model'],
                    'mem': _compute_mem_percent(perf, total_mem),
                    'proc': _get_proc_percent(perf),
                    'temperature': None,
                    'fan_speed': None,
                }
            )
        return stats


def get_apple_accelerators() -> list[dict] | None:
    """Run ioreg and return Apple IOAccelerator entries, or None if the probe failed."""
    try:
        result = subprocess.run(  # nosec B603 - constant arguments, no shell
            list(IOREG_ARGS),
            capture_output=True,
            check=False,
            timeout=IOREG_TIMEOUT,
        )
    except FileNotFoundError as exc:
        logger.debug(f'Apple GPU: ioreg not found: {exc}')
        return []
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug(f'Apple GPU: ioreg failed: {exc}')
        return None

    if result.returncode != 0:
        logger.debug(f'Apple GPU: ioreg exited with status {result.returncode}')
        return None
    if not result.stdout or not result.stdout.strip():
        return []

    try:
        data = plistlib.loads(result.stdout)
    except (plistlib.InvalidFileException, ExpatError, ValueError, TypeError) as exc:
        logger.debug(f'Apple GPU: failed to parse ioreg plist: {exc}')
        return None

    return parse_accelerators(data)


def parse_accelerators(data: object) -> list[dict]:
    """Filter parsed ioreg plist data to Apple GPU accelerator dicts."""
    if not isinstance(data, list):
        return []
    return [
        entry
        for entry in data
        if isinstance(entry, dict) and isinstance(entry.get('model'), str) and entry['model'].startswith('Apple')
    ]


def _get_total_memory() -> int | None:
    """Return total physical RAM in bytes, or None on error."""
    try:
        total = psutil.virtual_memory().total
    except Exception as exc:  # noqa: BLE001
        logger.debug(f'Apple GPU: failed to read total memory: {exc}')
        return None
    if isinstance(total, bool) or not isinstance(total, (int, float)) or total <= 0:
        return None
    return int(total)


def _compute_mem_percent(perf: dict, total_mem: int | None) -> int | None:
    """Return GPU memory usage as a percentage of unified physical RAM."""
    if total_mem is None or total_mem <= 0:
        return None
    used = perf.get('In use system memory')
    if isinstance(used, bool) or not isinstance(used, (int, float)) or used < 0:
        return None
    return max(0, min(100, round(used / total_mem * 100)))


def _get_proc_percent(perf: dict) -> int | None:
    """Return GPU utilization percentage from PerformanceStatistics."""
    value = perf.get('Device Utilization %')
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0, min(100, round(value)))
