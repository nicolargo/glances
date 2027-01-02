#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 asyncio scheduler.

Architecture references:
- §1.2  Async plugin update loop
- §1.3  StatsStore (consumer)
- §3.1  GlancesPluginBase (consumer)

The scheduler is the first component in v5 that actively *consumes*
`GlancesPluginBase`. It owns one `asyncio.Task` per registered plugin and
runs each plugin's `update()` at its configured `refresh_time`. A failure
in any single plugin must never crash the gather loop — `update()` already
swallows exceptions, this scheduler adds a second safety net.

Concrete plugin auto-discovery is **not** wired here — Phase 0.6 only
exposes manual `register()`. Auto-discovery lands when concrete plugins do
(Phase 1+).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from glances.alerts import GlancesAlerts
    from glances.config import GlancesConfig
    from glances.exports.export_base import GlancesExportBase
    from glances.plugins.plugin.base import GlancesPluginBase
    from glances.stats_store import StatsStore

logger = logging.getLogger(__name__)

# Hard-coded fallback used only if `[global] refresh_time` is absent from
# the config. Matches the v4 default. A copy of this constant also lives in
# glances.exports.export_base — kept as a separate copy on purpose, not
# for import cost (main.py now imports glances.exports and
# glances.exports.export_base unconditionally in every mode, ~0.5ms
# total, so that's no longer a reason not to import here). The real reason:
# layering. This scheduler is core/lower-level and the export subsystem
# already depends on IT (`resolve_export_refresh()` takes the scheduler's
# resolved global refresh as a parameter) — a module-top import the other
# way, just to fetch a literal `2.0`, would add a static dependency in the
# wrong direction for no benefit. `_export_refresh_time()` below still does
# a local, function-scoped import of `resolve_export_refresh` itself,
# because that one is an actual cross-module call, not a bare constant.
_DEFAULT_REFRESH_TIME = 2.0

# Match the first collection deadline for --stdout-csv (#4051). A lookup
# can itself take a full refresh, even at the default of two seconds.
_FIRST_COLLECTION_TIMEOUT = 30.0

# Idle mode: seconds without client activity before the loops slow down, and
# the default slowdown factor (`[global] idle_refresh_factor`).
_IDLE_AFTER = 30.0
_DEFAULT_IDLE_FACTOR = 5.0


class AsyncScheduler:
    """Run registered plugins concurrently via `asyncio.gather`.

    Lifecycle:
        scheduler = AsyncScheduler(store, config)
        scheduler.register(plugin_a)
        scheduler.register(plugin_b, refresh_time=5.0)
        await scheduler.run_forever()         # blocks until cancelled
        # in another coroutine: await scheduler.stop()
    """

    def __init__(
        self,
        store: StatsStore,
        config: GlancesConfig,
        alerts: GlancesAlerts | None = None,
    ) -> None:
        self.store = store
        self.config = config
        # Optional alerts hook — when set, the scheduler calls
        # `alerts.ingest_plugin(plugin)` after each plugin update so the
        # alert state machine sees every `_levels` payload. Absent → no
        # alerts ingestion (back-compatible with the Phase 0.6 contract).
        self.alerts = alerts

        self._entries: list[_PluginEntry] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._running: bool = False
        self._exporters: list[GlancesExportBase] = []
        # Idle mode (see `enable_idle_mode`): off until a server turns it on.
        self._idle_factor: float = 1.0
        self._last_activity: float = time.monotonic()
        self._idle: bool = False
        self._wake = asyncio.Event()

    # ------------------------------------------------------------ idle mode

    def enable_idle_mode(self) -> None:
        """Slow the plugin loops down while no client has read the API lately.

        Only meaningful for a REST server with nothing else consuming the
        stats (the caller checks: no exporter, no TUI). `[global]
        idle_refresh_factor` is the slowdown (default 5, `<= 1` disables);
        after `_IDLE_AFTER` seconds without `touch()` each plugin sleeps
        `refresh_time * factor`. The next `touch()` wakes every loop at once.
        """
        factor = self._config_float("global", "idle_refresh_factor", _DEFAULT_IDLE_FACTOR)
        self._idle_factor = factor if factor > 1 else 1.0
        self._last_activity = time.monotonic()

    def touch(self) -> None:
        """Record client activity; wake the loops if they were in idle mode."""
        was_idle = self._idle or self._is_idle()
        self._last_activity = time.monotonic()
        self._idle = False
        if was_idle:
            # Invalidate queued idle hooks before any plugin resumes.
            woken, self._wake = self._wake, asyncio.Event()
            self._notify_resume()
            woken.set()

    def _is_idle(self) -> bool:
        return self._idle_factor > 1.0 and time.monotonic() - self._last_activity > _IDLE_AFTER

    async def _notify_idle(self) -> None:
        # touch() replaces _wake and resumes all plugins. Discard stale
        # notifications both between hooks and while queued for a worker.
        wake = self._wake

        def notify(hook: Callable[[], None]) -> None:
            if self._wake is wake:
                hook()

        for entry in self._entries:
            if self._wake is not wake:
                return
            hook = getattr(entry.plugin, "on_idle", None)
            if hook is None:
                continue
            try:
                await asyncio.to_thread(notify, hook)
            except Exception as e:
                logger.warning("Scheduler: on_idle() of %s failed: %s", entry.plugin.plugin_name, e)

    def _notify_resume(self) -> None:
        for entry in self._entries:
            hook = getattr(entry.plugin, "on_resume", None)
            if hook is None:
                continue
            try:
                hook()
            except Exception as e:
                logger.warning("Scheduler: on_resume() of %s failed: %s", entry.plugin.plugin_name, e)

    async def _sleep(self, seconds: float) -> None:
        if self._idle_factor == 1.0:
            await asyncio.sleep(seconds)
            return
        if self._is_idle():
            if not self._idle:
                self._idle = True
                await self._notify_idle()
                # If client activity resumed while on_idle() ran, skip the idle sleep.
                if not self._idle:
                    return
            seconds *= self._idle_factor
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except TimeoutError:
            pass

    def _config_float(self, section: str, key: str, default: float) -> float:
        try:
            return float(self.config.get(section, key, default))
        except (TypeError, ValueError):
            return default

    # ------------------------------------------------------------ register

    def register(
        self,
        plugin: GlancesPluginBase,
        refresh_time: float | None = None,
    ) -> None:
        """Register `plugin` with its refresh interval.

        Precedence for `refresh_time`:
        1. Explicit `refresh_time=` argument
        2. `[<plugin_name>] refresh` (v4 key) or `refresh_time` (alias)
        3. `plugin.DEFAULT_REFRESH_TIME` (the plugin's own intended cadence)
        4. `[global] refresh` (v4 key) or `refresh_time` (alias)
        5. `_DEFAULT_REFRESH_TIME` (2.0s)
        """
        if self._running:
            raise RuntimeError("Cannot register a plugin while the scheduler is running")

        if any(entry.plugin is plugin for entry in self._entries):
            raise ValueError(f"Plugin {plugin.plugin_name!r} is already registered")

        if refresh_time is None and plugin.SCHEDULE_AT_GLOBAL_REFRESH:
            # This plugin's `[<plugin>] refresh` throttles its own background
            # source poll, NOT its publication cadence (e.g. `ports`, whose
            # ThreadScanner fills the scan list asynchronously). It must be
            # published at the fast global cadence so the TUI reflects the
            # scan's progress promptly. See GlancesPluginBase.SCHEDULE_AT_GLOBAL_REFRESH.
            rt = self._global_refresh_time()
        else:
            # getattr: test rigs register duck-typed fakes that do not derive
            # from GlancesPluginBase (mirrors alerts's EMITS_ALERTS read).
            rt = self._resolve_refresh_time(
                plugin.plugin_name,
                refresh_time,
                getattr(plugin, "DEFAULT_REFRESH_TIME", None),
            )
        if rt <= 0:
            raise ValueError(f"refresh_time for {plugin.plugin_name!r} must be > 0, got {rt}")

        self._entries.append(_PluginEntry(plugin=plugin, refresh_time=rt))

    def register_exporter(self, exporter: GlancesExportBase) -> None:
        """Register an export module. Its loop starts with `run_forever()`.

        Unlike plugins, exporters share ONE loop and ONE cadence
        (`[export] refresh`): a backend write is a batch operation, and
        staggering it per plugin would multiply round-trips for no gain.
        """
        if self._running:
            raise RuntimeError("Cannot register an exporter while the scheduler is running")
        self._exporters.append(exporter)

    def _resolve_refresh_time(
        self,
        plugin_name: str,
        explicit: float | None,
        plugin_default: float | None = None,
    ) -> float:
        if explicit is not None:
            return float(explicit)
        # Per-plugin section then global, each honouring the documented v4
        # key `refresh` first and the `refresh_time` alias second. A
        # sentinel of -1.0 (unset) falls through to the next source rather
        # than latching. Historically the scheduler read only `refresh_time`,
        # so every shipped `[<plugin>] refresh=N` (e.g. `[sensors] refresh=10`)
        # was silently ignored and expensive plugins polled at the global
        # rate — a real CPU regression. See config's `refresh` docs.
        per_plugin = self._config_refresh(plugin_name)
        if per_plugin > 0:
            return per_plugin
        # The plugin's own intended cadence, ahead of the global fallback.
        # Keeps an expensive plugin (sensors: 145ms/cycle) off the 2s global
        # rate for a user whose config has no `[<plugin>] refresh` key,
        # without a central list of per-plugin values to maintain.
        # See GlancesPluginBase.DEFAULT_REFRESH_TIME.
        if plugin_default is not None and plugin_default > 0:
            return float(plugin_default)
        glob = self._config_refresh("global")
        if glob > 0:
            return glob
        return _DEFAULT_REFRESH_TIME

    def _config_refresh(self, section: str) -> float:
        """Return the refresh interval from `[section] refresh|refresh_time`, else -1.0."""
        for key in ("refresh", "refresh_time"):
            try:
                value = float(self.config.get(section, key, -1.0))
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
        return -1.0

    def _global_refresh_time(self) -> float:
        """Resolve `[global] refresh|refresh_time`, falling back to the default.

        Reuses `_config_refresh` so this is the same source of truth used at
        registration time — no second place defines the global cadence.
        """
        glob = self._config_refresh("global")
        return glob if glob > 0 else _DEFAULT_REFRESH_TIME

    def _export_refresh_time(self) -> float:
        """Cadence of the export loop.

        Delegates to the export layer so the exporters and the loop never read `[export] refresh`
        differently.
        """
        from glances.exports.export_base import resolve_export_refresh

        return resolve_export_refresh(self.config, self._global_refresh_time())

    # ------------------------------------------------------------ run/stop

    async def run_forever(self, stop_after: int | None = None) -> None:
        """Start one task per registered plugin and block until cancelled.

        Returns cleanly when `stop()` is called from another coroutine.
        Raises only on programmer error (e.g. running with zero plugins
        registered).

        `stop_after` (`--stop-after` under `--quiet`, where no TUI or stdout
        printer counts the refreshes): return after that many export cycles,
        or that many global refreshes when no exporter is registered.
        """
        if self._running:
            raise RuntimeError("Scheduler is already running")
        if not self._entries:
            raise RuntimeError("Cannot run scheduler with no registered plugins")

        self._running = True
        # A one-shot export has no later cycle to pick up a slow plugin.
        # Never hold up a continuing export stream for the first snapshot.
        wait_for_stats = stop_after == 1 and any(exporter.WAIT_FOR_FIRST_UPDATE for exporter in self._exporters)
        first_updates: dict[asyncio.Future[None], str] = {}
        for entry in self._entries:
            first_update = None
            if wait_for_stats and getattr(entry.plugin, "EXPORTABLE", True):
                first_update = asyncio.get_running_loop().create_future()
                first_updates[first_update] = entry.plugin.plugin_name
            self._tasks.append(asyncio.create_task(self._plugin_loop(entry, first_update)))
        if self._exporters:
            self._tasks.append(asyncio.create_task(self._export_loop(first_updates, stop_after)))
        try:
            if stop_after is None:
                # return_exceptions=True so a single task raising does not
                # propagate out of gather and tear the rest down.
                await asyncio.gather(*self._tasks, return_exceptions=True)
            else:
                if self._exporters:
                    await asyncio.gather(self._tasks[-1], return_exceptions=True)
                else:
                    await asyncio.sleep(stop_after * self._global_refresh_time())
                # Cancelled here, while `_tasks` still holds them: `stop()`
                # finds the list empty once this returns.
                for task in self._tasks:
                    task.cancel()
                await asyncio.gather(*self._tasks, return_exceptions=True)
        finally:
            self._running = False
            self._tasks = []

    async def stop(self) -> None:
        """Cancel every plugin loop, then let each plugin release resources."""
        for task in self._tasks:
            task.cancel()
        # Drain cancellations. `return_exceptions=True` swallows the
        # `CancelledError` we just raised on each task.
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        # Teardown hook: let each plugin release long-lived resources
        # (e.g. containers' engine streaming threads). Run in a thread so a
        # blocking join cannot stall the event loop, and guard each so one
        # failing teardown cannot block the others.
        for entry in self._entries:
            try:
                await asyncio.to_thread(entry.plugin.stop)
            except Exception as e:
                logger.warning("Scheduler: stop() of %s failed: %s", entry.plugin.plugin_name, e)
        for exporter in self._exporters:
            try:
                await asyncio.to_thread(exporter.exit)
            except Exception as e:
                logger.warning(
                    "Scheduler: exit() of export %s failed: %s",
                    exporter.export_name or type(exporter).__name__,
                    e,
                )

    # ------------------------------------------------------------ internals

    async def run_cycle(self) -> None:
        """Update every registered plugin once, concurrently, then return.

        For `--memory-leak`: once this returns no plugin work is in flight, so
        a `tracemalloc` snapshot taken then is comparable to the next one. The
        per-plugin loops of `run_forever()` never offer such a point.
        """
        await asyncio.gather(*(self._update_once(entry) for entry in self._entries))

    async def _update_once(self, entry: _PluginEntry) -> None:
        """One `update()` of `entry`'s plugin, then the optional alerts ingest."""
        plugin_name = entry.plugin.plugin_name
        try:
            await entry.plugin.update()
        except Exception as e:
            # Defensive: GlancesPluginBase.update() already swallows.
            # This catches anything a future plugin override might leak.
            logger.warning("Scheduler caught exception from %s: %s", plugin_name, e)
        if self.alerts is not None:
            try:
                await self.alerts.ingest_plugin(entry.plugin)
            except Exception as e:
                # Defensive: alerts must never tear down the loop either.
                logger.warning("Alerts ingest failed for %s: %s", plugin_name, e)

    async def _plugin_loop(self, entry: _PluginEntry, first_update: asyncio.Future[None] | None) -> None:
        """Per-plugin loop: `update()` → optional alerts ingest → `sleep`, forever.

        The *first* sleep of each loop uses `min(global_refresh,
        entry.refresh_time)` instead of `entry.refresh_time`; every
        subsequent sleep uses the plugin's own `refresh_time` as before.
        Symptom this fixes: plugins that launch a background scan from
        `update()` (e.g. `ports`) publish a placeholder payload on their
        first call (every status still `None`, "Scanning"...) and only fill
        in real values on the *next* call. With a long per-plugin `refresh`
        (`[ports] refresh=30`, `60`...) that next call — and the first
        useful publication — was delayed by the whole interval, so the UI
        showed nothing for up to a minute. v4 avoided this by
        continuously re-publishing from a single global loop. Using the
        global cadence for just the first sleep gets real values on screen
        within a couple of seconds again, while `min(...)` guarantees a
        plugin configured *faster* than the global refresh is never slowed
        down by this.
        """
        first_cycle = True
        while True:
            await self._update_once(entry)
            if first_cycle:
                if first_update is not None:
                    first_update.set_result(None)
                sleep_time = min(self._global_refresh_time(), entry.refresh_time)
                first_cycle = False
            else:
                sleep_time = entry.refresh_time
            await self._sleep(sleep_time)

    async def _export_loop(self, first_updates: dict[asyncio.Future[None], str], stop_after: int | None = None) -> None:
        """Single loop driving every registered exporter, forever.

        One `to_thread` handoff per exporter per tick — never per plugin.
        Every exporter here is blocking (file IO, HTTP clients), and a
        handoff costs ~307 µs, so 34 plugins × N exporters per tick would
        dominate the cycle.

        An exporter that raises is logged and kept: a backend that is
        momentarily down must not cost the operator their other exports,
        nor silently stop exporting once it comes back.

        The export interval is resolved ONCE, here, before the loop starts
        — not on every tick. `_export_refresh_time()` reaches
        `resolve_export_refresh()`, which logs a WARNING whenever
        `[export] refresh` is clamped up to the global refresh; resolving
        it every tick would repeat that warning on every export cycle
        (e.g. ~43000 times a day at `[export] refresh=1` / `[global]
        refresh=2`). Mirrors `_plugin_loop()`, which resolves its interval
        once at `register()` rather than on every iteration.
        """
        sleep_time = self._export_refresh_time()
        exporters = self._exporters
        if first_updates:
            # Let other exporters take their usual first batch before waiting.
            exporters = sorted(exporters, key=lambda exporter: exporter.WAIT_FOR_FIRST_UPDATE)
        cycles = 0
        while True:
            plugins = [entry.plugin for entry in self._entries]
            for exporter in exporters:
                if first_updates and exporter.WAIT_FOR_FIRST_UPDATE:
                    _, pending = await asyncio.wait(first_updates, timeout=_FIRST_COLLECTION_TIMEOUT)
                    if pending:
                        late = sorted(first_updates[future] for future in pending)
                        logger.warning("Exporting snapshot without waiting any longer for %s", ", ".join(late))
                    first_updates.clear()
                try:
                    await asyncio.to_thread(exporter.update, plugins)
                except Exception as e:
                    logger.warning("Export %s failed: %s", exporter.export_name or type(exporter).__name__, e)
            cycles += 1
            if stop_after is not None and cycles >= stop_after:
                return
            await asyncio.sleep(sleep_time)


class _PluginEntry:
    """Internal record holding a plugin and its resolved refresh interval."""

    __slots__ = ("plugin", "refresh_time")

    def __init__(self, plugin: GlancesPluginBase, refresh_time: float) -> None:
        self.plugin = plugin
        self.refresh_time = refresh_time
