#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — Containers plugin (collection, per-container).

Port of ``glances/plugins/containers/__init__.py`` (v4). Reuses the v4
Docker/Podman/LXD engine machinery VERBATIM (streaming threads +
ThreadPoolExecutor); ``_grab_stats`` only wraps the v4 flatten/merge/sort
pipeline in ``asyncio.to_thread``. CPU/IO/net rates stay computed inside the
engines' ``StatsFetcher`` classes. See design doc
docs/superpowers/specs/2026-07-14-glances-v5-g6a-design.md.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from typing import Any, ClassVar

from glances.plugins.containers.engines import ContainerEngineMonitor
from glances.plugins.containers.engines.docker import DockerEngineMonitor, disable_plugin_docker
from glances.plugins.containers.engines.lxd import LxdEngineMonitor, disable_plugin_lxd
from glances.plugins.containers.engines.podman import PodmanEngineMonitor, disable_plugin_podman
from glances.plugins.plugin.base import GlancesPluginBase
from glances.processes import glances_processes
from glances.processes import sort_stats as sort_stats_processes

logger = logging.getLogger(__name__)


def _default_podman_sock() -> str:
    """The system socket as root, the user's own one otherwise.

    The former default was uid 1000's socket whoever runs Glances: root then
    trusted the JSON of an unprivileged user (security audit 2026-10-17).
    """
    uid = os.geteuid() if hasattr(os, "geteuid") else 0
    if uid == 0:
        return "unix:///run/podman/podman.sock"
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    return f"unix://{runtime_dir}/podman/podman.sock"


class PluginModel(GlancesPluginBase[list]):
    """Per-container plugin (collection)."""

    plugin_name: ClassVar[str] = "containers"
    IS_COLLECTION: ClassVar[bool] = True
    EMITS_ALERTS: ClassVar[bool] = True

    fields_description: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"description": "Container name.", "unit": "string", "primary_key": True},
        "id": {"description": "Container ID.", "unit": "string"},
        "image": {"description": "Container image.", "unit": "string"},
        "status": {"description": "Container status.", "unit": "string"},
        "created": {"description": "Container creation date.", "unit": "string"},
        "command": {"description": "Container command.", "unit": "string"},
        "cpu_percent": {
            "description": "Container CPU consumption.",
            "unit": "percent",
            "history": True,
            "watched": True,
            "watch_direction": "high",
            "prominent": False,
            "threshold_field": "cpu",
        },
        "cpu_limit": {"description": "Container CPU limit.", "unit": "number"},
        "memory_usage": {
            "description": "Container memory usage (v4 export value: usage − cache when present). Feeds export/REST.",
            "unit": "byte",
        },
        "memory_usage_no_cache": {
            "description": "Container memory usage minus inactive_file. TUI display value.",
            "unit": "byte",
        },
        "memory_inactive_file": {"description": "Container memory inactive file.", "unit": "byte"},
        "memory_limit": {"description": "Container memory limit.", "unit": "byte"},
        "memory_percent": {
            "description": "Container memory usage as a percentage of its limit.",
            "unit": "percent",
            "watched": True,
            "watch_direction": "high",
            "prominent": False,
            "threshold_field": "mem",
        },
        "io_rx": {"description": "Container IO bytes read rate.", "unit": "bytepersecond"},
        "io_wx": {"description": "Container IO bytes write rate.", "unit": "bytepersecond"},
        "network_rx": {"description": "Container network RX bitrate.", "unit": "bitpersecond"},
        "network_tx": {"description": "Container network TX bitrate.", "unit": "bitpersecond"},
        "ports": {"description": "Container ports.", "unit": "string"},
        "started_at": {
            "description": "Container start time (Unix timestamp, seconds). None when the container is not active.",
            "unit": "number",
        },
        "engine": {"description": "Container engine (Docker, Podman, LXD).", "unit": "string"},
        "engine_url": {"description": "Container engine base URL / endpoint (creds are hidden).", "unit": "string"},
        "pod_name": {"description": "Pod name (Podman only).", "unit": "string"},
        "pod_id": {"description": "Pod ID (Podman only).", "unit": "string"},
    }

    def __init__(self, store, config) -> None:
        super().__init__(store, config)

        # Multi-engine monitoring support (Option A + multi-socket PR #3765).
        # Each engine monitor tracks one endpoint instance.
        self.monitors: list[ContainerEngineMonitor] = []

        if not disable_plugin_docker:
            docker_urls = self._parse_urls("docker_urls")
            if docker_urls is None:
                self._try_add_monitor(lambda: DockerEngineMonitor())
            elif docker_urls:
                for url in docker_urls:
                    self._try_add_monitor(lambda u=url: DockerEngineMonitor(url=u))
            else:
                logger.debug("containers plugin - Docker engine monitor disabled via configuration")

        if not disable_plugin_podman:
            podman_urls = self._parse_urls("podman_urls")
            if podman_urls is None:
                self._try_add_monitor(lambda: PodmanEngineMonitor(url=self._podman_sock()))
            elif podman_urls:
                for url in podman_urls:
                    self._try_add_monitor(lambda u=url: PodmanEngineMonitor(url=u))
            else:
                logger.debug("containers plugin - Podman engine monitor disabled via configuration")

        if not disable_plugin_lxd:
            lxd_urls = self._parse_urls("lxd_urls")
            if lxd_urls is None:
                self._try_add_monitor(lambda: LxdEngineMonitor(poll_interval=self._poll_interval()))
            elif lxd_urls:
                for url in lxd_urls:
                    self._try_add_monitor(lambda u=url: LxdEngineMonitor(url=u, poll_interval=self._poll_interval()))
            else:
                logger.debug("containers plugin - LXD engine monitor disabled via configuration")

        # Static config surfaced to the renderer via metadata each cycle.
        raw_disable = self.config.get(self.plugin_name, "disable_stats", [])
        if isinstance(raw_disable, str):
            raw_disable = raw_disable.split(",")
        self._disable_stats: list[str] = [s.strip().lower() for s in raw_disable or [] if s.strip()]
        try:
            self._max_name_size = int(self.config.get(self.plugin_name, "max_name_size", 20))
        except (TypeError, ValueError):
            self._max_name_size = 20
        try:
            self._max_display = max(0, int(self.config.get(self.plugin_name, "max_display", 0)))
        except (TypeError, ValueError):
            self._max_display = 0

        # Opt-in stream suspension when the web server scheduler enters idle mode (issue #4062).
        raw_suspend = self.config.get(self.plugin_name, "suspend_on_idle", False)
        self._suspend_on_idle: bool = str(raw_suspend).lower() == "true"
        self._suspended: bool = False
        self._state_lock = threading.Lock()
        self._monitor_lock = threading.Lock()

    def _try_add_monitor(self, factory) -> None:
        try:
            self.monitors.append(factory())
        except Exception as e:
            logger.warning("containers: engine monitor unavailable (%s) — skipped", e)

    def _parse_urls(self, key: str) -> list[str] | None:
        """Returns a list of configured URLs, or None if the option is not present in config."""
        raw = self.config.get_value(self.plugin_name, key, default=None)
        if raw is None:
            return None
        if isinstance(raw, str):
            if not raw.strip():
                return []
            return [url.strip().strip("'\"") for url in raw.split(",") if url.strip().strip("'\"")]
        if isinstance(raw, (list, tuple)):
            return [url.strip().strip("'\"") for url in raw if isinstance(url, str) and url.strip().strip("'\"")]
        return []

    def _podman_sock(self) -> str:
        sock = self.config.get(self.plugin_name, "podman_sock", "")
        if isinstance(sock, (list, tuple)):
            sock = sock[0] if sock else ""
        return str(sock) if sock else _default_podman_sock()

    def _poll_interval(self) -> float:
        try:
            val = float(self.config.get(self.plugin_name, "refresh", -1.0))
        except (TypeError, ValueError):
            val = -1.0
        return val if val > 0 else 2.0

    def _all_tag(self) -> bool:
        val = self.config.get(self.plugin_name, "all", False)
        return str(val).lower() == "true"

    def _update_monitors(self) -> list:
        """v4 flatten/merge/inject-engine/reconcile-memory/sort pipeline.

        Blocking (reads engine snapshots); always called via to_thread.
        show/hide filtering is left to the base ``_filter_collection`` on the
        ``name`` primary key — not re-implemented here.
        """
        with self._monitor_lock:
            with self._state_lock:
                if self._suspended:
                    return list(self._stats)
            all_tag = self._all_tag()
            no_stats = self._compile_filter("no_stats", flags=re.IGNORECASE)
            items: list[dict[str, Any]] = []
            for monitor in self.monitors:
                try:
                    if no_stats and isinstance(monitor, DockerEngineMonitor):
                        _version, containers = monitor.update(all_tag=all_tag, no_stats=no_stats)
                    else:
                        _version, containers = monitor.update(all_tag=all_tag)
                except Exception as e:
                    logger.warning("containers: monitor update failed: %s", e)
                    continue
                for c in containers:
                    if "engine" not in c:
                        c["engine"] = getattr(monitor, "ENGINE", getattr(monitor, "engine", "unknown"))
                    if "engine_url" not in c and hasattr(monitor, "engine_url"):
                        c["engine_url"] = monitor.engine_url
                    self._reconcile_memory(c)
                    items.append(c)
            return self._sort(items)

    @staticmethod
    def _reconcile_memory(container: dict[str, Any]) -> None:
        """Compute the three memory surfaces from the engine's nested ``memory`` dict.

        Design §6.1, three-surface decision:

        - ``memory_usage``          — LEFT UNTOUCHED (v4 export value set by
          the engine's ``generate_stats``). Feeds export / REST.
        - ``memory_usage_no_cache`` — ``usage − inactive_file``. Feeds the
          TUI MEM column (display).
        - ``memory_percent``        — ``memory_usage_no_cache / limit * 100``.
          Feeds alerting (thresholds, ``threshold_field="mem"``).
        """
        mem = container.get("memory") or {}
        usage = mem.get("usage")
        if usage is None:
            return
        inactive_file = mem.get("inactive_file")
        usage_no_cache = usage - (inactive_file or 0)
        container["memory_usage_no_cache"] = usage_no_cache
        container["memory_inactive_file"] = inactive_file
        limit = mem.get("limit")
        container["memory_percent"] = (usage_no_cache / limit * 100.0) if limit else None

    @staticmethod
    def _sort(stats: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Faithful reimplementation of v4 ``sort_docker_stats``.

        Sorts by the process engine's active sort key so containers track the process sort.

        ``glances_processes.sort_key`` is read fresh every cycle (dynamic
        default preserved: ``auto`` resolves to cpu/mem per load before the
        getter returns — never hardcode a static key). The map resolves the
        dynamically-selected key to a container column; the fallback tuple is
        only the column mapping for genuinely unmapped keys, not a static
        sort key.
        """
        sort_by, sort_by_secondary = {
            "memory_percent": ("memory_usage", "cpu_percent"),
            "name": ("name", "cpu_percent"),
        }.get(glances_processes.sort_key, ("cpu_percent", "memory_usage"))
        try:
            return sort_stats_processes(
                stats,
                sorted_by=sort_by,
                sorted_by_secondary=sort_by_secondary,
                reverse=glances_processes.sort_key != "name",
            )
        except Exception as e:
            logger.debug("containers: sort failed: %s", e)
            return stats

    async def _grab_stats(self) -> list:
        if not self.monitors:
            return []
        try:
            return await asyncio.to_thread(self._update_monitors)
        except Exception as e:
            logger.warning("containers: grab failed: %s", e)
            return []

    def _add_metadata(self) -> None:
        super()._add_metadata()
        # Static [containers] config the renderer needs (it has no config access).
        self._metadata["disable_stats"] = self._disable_stats
        self._metadata["max_name_size"] = self._max_name_size
        # Display cap only (0 = all): the stats themselves are never truncated.
        self._metadata["max_display"] = self._max_display

    def _stop_monitors(self) -> None:
        for monitor in self.monitors:
            try:
                monitor.stop()
            except Exception as e:
                logger.warning("containers: stop failed: %s", e)

    def on_idle(self) -> None:
        """Suspend container stats streams while the web server is idle (opt-in)."""
        if not self._suspend_on_idle:
            return
        with self._state_lock:
            if self._suspended:
                return
            self._suspended = True
        with self._monitor_lock:
            with self._state_lock:
                if not self._suspended:
                    return
            self._stop_monitors()

    def on_resume(self) -> None:
        """Allow the next scheduled update to rediscover containers and reopen streams."""
        if not self._suspend_on_idle:
            return
        with self._state_lock:
            self._suspended = False

    def stop(self) -> None:
        with self._monitor_lock:
            self._stop_monitors()
