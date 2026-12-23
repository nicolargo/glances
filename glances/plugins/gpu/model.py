#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — GPU plugin (collection, per-card).

Migrated from `glances/plugins/gpu/__init__.py`. Reuses the v4 hardware
card backends (`glances/plugins/gpu/cards/{nvidia,amd,intel,arm}.py`) as
pure collectors — each is instantiated once (guarded; a backend whose
init raises is simply left out) and polled every cycle inside
`asyncio.to_thread`. One backend failing never drops the others.

The v4 `__init__.py` side effect of writing GPU means into the global
`glances.gpu_percent` module is intentionally NOT ported — the v5
quicklook reads this plugin's published cards from the stats store
instead (see quicklook/model.py).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, ClassVar

from glances.plugins.plugin.base import GlancesPluginBase

logger = logging.getLogger(__name__)

_PERCENT_THRESHOLDS = {"careful": 70.0, "warning": 80.0, "critical": 90.0}
# GPU temperature ladder — exact v4 conf/glances.conf [gpu] defaults.
_TEMP_THRESHOLDS = {"careful": 60.0, "warning": 70.0, "critical": 80.0}


def _build_backends() -> list:
    """Instantiate every available v4 GPU card backend, guarded.

    A backend whose constructor raises (driver/library absent) is skipped.
    Import is local so a missing optional dependency (e.g. pynvml) cannot
    break module import for machines without that vendor.
    """
    backends: list = []
    from glances.plugins.gpu.cards.amd import AmdGPU
    from glances.plugins.gpu.cards.arm import ArmGPU
    from glances.plugins.gpu.cards.intel import IntelGPU
    from glances.plugins.gpu.cards.nvidia import NvidiaGPU

    for cls in (NvidiaGPU, AmdGPU, IntelGPU, ArmGPU):
        try:
            backends.append(cls())
        except Exception as exc:  # noqa: BLE001 — any driver/lib error → skip vendor
            logger.debug("gpu: %s init failed: %s", cls.__name__, exc)
    return backends


class PluginModel(GlancesPluginBase[list]):
    """Per-GPU plugin (collection)."""

    plugin_name: ClassVar[str] = "gpu"
    IS_COLLECTION: ClassVar[bool] = True

    fields_description: ClassVar[dict[str, dict[str, Any]]] = {
        "gpu_id": {
            "description": "GPU identifier (e.g. nvidia0).",
            "unit": "string",
            "primary_key": True,
        },
        "name": {
            "description": "GPU product name.",
            "unit": "string",
            "internal": True,
        },
        "proc": {
            "description": "GPU processor consumption.",
            "short_name": "proc",
            "unit": "percent",
            "history": True,
            "watched": True,
            "watch_direction": "high",
            "prominent": True,
            "default_thresholds": _PERCENT_THRESHOLDS,
        },
        "mem": {
            "description": "GPU memory consumption.",
            "short_name": "mem",
            "unit": "percent",
            "history": True,
            "watched": True,
            "watch_direction": "high",
            "prominent": True,
            "default_thresholds": _PERCENT_THRESHOLDS,
        },
        "temperature": {
            "description": "GPU temperature.",
            "short_name": "temperature",
            "unit": "celsius",
            "watched": True,
            "watch_direction": "high",
            "prominent": False,
            "default_thresholds": _TEMP_THRESHOLDS,
        },
        "hide_temperature": {
            "description": (
                "Display hint: the temperature is not shown for this card "
                "(already in sensors, or [gpu] hide_temperature)."
            ),
            "unit": "bool",
            "internal": True,
            "watched": False,
        },
        "fan_speed": {
            "description": "GPU fan speed.",
            "unit": "percent",
            "internal": True,
            "watched": False,
        },
    }

    def __init__(self, store: Any, config: Any) -> None:
        super().__init__(store, config)
        self._backends = _build_backends()
        # Unset (default): only the cards whose temperature the sensors plugin
        # already shows hide it. True: every card hides it. False: none does.
        # [gpu] disable_processes: skip the per-process collection and hide its columns.
        self._disable_processes: bool = self.config.get("gpu", "disable_processes", False)
        self._processes: dict[int, dict[str, float | None]] = {}
        self._processes_complete: bool = True
        self._processes_inspected: list[int] = []
        self._hide_temperature: bool | None = None
        if self.config.get_value("gpu", "hide_temperature") is not None:
            self._hide_temperature = self.config.get("gpu", "hide_temperature", False)

    def _collect(self) -> list:
        out: list[dict[str, Any]] = []
        for backend in self._backends:
            try:
                cards = backend.get_device_stats()
            except Exception as exc:  # noqa: BLE001 — one bad GPU must not drop others
                logger.debug("gpu: %s collect failed: %s", type(backend).__name__, exc)
                continue
            if cards:
                # An unknown backend does not claim sensors coverage: keep its temperature.
                hide = self._hide_temperature
                if hide is None:
                    hide = getattr(backend, "TEMPERATURE_IN_SENSORS", False)
                for card in cards:
                    card["hide_temperature"] = hide
                out.extend(cards)
        return out

    def _collect_processes(self) -> dict[int, dict[str, float | None]]:
        """Return {pid: {"proc": %, "mem": %}} over every GPU."""
        # A process using several GPUs reports its busiest one: both figures are
        # percentages of a single card, so adding them across cards would
        # exceed 100 for no reason the reader could act on.
        merged: dict[int, dict[str, float | None]] = {}
        for backend in self._backends:
            get_process_stats = getattr(backend, "get_process_stats", None)
            if get_process_stats is None:
                continue
            try:
                entries = get_process_stats()
            except Exception as exc:  # noqa: BLE001 — one bad GPU must not drop others
                logger.debug("gpu: %s process collect failed: %s", type(backend).__name__, exc)
                continue
            for entry in entries:
                process = merged.setdefault(entry["pid"], {"proc": None, "mem": None})
                for key in ("proc", "mem"):
                    if entry[key] is not None:
                        process[key] = max(entry[key], process[key] or 0.0)
        return merged

    async def _grab_stats(self) -> list:
        # The cards first: the Intel backend walks /proc for them and hands that
        # same walk to the per-process collection that follows.
        cards = await asyncio.to_thread(self._collect)
        if not self._disable_processes:
            self._processes = await asyncio.to_thread(self._collect_processes)
            # NVML lists every process; the DRM fdinfo of other users' processes needs root.
            self._processes_complete = all(getattr(b, "process_view_complete", True) for b in self._backends)
            # Without root, the processes every backend could read: any other one may use the GPU.
            views = [b.inspected_pids for b in self._backends if getattr(b, "inspected_pids", None) is not None]
            self._processes_inspected = sorted(set.intersection(*views)) if views else []
        return cards

    def _add_metadata(self) -> None:
        super()._add_metadata()
        # Read by the processlist plugin (GPU columns). Absent when disabled, so
        # that plugin shows no column.
        if not self._disable_processes:
            self._metadata["processes"] = self._processes
            self._metadata["processes_complete"] = self._processes_complete
            if not self._processes_complete:
                self._metadata["processes_inspected"] = self._processes_inspected

    def stop(self) -> None:
        # v4 `exit()`: close each card API (nvmlShutdown...); one failing keeps the others closing.
        for backend in self._backends:
            try:
                backend.exit()
            except Exception as exc:  # noqa: BLE001
                logger.debug("gpu: %s exit failed: %s", type(backend).__name__, exc)
