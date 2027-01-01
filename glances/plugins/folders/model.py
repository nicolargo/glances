#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — Folders plugin (collection, per-monitored-folder).

Migrated from `glances/plugins/folders/__init__.py`. Wraps the v4
`FolderList` engine (`glances/folder_list.py`, reused **unchanged**) —
all per-folder config parsing (`folder_N_path/refresh/careful/warning/
critical`) and the per-folder `Timer` gating live inside that engine.

Per-folder thresholds are keyed by **list position** in v4's config
(`folder_1_critical`, not `<path>_size_critical`), so they cannot be
expressed through the base class's generic per-primary-key config-key
override mechanism (`base.read_thresholds(..., pk_value=...)`).
`_derived_parameters()` is overridden instead — same pattern already used
by `raid`/`sensors`/`wifi` — comparing each item's own embedded MB
thresholds, converted to bytes, with v4's strict `>` (the base's
`thresholds.compute_level` uses `>=`).

`errno != 0` (folder unreadable/missing) always outranks the size ladder
and short-circuits it — v4 parity (`get_alert` returns the decoration
`'ERROR'` before any size comparison, which maps to `curses.A_BOLD` with
no colour, see `glances/outputs/glances_colors.py:167`). v5 has no
dedicated Level/ColorRole for that synthetic `'ERROR'` colour, so a
broken folder gets NO `_levels` entry at all: no colour, no alert, no
history, no action dispatch. The renderer (`render_curses.py`) is
responsible for the bold-with-no-colour rendering.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, ClassVar

from glances.folder_list import FolderList
from glances.plugins.plugin.base import GlancesPluginBase

_MB_TO_BYTES = 1_000_000  # v4 parity: int(threshold) * 1e6 — decimal mega, NOT 1024**2.

# Threshold-key shape FolderList reads itself, outside the base class's
# watched-field pipeline (base.GlancesPluginBase._recognises_threshold_key):
# `folder_<N>_<level>`, keyed by list position (glances/folder_list.py:74-76).
_FOLDER_INDEX_RE = re.compile(r"^folder_\d+$")


class PluginModel(GlancesPluginBase[list]):
    """Per-monitored-folder plugin (collection)."""

    plugin_name: ClassVar[str] = "folders"
    IS_COLLECTION: ClassVar[bool] = True
    EMITS_ALERTS: ClassVar[bool] = True  # v4 calls glances_events.add() on every non-OK level.
    # `folder_size()` walks the whole directory tree. Interval of a folder
    # without a `folder_<nb>_refresh`, see `_resolve_default_refresh`.
    DEFAULT_REFRESH_TIME: ClassVar[float | None] = 60.0
    # Each folder is walked on its own `Timer` (same as `amps`). Polling the
    # plugin at `[folders] refresh` instead would keep a folder with a shorter
    # `folder_<nb>_refresh` waiting for the next poll.
    SCHEDULE_AT_GLOBAL_REFRESH: ClassVar[bool] = True

    fields_description: ClassVar[dict[str, dict[str, Any]]] = {
        "path": {"description": "Absolute path.", "unit": "string", "primary_key": True},
        "size": {"description": "Folder size in bytes.", "unit": "bytes"},
        "refresh": {"description": "Refresh interval in seconds.", "unit": "seconds"},
        "errno": {"description": "Return code when retrieving folder size (0 is no error).", "unit": "number"},
        "careful": {"description": "Careful threshold in MB.", "unit": "megabyte"},
        "warning": {"description": "Warning threshold in MB.", "unit": "megabyte"},
        "critical": {"description": "Critical threshold in MB.", "unit": "megabyte"},
    }

    def __init__(self, store: Any, config: Any) -> None:
        super().__init__(store, config)
        self._folders = FolderList(config, default_refresh=self._resolve_default_refresh(config))

    def _resolve_default_refresh(self, config: Any) -> float:
        """Seconds between two walks of a folder without its own refresh.

        `[folders] refresh` (or the `refresh_time` alias), else `DEFAULT_REFRESH_TIME`. The scheduler does
        not read the key for this plugin (SCHEDULE_AT_GLOBAL_REFRESH).
        """
        for key in ("refresh", "refresh_time"):
            try:
                value = float(config.get(self.plugin_name, key, -1.0))
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
        return float(self.DEFAULT_REFRESH_TIME or 60.0)

    async def _grab_stats(self) -> list:
        await asyncio.to_thread(self._folders.update, key=self._primary_key)
        # Fresh per-item copies: FolderList mutates its own dicts in place
        # on every cycle, and _stats_previous must not alias them.
        return [dict(item) for item in self._folders.get()]

    def _derived_parameters(self) -> None:
        """Bespoke per-folder threshold ladder (mirrors v4 `get_alert`).

        Overrides the base watched-field walk entirely: thresholds are not
        plugin-wide and not path-keyed in config — each folder carries its
        own already-resolved careful/warning/critical (in MB) from
        `FolderList`. See the plan's "Key implementation findings" #4.
        """
        self._levels = {}
        if not isinstance(self._stats, list):
            return
        for item in self._stats:
            if not isinstance(item, dict):
                continue
            path = item.get("path")
            if path is None:
                continue
            level = self._folder_level(item)
            if level is None:
                # errno short-circuit (v4 parity): no _levels entry at all —
                # no alert, no history, no action dispatch. The renderer
                # falls back to bold/DEFAULT for this folder.
                continue
            self._levels[str(path)] = {"size": {"level": level, "prominent": False}}

    @staticmethod
    def _folder_level(item: dict[str, Any]) -> str | None:
        if item.get("errno") not in (None, 0):
            # errno short-circuits the size ladder unconditionally (v4
            # parity: `get_alert` returns 'ERROR' before any size
            # comparison). No v5 Level/ColorRole for that synthetic
            # 'ERROR' colour, so emit no level at all rather than map it
            # onto a real level — a broken folder must never alert.
            return None
        size = item.get("size")
        if size is None:
            return "ok"
        thresholds: dict[str, float] = {}
        for level_name in ("careful", "warning", "critical"):
            raw = item.get(level_name)
            if raw is None:
                continue
            try:
                threshold = float(raw)
            except (TypeError, ValueError):
                continue
            # A negative threshold is ignored, as in `read_thresholds`.
            if threshold >= 0:
                thresholds[level_name] = threshold * _MB_TO_BYTES
        # Strict `>`, unlike `compute_level`'s `>=`: v4 parity
        # (folders/__init__.py:105-109 on support/glancesv4).
        for level_name in ("critical", "warning", "careful"):
            if level_name in thresholds and size > thresholds[level_name]:
                return level_name
        return "ok"

    def _recognises_threshold_key(self, remainder: str) -> bool:
        """Recognise the `folder_<N>_<level>` shape `FolderList` reads itself.

        `folders` declares no `watched: True` field (thresholds are
        per-item, list-position-keyed data carried on each item, not a
        plugin-wide config-key prefix), so the base class's generic
        `<field>`-suffix rule never matches keys like `folder_1_careful` —
        this hook is what keeps those recognised without special-casing
        `folders` in `base.py`.
        """
        return bool(_FOLDER_INDEX_RE.match(remainder))
