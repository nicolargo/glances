#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — Program list plugin (collection, per-program).

Migrated from `glances/plugins/programlist/__init__.py` (v4, which subclasses
`ProcesslistPlugin`). The per-program view aggregates threads sharing the same
process ``name`` into a single row — the v4 ``j`` hotkey toggles between this
view and the per-thread ``processlist``.

Like ``processlist`` this plugin reads the already-populated, already-sorted
engine list: ``glances_processes.get_list(as_programs=True)`` runs
``glances.programs.processes_to_programs`` over the current ``processlist``
(populated by the ``processcount`` plugin earlier in the cycle). Primary key
is ``name`` (programs have no single pid — the engine sets ``pid='_'``).

Alerts: like ``processlist``, the watched CPU/MEM thresholds drive the TUI
colouring only — ``EMITS_ALERTS=False`` keeps the alerts pipeline out (v4
never paged on individual programs).

V5 scope (G5-hotkeys): aggregation reused as-is; no extended view, no filter
UI. The ``j`` hotkey lives in the curses TUI, which shows exactly one of
``processlist`` / ``programlist`` at a time.
"""

from __future__ import annotations

from typing import Any, ClassVar

from glances.plugins.processlist.list_base import ProcessListModelBase
from glances.processes import glances_processes, sort_stats
from glances.programs import sort_programs_key_list

# Same ladder as processlist — a single program above 50% is noteworthy.
# Note: a program's cpu_percent / memory_percent is the SUM across its child
# threads, so it can exceed 100% (mirrors v4, which reuses the processlist
# thresholds for the program view).
_DEFAULT_CPU_THRESHOLDS = {"careful": 50.0, "warning": 70.0, "critical": 90.0}
_DEFAULT_MEM_THRESHOLDS = {"careful": 50.0, "warning": 70.0, "critical": 90.0}


class PluginModel(ProcessListModelBase):
    """Per-program plugin (collection, keyed on ``name``)."""

    plugin_name: ClassVar[str] = "programlist"
    IS_COLLECTION: ClassVar[bool] = True
    # Reads the process engine that `processcount` drives each cycle.
    DEPENDS_ON: ClassVar[tuple[str, ...]] = ("processcount",)
    # Same rationale as processlist: per-program thresholds colour cells but
    # must not page or pile up events. See ``GlancesPluginBase.EMITS_ALERTS``.
    EMITS_ALERTS: ClassVar[bool] = False

    fields_description: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {
            "description": "Program name (shared process name aggregating its threads).",
            "unit": "string",
            "primary_key": True,
        },
        "username": {
            "description": "Program owner (user name, '_' when children differ).",
            "unit": "string",
        },
        "nprocs": {
            "description": "Number of child processes aggregated into this program.",
            "unit": "number",
        },
        "status": {
            "description": "Program status ('_' when children differ).",
            "unit": "string",
            "watched": True,
            "threshold_type": "categorical",
            "prominent": False,
        },
        "nice": {
            "description": "Program nice value ('_' when children differ).",
            "unit": "number",
            "watched": True,
            "threshold_type": "categorical",
            "prominent": False,
        },
        "num_threads": {
            "description": "Total number of threads across the program's children.",
            "unit": "number",
        },
        "cpu_percent": {
            "description": "Program CPU consumption (sum across children — can exceed 100%).",
            "unit": "percent",
            "watched": True,
            "watch_direction": "high",
            "prominent": False,
            "default_thresholds": _DEFAULT_CPU_THRESHOLDS,
        },
        "memory_percent": {
            "description": "Program resident memory consumption (sum across children).",
            "unit": "percent",
            "watched": True,
            "watch_direction": "high",
            "prominent": False,
            "default_thresholds": _DEFAULT_MEM_THRESHOLDS,
        },
        "cmdline": {
            "description": "Command line (the program name, as a single-token list).",
            "unit": "list",
        },
        # ---------------- internal (kept for export, hidden from generic TUI)
        "memory_info": {
            "description": "Aggregated memory information (dict with rss/vms keys).",
            "unit": "byte",
            "internal": True,
        },
        "cpu_times": {
            "description": "Aggregated CPU times (dict with user/system keys).",
            "unit": "second",
            "internal": True,
        },
        "io_counters": {
            "description": "Aggregated I/O counters (concatenated per-child blocks).",
            "unit": "byte",
            "internal": True,
        },
        "time_since_update": {
            "description": "Wall-clock interval since the previous engine refresh (seconds).",
            "unit": "second",
            "internal": True,
        },
        # Logical core count, published so the `0` key's Irix mode can divide
        # each CPU% by it (v4 `disable_irix`, `nb_log_core`) in the TUI and the
        # browser alike. `internal`: configuration the renderers need.
        "cpucore": {
            "description": "Number of logical CPU cores (divisor of the Irix-mode CPU%).",
            "unit": "number",
            "internal": True,
        },
        # `[processlist] disable_virtual_memory` (v4 parity), published so the
        # TUI and the browser both hide the VIRT column. Display only:
        # `memory_info.vms` is still collected and exported.
        "disable_virtual_memory": {
            "description": "Hide the VIRT column (`[processlist] disable_virtual_memory`).",
            "unit": "boolean",
            "internal": True,
        },
    }

    def _get_engine_list(self) -> Any:
        return glances_processes.get_list(as_programs=True)

    async def _grab_stats(self) -> list:
        # The engine sorts the processes: the programs come in the order of their
        # biggest process, not of their total. The TUI sorts them again
        # (`_apply_live_sort`), the Web UI and the API show this order.
        programs = await super()._grab_stats()
        if glances_processes.sort_key not in sort_programs_key_list:
            # No total to sort on (user name, CPU core): keep the engine's order.
            return programs
        return sort_stats(programs, sorted_by=glances_processes.sort_key, reverse=glances_processes.sort_reverse)
