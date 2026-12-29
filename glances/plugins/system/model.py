#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — system plugin (scalar host/OS metadata).

Migrated from `glances/plugins/system/__init__.py`. Local-only: SNMP is
dropped in v5 (architecture §10). The ``[system] system_info_msg`` config
key overrides the human-readable name, exactly like v4.
"""

from __future__ import annotations

import asyncio
import logging
import platform
from typing import Any, ClassVar

from glances.config import GlancesConfig
from glances.plugins.plugin.base import GlancesPluginBase
from glances.stats_store import StatsStore

logger = logging.getLogger(__name__)


def _linux_distro() -> str:
    """Read NAME and optional VERSION_ID from the system's os-release file."""
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        return ""
    return " ".join(filter(None, (release["NAME"], release.get("VERSION_ID"))))


class PluginModel(GlancesPluginBase[dict]):
    """Host / operating-system metadata plugin (scalar)."""

    plugin_name: ClassVar[str] = "system"
    IS_COLLECTION: ClassVar[bool] = False
    # Hostname / OS / distribution do not change while the process runs, yet
    # `_collect()` re-reads /etc/os-release every cycle (~15ms of wall time).
    DEFAULT_REFRESH_TIME: ClassVar[float | None] = 60.0

    fields_description: ClassVar[dict[str, dict[str, Any]]] = {
        "os_name": {"description": "Operating system name.", "unit": "string"},
        "hostname": {"description": "Hostname.", "unit": "string"},
        "platform": {"description": "Platform (32 or 64 bits).", "unit": "string"},
        "linux_distro": {"description": "Linux distribution.", "unit": "string"},
        "os_version": {"description": "Operating system version.", "unit": "string"},
        "hr_name": {"description": "Human readable operating system name.", "unit": "string"},
    }

    def __init__(self, store: StatsStore, config: GlancesConfig) -> None:
        super().__init__(store, config)
        # Optional operator override for the human-readable name (v4 parity).
        self._info_msg = self.config.get("system", "system_info_msg", "")
        # Constant for the process, and `platform.architecture()` forks `file`.
        self._platform = platform.architecture()[0]

    async def _grab_stats(self) -> dict:
        return await asyncio.to_thread(self._collect)

    def _collect(self) -> dict[str, Any]:
        stats: dict[str, Any] = {
            "os_name": platform.system(),
            "hostname": platform.node(),
            "platform": self._platform,
            "linux_distro": "",
            "os_version": "",
        }
        os_name = stats["os_name"]
        if os_name == "Linux":
            stats["linux_distro"] = _linux_distro()
            stats["os_version"] = platform.release()
        elif os_name.endswith("BSD") or os_name == "SunOS":
            stats["os_version"] = platform.release()
        elif os_name == "Darwin":
            stats["os_version"] = platform.mac_ver()[0]
        elif os_name == "Windows":
            win = platform.win32_ver()
            stats["os_version"] = " ".join(win[::2])
        stats["hr_name"] = self._human_name(stats)
        return stats

    def _human_name(self, stats: dict[str, Any]) -> str:
        if self._info_msg:
            try:
                return self._info_msg.format(**stats)
            except (KeyError, IndexError) as e:
                logger.debug("system: invalid system_info_msg (%s)", e)
        if stats["os_name"] == "Linux":
            return "{linux_distro} {platform} / {os_name} {os_version}".format(**stats)
        return "{os_name} {os_version} {platform}".format(**stats)
