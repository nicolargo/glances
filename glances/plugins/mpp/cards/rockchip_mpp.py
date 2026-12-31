#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Rockchip MPP (Media Process Platform) extension for Glances' MPP plugin.

Reads hardware encoder/decoder/jpeg engine stats from:

/proc/mpp_service/
├── load                # Per-engine load & utilization (requires load_interval)
├── load_interval       # Polling interval in ms (must be set > 0 first)
├── sessions-summary    # Active sessions with PID, device, memory, codec info
├── supports-device     # Available HW devices (RKVDEC, RKVENC, RKJPEGD)
├── rkvdec0/            # Decoder node
├── rkvenc0/            # Encoder node
│   └── sessions-info   # Per-session codec detail table
└── jpegd/              # JPEG decoder node

Tested on: Rockchip RV1126B-P

Glances never writes to ``/proc``. The kernel only reports engine load once
``/proc/mpp_service/load_interval`` is non-zero, which the operator must set
themselves — see ``docs/aoa/mpp.rst``. Until then this card correctly
reports no engines.
"""

import os
import re
from collections import Counter

from glances.logger import logger
from glances.plugins.mpp.cards.mpp import MPPStats

# Map device-tree address prefixes to engine types
_ENGINE_TYPES = {
    'rkvenc': 'enc',
    'rkvdec': 'dec',
    'jpegd': 'jpeg',
}


class RockchipMPP:
    """Rockchip MPP card class."""

    def __init__(self, mpp_root_folder: str = '/'):
        """Init Rockchip MPP card class."""
        self.mpp_root_folder = mpp_root_folder
        self.proc_path = os.path.join(self.mpp_root_folder, 'proc', 'mpp_service')
        self._available = os.path.isdir(self.proc_path)

        logger.debug(f"Rockchip MPP proc path: {self.proc_path} (available: {self._available})")

    def is_available(self) -> bool:
        """Check if Rockchip MPP service is available."""
        return self._available

    def disable(self):
        """Disable Rockchip MPP class."""
        self._available = False

    def exit(self):
        """Close Rockchip MPP class."""

    def _read_file(self, path: str) -> str | None:
        """Safely read a file and return its content stripped."""
        try:
            if os.path.exists(path):
                with open(path) as f:
                    return f.read().strip('\x00').strip()
        except (OSError, PermissionError) as e:
            logger.debug(f"MPP - Error reading {path}: {e}")
        return None

    def get_stats(self) -> list[dict]:
        """Get stats for all MPP engines.

        Returns a list of dicts (one per engine).
        """
        if not self._available:
            return []

        # Parse per-engine load
        engines = self._parse_load()

        # Count active sessions per engine
        self._count_sessions(engines)

        return [e.__dict__ for e in engines.values()]

    def _parse_load(self) -> dict[str, MPPStats]:
        """Parse /proc/mpp_service/load.

        Example content:
            21f40000.rkvenc           load:  24.80% utilization:  24.39%
            22140100.rkvdec           load:  28.23% utilization:  13.38%
            22170000.jpegd            load:   0.00% utilization:   0.00%

        An SoC may have several cores of one engine, e.g. on RK3588:
            fdbd0000.rkvenc-core      load:  20.96% utilization:  19.99%
            fdbe0000.rkvenc-core      load:   4.49% utilization:   4.25%

        Returns a dict keyed by device node (e.g. 'fdbd0000.rkvenc-core').
        """
        engines: dict[str, MPPStats] = {}
        content = self._read_file(os.path.join(self.proc_path, 'load'))
        if not content:
            return engines

        pattern = r'(\S+\.([\w-]+))\s+load:\s*([\d.]+)%\s+utilization:\s*([\d.]+)%'
        matches = [match.groups() for match in re.finditer(pattern, content)]
        cores = Counter(dev_name.removesuffix('-core') for _, dev_name, _, _ in matches)
        seen: Counter[str] = Counter()
        for node, dev_name, load_str, util_str in matches:
            engine = dev_name.removesuffix('-core')
            # Number the cores of an engine present more than once: rkvenc0, rkvenc1.
            suffix = str(seen[engine]) if cores[engine] > 1 else ''
            seen[engine] += 1

            stats = MPPStats()
            stats.engine_id = f'rockchip_{engine}{suffix}'
            stats.name = f'{engine.upper()}{suffix}'
            stats.type = _ENGINE_TYPES.get(engine, engine)
            stats.load = float(load_str)
            stats.utilization = float(util_str)

            engines[node] = stats

        return engines

    def _count_sessions(self, engines: dict[str, MPPStats]):
        """Count active sessions per engine from sessions-summary.

        Example relevant lines:
            session: pid=388 index=69
             device: 22140100.rkvdec
        """
        content = self._read_file(os.path.join(self.proc_path, 'sessions-summary'))
        if not content:
            return

        # Count "device: <addr>.<name>" lines
        pattern = r'device:\s*(\S+)'
        for match in re.finditer(pattern, content):
            node = match.group(1)
            if node in engines:
                engines[node].sessions += 1
