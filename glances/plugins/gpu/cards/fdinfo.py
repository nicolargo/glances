#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Per-process GPU usage from the DRM fdinfo interface (AMD and Intel)."""

# Every DRM client (an open GPU context) exposes its usage in
# /proc/<pid>/fdinfo/<fd>: cumulative engine busy time (drm-engine-*,
# nanoseconds) and memory (drm-memory-* for amdgpu, drm-resident-* for
# i915/xe). The busy percentage of a process is the delta of its counters over
# the delta of wall-clock time, as the card backends already do per device.
#
# See: https://docs.kernel.org/gpu/drm-usage-stats.html

import os
import time
from collections.abc import Callable
from dataclasses import dataclass

from glances.logger import logger
from glances.plugins.gpu.cards.arm import _parse_memory

PROC_ROOT_FOLDER: str = '/proc'
DRM_DEV_PREFIX: str = '/dev/dri/'


@dataclass
class Device:
    """One GPU a DRM client can be attributed to."""

    gpu_id: str
    driver: str | None
    pdev: str | None
    # (local_bytes, system_bytes) of a process on this device -> % of the card memory.
    mem_percent: Callable[[int, int], float | None]


def parse_client(text: str) -> dict | None:
    """Parse a /proc/*/fdinfo/* file, or return None when it is not a DRM client."""
    if not text or 'drm-driver:' not in text:
        return None

    driver = pdev = client_id = None
    engine_ns = 0
    resident: dict[str, int] = {}
    memory: dict[str, int] = {}

    for line in text.splitlines():
        key, _, value = line.partition(':')
        key, value = key.strip(), value.strip()
        if key == 'drm-driver':
            driver = value
        elif key == 'drm-pdev':
            pdev = value
        elif key == 'drm-client-id':
            client_id = value
        elif key.startswith('drm-engine-') and not key.startswith('drm-engine-capacity'):
            parts = value.split()
            if len(parts) == 2 and parts[1] == 'ns' and parts[0].isdigit():
                engine_ns += int(parts[0])
        elif key.startswith(('drm-resident-', 'drm-memory-')):
            region = _region(key.split('-', 2)[2])
            parsed = _parse_memory(value)
            if region and parsed is not None:
                target = resident if key.startswith('drm-resident-') else memory
                target[region] = target.get(region, 0) + parsed

    if driver is None:
        return None

    # Newer amdgpu kernels report both counters for the same buffers: do not add them.
    mem = {**memory, **resident}
    return {
        'driver': driver,
        'pdev': pdev,
        'client_id': client_id,
        'engine_ns': engine_ns,
        'mem_local': mem.get('local', 0),
        'mem_system': mem.get('system', 0),
    }


def _region(name: str) -> str | None:
    """Map a memory region (``vram``, ``local0``, ``gtt``, ``system0``) to local/system memory."""
    if name.startswith(('vram', 'local')):
        return 'local'
    if name.startswith(('gtt', 'system')):
        return 'system'
    # cpu, stolen-*, or a region we do not know about.
    return None


class ProcessSampler:
    """Turn the cumulative per-process engine counters into per-process GPU stats."""

    def __init__(self, devices: list[Device], proc_root: str = PROC_ROOT_FOLDER) -> None:
        """Sample the DRM clients of `devices` found under `proc_root`."""
        self.devices = devices
        self.proc_root = proc_root
        self._last_ns: dict[tuple[int, str], int] = {}
        self._last_time: float | None = None
        # False when the last scan could not read every process (not root): a process
        # missing from the result may still use the GPU.
        self.complete = True
        # The processes of the last scan whose file descriptors could be read: one of them
        # missing from the result uses no GPU, any other may.
        self.inspected: set[int] = set()

    def _attribute(self, record: dict) -> Device | None:
        """Return the device an fdinfo record belongs to."""
        for device in self.devices:
            if record['pdev'] and record['pdev'] == device.pdev:
                return device
        # No usable pdev: the driver identifies the card only when it is the sole one.
        same_driver = [d for d in self.devices if d.driver == record['driver']]
        return same_driver[0] if len(same_driver) == 1 else None

    def _read_fd(self, pid: str, fd: str) -> tuple[dict | None, bool]:
        """Return (the DRM client record of one fd or None, False if it was unreadable for lack of permission)."""
        try:
            # One readlink is far cheaper than reading the fdinfo of every fd.
            if not os.readlink(os.path.join(self.proc_root, pid, 'fd', fd)).startswith(DRM_DEV_PREFIX):
                return None, True
            with open(os.path.join(self.proc_root, pid, 'fdinfo', fd)) as f:
                return parse_client(f.read()), True
        except PermissionError:
            return None, False
        except OSError:
            # The fd was closed mid-scan.
            return None, True

    def _read_process(self, pid: str) -> tuple[list[dict], bool]:
        """Return (the DRM client records of every fd of a process, False if some were unreadable)."""
        try:
            fds = os.listdir(os.path.join(self.proc_root, pid, 'fd'))
        except PermissionError:
            # Belongs to another user.
            return [], False
        except OSError:
            # The process exited.
            return [], True
        records, readable = [], True
        for fd in fds:
            record, fd_readable = self._read_fd(pid, fd)
            readable = readable and fd_readable
            if record is not None:
                records.append(record)
        return records, readable

    def _scan(self) -> dict[tuple[int, str], dict]:
        """Return {(pid, gpu_id): {engine_ns, mem_local, mem_system}} for every visible client."""
        found: dict[tuple[int, str], dict] = {}
        self.complete = True
        self.inspected = set()
        seen_clients: set[tuple[str, str | None, str]] = set()
        try:
            pids = [p for p in os.listdir(self.proc_root) if p.isdigit()]
        except OSError as e:
            logger.debug(f'GPU: cannot list {self.proc_root}: {e}')
            self.complete = False
            return found

        for pid in pids:
            records, readable = self._read_process(pid)
            if readable:
                self.inspected.add(int(pid))
            else:
                self.complete = False
            for record in records:
                if (device := self._attribute(record)) is None:
                    continue
                # The same client shows up on every fd sharing it (dup, fork).
                if record['client_id'] is not None:
                    client = (record['driver'], record['pdev'], record['client_id'])
                    if client in seen_clients:
                        continue
                    seen_clients.add(client)
                entry = found.setdefault((int(pid), device.gpu_id), {'engine_ns': 0, 'mem_local': 0, 'mem_system': 0})
                for key in entry:
                    entry[key] += record[key]
        return found

    def get_process_stats(self) -> list[dict]:
        """Return one ``{pid, gpu_id, proc, mem}`` entry per (process, GPU)."""
        if not self.devices:
            return []
        return self.stats_from(self._scan())

    def stats_from(self, found: dict[tuple[int, str], dict]) -> list[dict]:
        """Turn a scan, {(pid, gpu_id): {engine_ns, mem_local, mem_system}}, into the per-process stats."""
        # `proc` is None on the first call: there are no previous counters to diff.
        now = time.monotonic()
        elapsed = None if self._last_time is None else now - self._last_time
        by_id = {d.gpu_id: d for d in self.devices}

        stats = []
        for (pid, gpu_id), usage in found.items():
            proc = None
            previous = self._last_ns.get((pid, gpu_id))
            if elapsed and previous is not None:
                # Engines run in parallel, so busy time can exceed wall-clock time.
                proc = max(0.0, min(100.0, max(0, usage['engine_ns'] - previous) / (elapsed * 1e9) * 100))
            stats.append(
                {
                    'pid': pid,
                    'gpu_id': gpu_id,
                    'proc': proc,
                    'mem': by_id[gpu_id].mem_percent(usage['mem_local'], usage['mem_system']),
                }
            )
        self._last_ns = {key: usage['engine_ns'] for key, usage in found.items()}
        self._last_time = now
        return stats
