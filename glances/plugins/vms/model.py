#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — VMs plugin (collection, per-VM).

Migrated from `glances/plugins/vms/__init__.py`. Reuses the v4 engines
(`glances/plugins/vms/engines/{multipass,virsh}.py`) VERBATIM as
synchronous CLI collectors; ``_grab_stats`` wraps the blocking CLI work
in ``asyncio.to_thread``. Both engines are constructed unconditionally
(v4 parity) — each self-guards on its ``import_*_error_tag`` inside
``update()``, returning ``('', [])`` when its binary is absent.

**Default-disabled**: v4 ships `[vms] disable=True`. This plugin mirrors
that via `DISABLED_BY_DEFAULT = True` — without an explicit
`[vms] disable=False` it is not even instantiated by
`main.discover_plugins()`. The class stays discoverable, so it can be
enabled without code changes.

Alerts: ``EMITS_ALERTS = True`` — ``cpu_time``, ``memory_percent`` and
``load_1min`` are watched fields, coloured (and alerted) from ``[vms]``
thresholds. The shipped config ships those keys commented out, so a
default install stays uncoloured until the operator opts in (v4 parity,
port of f8657a0a).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, ClassVar

from glances.plugins.plugin.base import GlancesPluginBase
from glances.plugins.vms.engines import VmsExtension
from glances.plugins.vms.engines.multipass import VmExtension as MultipassVmExtension
from glances.plugins.vms.engines.virsh import VmExtension as VirshVmExtension
from glances.processes import glances_processes
from glances.processes import sort_stats as sort_stats_processes

logger = logging.getLogger(__name__)

_DEFAULT_MAX_NAME_SIZE = 20


def sort_vm_stats(stats: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Port of v4 `glances/plugins/vms/__init__.py::sort_vm_stats`.

    Makes VM sort follow the process sort (processlist-aligned). ``glances_processes
    .sort_key`` is read fresh every call — the dynamic ``auto`` resolution
    (cpu/mem depending on load) is preserved, never hardcoded.

    DELIBERATE v4 divergence: v4's `sort_vm_stats` calls `sort_stats_processes`
    WITHOUT capturing its return value. Since `sort_stats` returns a NEW sorted
    list (it does not mutate in place — see glances/processes.py:816), v4's VM
    sort is a silent no-op. We capture the return so the sort actually applies,
    matching `containers` (`sort_docker_stats`, which does capture) and the
    maintainer's processlist-alignment requirement.
    """
    if glances_processes.sort_key == "memory_percent":
        sort_by, sort_by_secondary = "memory_usage", "cpu_time"
    elif glances_processes.sort_key == "name":
        sort_by, sort_by_secondary = "name", "cpu_time"
    else:
        sort_by, sort_by_secondary = "cpu_time", "memory_usage"
    stats = sort_stats_processes(
        stats,
        sorted_by=sort_by,
        sorted_by_secondary=sort_by_secondary,
        reverse=glances_processes.sort_key != "name",
    )
    return sort_by, stats


class PluginModel(GlancesPluginBase[list]):
    """Per-VM plugin (collection)."""

    plugin_name: ClassVar[str] = "vms"
    IS_COLLECTION: ClassVar[bool] = True
    EMITS_ALERTS: ClassVar[bool] = True
    # Mirrors v4 `[vms] disable=True`: off unless the operator opts in.
    DISABLED_BY_DEFAULT: ClassVar[bool] = True

    fields_description: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"description": "VM name.", "unit": "string", "primary_key": True},
        "id": {"description": "VM ID.", "unit": "string"},
        "release": {"description": "VM release.", "unit": "string"},
        "status": {"description": "VM status.", "unit": "string"},
        "cpu_count": {"description": "VM CPU count.", "unit": "number"},
        "cpu_time": {
            "description": "VM CPU time (per-second rate).",
            "unit": "percent",
            "rate": True,
            "watched": True,
            "watch_direction": "high",
            "prominent": False,
            "threshold_field": "cpu",
        },
        "memory_usage": {"description": "VM memory usage.", "unit": "byte", "history": True},
        "memory_total": {"description": "VM memory total.", "unit": "byte"},
        "memory_percent": {
            "description": "VM memory usage as a percentage of its own memory_total.",
            "unit": "percent",
            "watched": True,
            "watch_direction": "high",
            "prominent": False,
            "threshold_field": "mem",
        },
        "load_1min": {
            "description": "VM load, last 1 min (None if unsupported by the engine).",
            "unit": "float",
            "watched": True,
            "watch_direction": "high",
            "prominent": False,
            "threshold_field": "load",
        },
        "load_5min": {"description": "VM load, last 5 min (None if unsupported by the engine).", "unit": "float"},
        "load_15min": {"description": "VM load, last 15 min (None if unsupported by the engine).", "unit": "float"},
        "ipv4": {"description": "VM IPv4 address.", "unit": "string"},
        "engine": {"description": "VM engine name.", "unit": "string"},
        "engine_version": {"description": "VM engine version.", "unit": "string"},
    }

    def __init__(self, store: Any, config: Any) -> None:
        super().__init__(store, config)
        # Mirror v4: build both engines unconditionally; each self-guards on
        # its import_*_error_tag inside update() (returns ('', []) when the
        # binary is absent). No construction gating — matches v4 __init__.
        self.watchers: dict[str, VmsExtension] = {
            "multipass": MultipassVmExtension(),
            "virsh": VirshVmExtension(self.config.get("vms", "virsh_extra_option", "")),
        }
        self._max_name_size = int(self.config.get("vms", "max_name_size", _DEFAULT_MAX_NAME_SIZE))
        try:
            self._max_display = max(0, int(self.config.get("vms", "max_display", 0)))
        except (TypeError, ValueError):
            self._max_display = 0

    def _all_tag(self) -> bool:
        raw = self.config.get("vms", "all", "False")
        return str(raw).strip().lower() in ("true", "1", "yes")

    @staticmethod
    def _compute_memory_percent(vm: dict[str, Any]) -> None:
        """Derive ``memory_percent`` from this VM's own ``memory_usage`` / ``memory_total``.

        v4 f8657a0a semantics — a percentage of that VM's own limit, like ``containers``. ``None`` when
        ``memory_total`` is zero, ``None``, or not a usable number — never a ZeroDivisionError, never a
        fabricated 0%.
        """
        try:
            total = float(vm.get("memory_total"))
            vm["memory_percent"] = 100.0 * float(vm.get("memory_usage")) / total if total else None
        except (TypeError, ValueError):
            vm["memory_percent"] = None

    def _collect(self) -> list:
        stats: list[dict[str, Any]] = []
        all_tag = self._all_tag()
        for engine, watcher in self.watchers.items():
            try:
                version, vms = watcher.update(all_tag=all_tag)
            except Exception as exc:  # noqa: BLE001 — one bad engine must not kill the others
                logger.debug("vms: engine %s update failed: %s", engine, exc)
                continue
            for vm in vms:
                vm["engine"] = engine
                vm["engine_version"] = version
                self._compute_memory_percent(vm)
            stats.extend(vms)
        return stats

    async def _grab_stats(self) -> list:
        return await asyncio.to_thread(self._collect)

    def _expand_parameters(self) -> None:
        """Sort the VMs to follow the dynamic process sort key (v4 parity).

        Here and not in `_collect()`: `cpu_time` is a counter there, and
        sorting on it ranks the VMs on the CPU used since they started, not on
        the CPU% displayed. The returned key is not exposed — the renderer
        underlines from the global view["sort_key"], processlist-aligned.
        """
        super()._expand_parameters()
        _, self._stats = sort_vm_stats(self._stats)

    def _add_metadata(self) -> None:
        super()._add_metadata()
        self._metadata["max_name_size"] = self._max_name_size
        # Display cap only (0 = all): the stats themselves are never truncated.
        self._metadata["max_display"] = self._max_display
