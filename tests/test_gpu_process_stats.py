#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Tests for the per-process GPU usage (AMD, Intel and NVIDIA backends, gpu and processlist plugins)."""

from __future__ import annotations

import os
import shutil
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from glances.config import GlancesConfig
from glances.globals import LINUX
from glances.plugins.gpu.cards import fdinfo, nvidia
from glances.plugins.gpu.cards import intel as intel_backend
from glances.plugins.gpu.cards.amd import AmdGPU
from glances.plugins.gpu.cards.fdinfo import Device, ProcessSampler, parse_client
from glances.plugins.gpu.cards.intel import IntelGPU
from glances.plugins.gpu.model import PluginModel as GpuModel
from glances.stats_store import StatsStore

AMD_DRM_ROOT = './tests-data/plugins/gpu/amd/sys/class/drm'
INTEL_DRM_ROOT = './tests-data/plugins/gpu/intel/sys/class/drm'

AMD_FDINFO = (
    "drm-driver:\tamdgpu\n"
    "drm-pdev:\t0000:03:00.0\n"
    "drm-client-id:\t7\n"
    "drm-memory-vram:\t524288 KiB\n"
    "drm-memory-gtt:\t1024 KiB\n"
    "drm-engine-gfx:\t{gfx} ns\n"
    "drm-engine-compute:\t0 ns\n"
)
INTEL_FDINFO = (
    "drm-driver:\ti915\n"
    "drm-pdev:\t0000:00:02.0\n"
    "drm-client-id:\t{client}\n"
    "drm-resident-system0:\t{system} KiB\n"
    "drm-engine-render:\t{render} ns\n"
    "drm-engine-capacity-render:\t1\n"
)


def _fake_proc(root, pid: int, text: str, fd: int = 4) -> None:
    """Create /proc/<pid>/fd/<fd> -> a DRM node, and its fdinfo."""
    (root / str(pid) / "fd").mkdir(parents=True, exist_ok=True)
    (root / str(pid) / "fdinfo").mkdir(parents=True, exist_ok=True)
    link = root / str(pid) / "fd" / str(fd)
    if not link.is_symlink():
        link.symlink_to("/dev/dri/renderD128")
    (root / str(pid) / "fdinfo" / str(fd)).write_text(text)


class TestParseClient:
    def test_amdgpu_memory_and_engines(self):
        record = parse_client(AMD_FDINFO.format(gfx=5000))
        assert record['driver'] == 'amdgpu'
        assert record['pdev'] == '0000:03:00.0'
        assert record['engine_ns'] == 5000
        assert record['mem_local'] == 524288 * 1024
        assert record['mem_system'] == 1024 * 1024

    def test_i915_resident_memory(self):
        record = parse_client(INTEL_FDINFO.format(client=1, system=2048, render=10))
        assert record['mem_system'] == 2048 * 1024
        assert record['mem_local'] == 0
        # drm-engine-capacity-* is a count, not a time.
        assert record['engine_ns'] == 10

    def test_resident_wins_over_memory_for_the_same_region(self):
        text = "drm-driver:\tamdgpu\ndrm-memory-vram:\t100 KiB\ndrm-resident-vram:\t60 KiB\n"
        assert parse_client(text)['mem_local'] == 60 * 1024

    def test_not_a_drm_fd(self):
        assert parse_client("pos:\t0\nflags:\t02100002\n") is None
        assert parse_client("") is None


class TestProcessSampler:
    @pytest.fixture
    def sampler(self, tmp_path):
        device = Device(gpu_id='amd0', driver='amdgpu', pdev='0000:03:00.0', mem_percent=lambda local, _s: local / 10)
        return ProcessSampler([device], str(tmp_path)), tmp_path

    def test_first_call_has_memory_but_no_percent(self, sampler):
        s, root = sampler
        _fake_proc(root, 100, AMD_FDINFO.format(gfx=1000))
        (entry,) = s.get_process_stats()
        assert entry['pid'] == 100
        assert entry['gpu_id'] == 'amd0'
        assert entry['proc'] is None
        assert entry['mem'] == 524288 * 1024 / 10

    def test_percent_is_the_engine_time_delta_over_wall_clock(self, sampler):
        s, root = sampler
        _fake_proc(root, 100, AMD_FDINFO.format(gfx=0))
        with patch.object(fdinfo.time, 'monotonic', side_effect=[10.0, 12.0]):
            s.get_process_stats()
            # 1 s of engine time over a 2 s window: 50 %.
            _fake_proc(root, 100, AMD_FDINFO.format(gfx=1_000_000_000))
            (entry,) = s.get_process_stats()
        assert entry['proc'] == pytest.approx(50.0)

    def test_percent_is_clamped_to_100(self, sampler):
        s, root = sampler
        _fake_proc(root, 100, AMD_FDINFO.format(gfx=0))
        with patch.object(fdinfo.time, 'monotonic', side_effect=[10.0, 11.0]):
            s.get_process_stats()
            _fake_proc(root, 100, AMD_FDINFO.format(gfx=5_000_000_000))
            (entry,) = s.get_process_stats()
        assert entry['proc'] == 100.0

    def test_two_fds_of_one_client_count_once(self, sampler):
        s, root = sampler
        _fake_proc(root, 100, AMD_FDINFO.format(gfx=1000), fd=4)
        _fake_proc(root, 100, AMD_FDINFO.format(gfx=1000), fd=5)
        assert len(s.get_process_stats()) == 1

    def test_non_drm_fds_and_unmatched_devices_are_skipped(self, sampler):
        s, root = sampler
        _fake_proc(root, 100, AMD_FDINFO.format(gfx=1000).replace('0000:03:00.0', '0000:09:00.0'))
        # Another driver on another card: the single-driver fallback must not claim it.
        _fake_proc(root, 101, INTEL_FDINFO.format(client=2, system=1, render=1))
        (root / '102' / 'fd').mkdir(parents=True)
        (root / '102' / 'fd' / '3').symlink_to('/dev/null')
        # amdgpu, unknown pdev, but the only amdgpu card: attributed to it.
        assert [e['pid'] for e in s.get_process_stats()] == [100]

    def test_several_gpus_are_told_apart_by_pdev(self, tmp_path):
        devices = [
            Device('amd0', 'amdgpu', '0000:03:00.0', lambda *_: None),
            Device('amd1', 'amdgpu', '0000:04:00.0', lambda *_: None),
        ]
        _fake_proc(tmp_path, 100, AMD_FDINFO.format(gfx=1))
        _fake_proc(tmp_path, 200, AMD_FDINFO.format(gfx=1).replace('0000:03:00.0', '0000:04:00.0').replace('7', '8'))
        stats = ProcessSampler(devices, str(tmp_path)).get_process_stats()
        assert {(e['pid'], e['gpu_id']) for e in stats} == {(100, 'amd0'), (200, 'amd1')}

    def test_exited_process_is_forgotten(self, sampler):
        s, root = sampler
        _fake_proc(root, 100, AMD_FDINFO.format(gfx=1000))
        s.get_process_stats()
        (root / '100' / 'fd' / '4').unlink()
        assert s.get_process_stats() == []
        assert s._last_ns == {}

    def test_missing_proc_root(self, tmp_path):
        device = Device('amd0', 'amdgpu', None, lambda *_: None)
        assert ProcessSampler([device], str(tmp_path / 'nope')).get_process_stats() == []

    def test_no_device(self, tmp_path):
        assert ProcessSampler([], str(tmp_path)).get_process_stats() == []


@pytest.mark.skipif(not LINUX, reason="sysfs / procfs only")
class TestVendorBackends:
    def test_amd_apu_memory_percent_is_of_vram_plus_gtt(self, tmp_path):
        backend = AmdGPU(drm_root_folder=AMD_DRM_ROOT, proc_root_folder=str(tmp_path))
        _fake_proc(tmp_path, 100, AMD_FDINFO.format(gfx=1000))
        (entry,) = backend.get_process_stats()
        # The fixture card is an APU (it has a northbridge voltage): VRAM and GTT share system memory,
        # as in the device-level figure. The process holds 512 MiB of VRAM and 1 MiB of GTT.
        vram_total = int(open(f'{AMD_DRM_ROOT}/card0/device/mem_info_vram_total').read())
        gtt_total = int(open(f'{AMD_DRM_ROOT}/card0/device/mem_info_gtt_total').read())
        assert entry['gpu_id'] == 'amd0'
        assert entry['mem'] == pytest.approx((513 * 1024 * 1024) / (vram_total + gtt_total) * 100)

    def test_amd_discrete_memory_percent_is_of_vram(self, tmp_path):
        drm = tmp_path / 'drm'
        shutil.copytree(AMD_DRM_ROOT, drm)
        # No northbridge voltage: a discrete card, VRAM only.
        (drm / 'card0' / 'device' / 'hwmon' / 'hwmon0' / 'in1_input').unlink()
        proc = tmp_path / 'proc'
        backend = AmdGPU(drm_root_folder=str(drm), proc_root_folder=str(proc))
        _fake_proc(proc, 100, AMD_FDINFO.format(gfx=1000))
        (entry,) = backend.get_process_stats()
        # 512 MiB of the fixture's 2 GiB of VRAM.
        assert entry['mem'] == pytest.approx(25.0)

    def test_intel_integrated_memory_is_of_system_memory(self, tmp_path):
        (tmp_path / 'meminfo').write_text("MemTotal:       1048576 kB\n")
        backend = IntelGPU(drm_root_folder=INTEL_DRM_ROOT, proc_root_folder=str(tmp_path))
        _fake_proc(tmp_path, 100, INTEL_FDINFO.format(client=1, system=262144, render=1000))
        (entry,) = backend.get_process_stats()
        assert entry['gpu_id'] == 'intel0'
        assert entry['mem'] == pytest.approx(25.0)


class TestIntelProcessMemory:
    """Per-process memory of a discrete card is over its local aperture, as the card-level figure."""

    GIB = 1024**3

    @pytest.fixture
    def aperture(self, monkeypatch):
        monkeypatch.setattr(intel_backend, 'get_local_mem_capacity', lambda device_folder: 4 * self.GIB)

    def test_discrete_memory_is_a_share_of_the_aperture(self, aperture):
        assert intel_backend.get_process_mem_percent('card0', '/proc/meminfo', self.GIB, 0) == pytest.approx(25.0)

    def test_a_process_above_the_aperture_has_no_percentage(self, aperture):
        # Resizable BAR off: the aperture is smaller than VRAM. Not 100%, which would be wrong.
        assert intel_backend.get_process_mem_percent('card0', '/proc/meminfo', 5 * self.GIB, 0) is None

    def test_an_unreadable_aperture_has_no_percentage(self, monkeypatch):
        monkeypatch.setattr(intel_backend, 'get_local_mem_capacity', lambda device_folder: None)
        assert intel_backend.get_process_mem_percent('card0', '/proc/meminfo', self.GIB, 0) is None

    def test_a_process_with_only_system_memory_is_over_mem_total(self, tmp_path):
        meminfo = tmp_path / 'meminfo'
        meminfo.write_text("MemTotal:       1048576 kB\n")
        assert intel_backend.get_process_mem_percent('card0', str(meminfo), 0, 262144 * 1024) == pytest.approx(25.0)


class TestNvidia:
    @pytest.fixture
    def backend(self, monkeypatch):
        class NVMLError(Exception):
            pass

        def util(handle, since):
            if handle == 'gpu1':
                raise NVMLError("not found")
            return [SimpleNamespace(pid=10, smUtil=42, timeStamp=500), SimpleNamespace(pid=11, smUtil=7, timeStamp=600)]

        fake = SimpleNamespace(
            NVMLError=NVMLError,
            nvmlDeviceGetMemoryInfo=lambda h: SimpleNamespace(total=1000),
            nvmlDeviceGetComputeRunningProcesses=lambda h: [SimpleNamespace(pid=10, usedGpuMemory=250)],
            nvmlDeviceGetGraphicsRunningProcesses=lambda h: [SimpleNamespace(pid=12, usedGpuMemory=None)],
            nvmlDeviceGetProcessUtilization=util,
        )
        monkeypatch.setattr(nvidia, 'pynvml', fake, raising=False)
        gpu = nvidia.NvidiaGPU()
        gpu.device_handles = ['gpu0', 'gpu1']
        return gpu

    def test_memory_and_utilisation_per_process_and_gpu(self, backend):
        stats = {(e['pid'], e['gpu_id']): e for e in backend.get_process_stats()}
        assert stats[(10, 'nvidia0')]['proc'] == 42.0
        assert stats[(10, 'nvidia0')]['mem'] == 25.0
        # Utilisation without a memory entry, and memory the driver does not report.
        assert stats[(11, 'nvidia0')]['mem'] is None
        assert stats[(12, 'nvidia0')]['proc'] is None
        assert stats[(12, 'nvidia0')]['mem'] is None

    def test_a_gpu_without_utilisation_samples_still_reports_memory(self, backend):
        stats = {(e['pid'], e['gpu_id']): e for e in backend.get_process_stats()}
        assert stats[(10, 'nvidia1')]['proc'] is None
        assert stats[(10, 'nvidia1')]['mem'] == 25.0

    def test_the_sample_timestamp_moves_forward(self, backend):
        backend.get_process_stats()
        assert backend._last_sample_ts == {0: 600}


class _Backend:
    def __init__(self, entries):
        self.entries = entries

    def get_device_stats(self):
        return [{"key": "gpu_id", "gpu_id": "g0", "name": "x", "mem": 1, "proc": 1, "temperature": None}]

    def get_process_stats(self):
        return self.entries

    def exit(self):
        pass


@pytest.fixture
def store() -> StatsStore:
    return StatsStore()


@pytest.fixture
def config(tmp_path, monkeypatch) -> GlancesConfig:
    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "etc" / "glances.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return GlancesConfig()


@pytest.mark.asyncio
class TestGpuPlugin:
    async def test_a_process_on_two_gpus_reports_the_busiest(self, store, config):
        plugin = GpuModel(store, config)
        plugin._backends = [
            _Backend([{"pid": 1, "gpu_id": "a", "proc": 10.0, "mem": 5.0}]),
            _Backend(
                [
                    {"pid": 1, "gpu_id": "b", "proc": 60.0, "mem": None},
                    {"pid": 2, "gpu_id": "b", "proc": None, "mem": 1.0},
                ]
            ),
        ]
        await plugin.update()
        assert store.get("gpu")["processes"] == {1: {"proc": 60.0, "mem": 5.0}, 2: {"proc": None, "mem": 1.0}}

    async def test_a_failing_backend_does_not_drop_the_others(self, store, config):
        class Boom(_Backend):
            def get_process_stats(self):
                raise OSError("gone")

        plugin = GpuModel(store, config)
        plugin._backends = [Boom([]), _Backend([{"pid": 1, "gpu_id": "a", "proc": 1.0, "mem": 2.0}])]
        await plugin.update()
        assert store.get("gpu")["processes"] == {1: {"proc": 1.0, "mem": 2.0}}

    async def test_a_backend_without_process_stats_is_skipped(self, store, config):
        plugin = GpuModel(store, config)
        backend = _Backend([])
        backend.get_process_stats = None
        plugin._backends = [backend]
        await plugin.update()
        assert store.get("gpu")["processes"] == {}

    async def test_disable_processes_stops_the_collection(self, store, tmp_path, monkeypatch):
        cfg_dir = tmp_path / "xdg" / "glances"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "glances.conf").write_text("[gpu]\ndisable_processes=True\n")
        monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "etc" / "glances.conf")
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        plugin = GpuModel(store, GlancesConfig())
        backend = _Backend([{"pid": 1, "gpu_id": "a", "proc": 1.0, "mem": 2.0}])
        backend.get_process_stats = lambda: pytest.fail("must not be collected")
        plugin._backends = [backend]
        await plugin.update()
        assert "processes" not in store.get("gpu")


class TestCompleteView:
    def test_an_unreadable_process_makes_the_view_partial(self, tmp_path):
        device = Device('amd0', 'amdgpu', None, lambda *_: None)
        sampler = ProcessSampler([device], str(tmp_path))
        _fake_proc(tmp_path, 100, AMD_FDINFO.format(gfx=1))
        sampler.get_process_stats()
        assert sampler.complete is True
        (tmp_path / '100' / 'fd').chmod(0)
        try:
            if os.access(tmp_path / '100' / 'fd', os.R_OK):
                pytest.skip("permissions are not enforced (root)")
            sampler.get_process_stats()
            assert sampler.complete is False
        finally:
            (tmp_path / '100' / 'fd').chmod(0o755)

    @pytest.mark.asyncio
    async def test_the_plugin_is_complete_only_if_every_backend_is(self, store, config):
        class Partial(_Backend):
            process_view_complete = False

        plugin = GpuModel(store, config)
        plugin._backends = [_Backend([]), Partial([])]
        await plugin.update()
        assert store.get("gpu")["processes_complete"] is False
        plugin._backends = [_Backend([])]
        await plugin.update()
        assert store.get("gpu")["processes_complete"] is True


@pytest.mark.skipif(not LINUX, reason="sysfs / procfs only")
class TestIntelSharedScan:
    """The device load and the per-process usage come from one walk of /proc per refresh."""

    @pytest.fixture
    def intel(self, tmp_path, monkeypatch):
        (tmp_path / 'meminfo').write_text("MemTotal:       1048576 kB\n")
        walks = []
        real = intel_backend.aggregate_fdinfo

        def counting(*args, **kwargs):
            walks.append(1)
            return real(*args, **kwargs)

        monkeypatch.setattr(intel_backend, 'aggregate_fdinfo', counting)
        _fake_proc(tmp_path, 100, INTEL_FDINFO.format(client=1, system=262144, render=1000))
        return IntelGPU(drm_root_folder=INTEL_DRM_ROOT, proc_root_folder=str(tmp_path)), walks, tmp_path

    def test_one_walk_serves_both_views(self, intel):
        backend, walks, _ = intel
        backend.get_device_stats()
        (entry,) = backend.get_process_stats()
        assert len(walks) == 1
        assert entry['pid'] == 100
        assert entry['mem'] == pytest.approx(25.0)

    def test_each_refresh_walks_once(self, intel):
        backend, walks, _ = intel
        for _ in range(3):
            backend.get_device_stats()
            backend.get_process_stats()
        assert len(walks) == 3

    def test_the_per_process_view_without_a_device_scan_walks_by_itself(self, intel):
        backend, walks, _ = intel
        assert len(backend.get_process_stats()) == 1
        assert len(walks) == 1

    def test_a_scan_is_consumed_once(self, intel):
        backend, walks, _ = intel
        backend.get_device_stats()
        backend.get_process_stats()
        backend.get_process_stats()
        assert len(walks) == 2

    def test_a_stale_scan_is_never_reused(self, intel):
        backend, walks, tmp_path = intel
        backend.get_device_stats()
        (tmp_path / '100' / 'fd' / '4').unlink()
        # A second device scan replaces the first one: the exited process is gone.
        backend.get_device_stats()
        assert backend.get_process_stats() == []

    def test_the_load_is_the_engine_time_delta(self, intel):
        backend, _, tmp_path = intel
        with patch.object(fdinfo.time, 'monotonic', side_effect=[10.0, 12.0]):
            backend.get_device_stats()
            backend.get_process_stats()
            _fake_proc(tmp_path, 100, INTEL_FDINFO.format(client=1, system=262144, render=1_000_000_000 + 1000))
            backend.get_device_stats()
            (entry,) = backend.get_process_stats()
        # 1 s of engine time over a 2 s window.
        assert entry['proc'] == pytest.approx(50.0)

    def test_an_unreadable_process_makes_the_shared_view_partial(self, intel):
        backend, _, tmp_path = intel
        backend.get_device_stats()
        backend.get_process_stats()
        assert backend.process_view_complete is True
        (tmp_path / '100' / 'fd').chmod(0)
        try:
            if os.access(tmp_path / '100' / 'fd', os.R_OK):
                pytest.skip("permissions are not enforced (root)")
            backend.get_device_stats()
            backend.get_process_stats()
            assert backend.process_view_complete is False
        finally:
            (tmp_path / '100' / 'fd').chmod(0o755)

    def test_a_host_without_an_intel_card_stays_complete_and_empty(self, tmp_path):
        backend = IntelGPU(drm_root_folder=str(tmp_path / 'nope'), proc_root_folder=str(tmp_path))
        backend.get_device_stats()
        assert backend.get_process_stats() == []
        assert backend.process_view_complete is True


@pytest.mark.asyncio
async def test_the_gpu_plugin_collects_the_cards_before_their_processes(store, config):
    calls = []

    class Ordered(_Backend):
        def get_device_stats(self):
            calls.append('device')
            return super().get_device_stats()

        def get_process_stats(self):
            calls.append('process')
            return []

    plugin = GpuModel(store, config)
    plugin._backends = [Ordered([])]
    await plugin.update()
    assert calls == ['device', 'process']


class TestInspectedProcesses:
    """A process the scan could read and did not find on the GPU uses none; any other may."""

    @staticmethod
    def _hide(path):
        path.chmod(0)
        if os.access(path, os.R_OK):
            path.chmod(0o755)
            pytest.skip("permissions are not enforced (root)")

    def test_the_sampler_lists_the_processes_it_could_read(self, tmp_path):
        sampler = ProcessSampler([Device('amd0', 'amdgpu', None, lambda *_: None)], str(tmp_path))
        _fake_proc(tmp_path, 100, AMD_FDINFO.format(gfx=1))
        (tmp_path / '200' / 'fd').mkdir(parents=True)
        (tmp_path / '300' / 'fd').mkdir(parents=True)
        self._hide(tmp_path / '300' / 'fd')
        try:
            sampler.get_process_stats()
            assert sampler.inspected == {100, 200}
            assert sampler.complete is False
        finally:
            (tmp_path / '300' / 'fd').chmod(0o755)

    def test_a_readable_system_inspects_everything(self, tmp_path):
        sampler = ProcessSampler([Device('amd0', 'amdgpu', None, lambda *_: None)], str(tmp_path))
        _fake_proc(tmp_path, 100, AMD_FDINFO.format(gfx=1))
        (tmp_path / '200' / 'fd').mkdir(parents=True)
        sampler.get_process_stats()
        assert sampler.complete is True
        assert sampler.inspected == {100, 200}

    @pytest.mark.skipif(not LINUX, reason="sysfs / procfs only")
    def test_the_shared_intel_scan_lists_them_too(self, tmp_path):
        backend = IntelGPU(drm_root_folder=INTEL_DRM_ROOT, proc_root_folder=str(tmp_path))
        _fake_proc(tmp_path, 100, INTEL_FDINFO.format(client=1, system=1, render=1))
        (tmp_path / '300' / 'fd').mkdir(parents=True)
        self._hide(tmp_path / '300' / 'fd')
        try:
            backend.get_device_stats()
            backend.get_process_stats()
            assert backend.inspected_pids == {100}
            assert backend.process_view_complete is False
        finally:
            (tmp_path / '300' / 'fd').chmod(0o755)

    @pytest.mark.skipif(not LINUX, reason="sysfs / procfs only")
    def test_a_complete_view_has_no_list(self, tmp_path):
        backend = IntelGPU(drm_root_folder=INTEL_DRM_ROOT, proc_root_folder=str(tmp_path))
        _fake_proc(tmp_path, 100, INTEL_FDINFO.format(client=1, system=1, render=1))
        backend.get_device_stats()
        backend.get_process_stats()
        assert backend.inspected_pids is None

    @pytest.mark.asyncio
    async def test_the_plugin_keeps_the_processes_every_partial_backend_could_read(self, store, config):
        class Partial(_Backend):
            process_view_complete = False

            def __init__(self, inspected):
                super().__init__([])
                self.inspected_pids = inspected

        plugin = GpuModel(store, config)
        # A complete backend (NVML-like) does not narrow the list.
        plugin._backends = [_Backend([]), Partial({1, 2, 3}), Partial({2, 3, 4})]
        await plugin.update()
        payload = store.get("gpu")
        assert payload["processes_complete"] is False
        assert payload["processes_inspected"] == [2, 3]

    @pytest.mark.asyncio
    async def test_a_complete_view_publishes_no_list(self, store, config):
        plugin = GpuModel(store, config)
        plugin._backends = [_Backend([])]
        await plugin.update()
        assert store.get("gpu")["processes_complete"] is True
        assert "processes_inspected" not in store.get("gpu")
