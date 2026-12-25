#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — unit tests for the `fs` plugin (collection)."""

from __future__ import annotations

import asyncio
import threading
from collections import namedtuple
from unittest.mock import patch

import pytest

from glances.config import GlancesConfig
from glances.plugins.fs.model import PluginModel
from glances.stats_store import StatsStore

# psutil stubs ------------------------------------------------------

Partition = namedtuple("sdiskpart", ["device", "mountpoint", "fstype", "opts"])
DiskUsage = namedtuple("sdiskusage", ["total", "used", "free", "percent"])


def _root(percent: float = 25.0) -> tuple[Partition, DiskUsage]:
    total = 500 * 1024**3
    used = int(total * percent / 100.0)
    return Partition("/dev/sda1", "/", "ext4", "rw,relatime"), DiskUsage(total, used, total - used, percent)


def _home(percent: float = 50.0) -> tuple[Partition, DiskUsage]:
    total = 1 * 1024**4
    used = int(total * percent / 100.0)
    return Partition("/dev/sda2", "/home", "ext4", "rw,relatime"), DiskUsage(total, used, total - used, percent)


# ----------------------------------------------------------- fixtures


@pytest.fixture
def store() -> StatsStore:
    return StatsStore()


@pytest.fixture
def config(tmp_path, monkeypatch) -> GlancesConfig:
    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "etc" / "glances.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return GlancesConfig()


def _config_with(tmp_path, monkeypatch, body: str) -> GlancesConfig:
    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "etc" / "glances.conf")
    xdg = tmp_path / "xdg"
    cfg_dir = xdg / "glances"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "glances.conf").write_text(body)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    return GlancesConfig()


def _patch_psutil(parts_and_usage):
    """Build patches for psutil.disk_partitions + disk_usage from a list of
    (Partition, DiskUsage) pairs. Returns an ExitStack-like context."""
    from contextlib import ExitStack

    stack = ExitStack()
    partitions = [p for p, _ in parts_and_usage]
    usages = {p.mountpoint: u for p, u in parts_and_usage}

    stack.enter_context(patch("glances.plugins.fs.model.psutil.disk_partitions", return_value=partitions))
    stack.enter_context(patch("glances.plugins.fs.model.psutil.disk_usage", side_effect=lambda mp: usages[mp]))
    return stack


# ---------------------------------------------------------- contract


def test_plugin_identity(store, config):
    plugin = PluginModel(store, config)
    assert plugin.plugin_name == "fs"
    assert plugin.IS_COLLECTION is True


def test_mnt_point_is_primary_key(store, config):
    fields = PluginModel(store, config)._fields
    assert fields["mnt_point"].get("primary_key") is True


def test_percent_is_watched_but_not_prominent(store, config):
    """fs.percent colours the Used cell when an alert fires but must NOT
    reverse-video it — the framework defaults missing ``prominent`` to
    True, so this requires an explicit False in the schema."""
    schema = PluginModel(store, config)._fields["percent"]
    assert schema["watched"] is True
    assert schema["prominent"] is False
    assert schema["unit"] == "percent"


def test_percent_default_thresholds_are_70_80_90(store, config):
    """Looser ladder than ``mem``/``memswap`` — filesystems often sit at
    60-70% on healthy hosts."""
    schema = PluginModel(store, config)._fields["percent"]
    assert schema["default_thresholds"] == {"careful": 70.0, "warning": 80.0, "critical": 90.0}


def test_size_used_free_are_bytes_not_watched(store, config):
    fields = PluginModel(store, config)._fields
    for name in ("size", "used", "free"):
        assert fields[name]["unit"] == "bytes", name
        assert fields[name].get("watched", False) is False, name


def test_fs_type_and_options_are_internal(store, config):
    """fs_type and options are kept in the payload for export but never
    surfaced in the UI."""
    fields = PluginModel(store, config)._fields
    assert fields["fs_type"].get("internal") is True
    assert fields["options"].get("internal") is True


# ---------------------------------------------------------- update pipeline


async def test_update_yields_one_entry_per_partition(store, config):
    plugin = PluginModel(store, config)
    with _patch_psutil([_root(), _home()]):
        await plugin.update()
    payload = store.get("fs")
    items = payload["data"]
    mnts = sorted(i["mnt_point"] for i in items)
    assert mnts == ["/", "/home"]


async def test_update_carries_size_used_free_percent(store, config):
    plugin = PluginModel(store, config)
    with _patch_psutil([_root(percent=30.0)]):
        await plugin.update()
    root = next(i for i in store.get("fs")["data"] if i["mnt_point"] == "/")
    assert root["percent"] == 30.0
    assert root["size"] == 500 * 1024**3
    assert root["used"] > 0
    assert root["free"] > 0
    assert root["device_name"] == "/dev/sda1"
    assert root["fs_type"] == "ext4"


async def test_allow_off_by_default_does_not_call_fetch_all(store, config):
    """`[fs] allow` absent — the built-in `disk_partitions(all=False)` list
    is used as-is, and the extra `all=True` call is never made (v4 parity,
    `fs/__init__.py:162-163`: "Avoid Psutil call unless mounts need to be
    allowed")."""
    plugin = PluginModel(store, config)
    root, root_usage = _root()

    def fake_disk_partitions(all=False):
        assert all is False, "disk_partitions(all=True) must not be called when [fs] allow is unset"
        return [root]

    with patch("glances.plugins.fs.model.psutil.disk_partitions", side_effect=fake_disk_partitions):
        with patch("glances.plugins.fs.model.psutil.disk_usage", return_value=root_usage):
            await plugin.update()

    mnts = [i["mnt_point"] for i in store.get("fs")["data"]]
    assert mnts == ["/"]


async def test_allow_adds_extra_fs_types_from_fetch_all(tmp_path, monkeypatch, store):
    """`[fs] allow=tmpfs` merges logical mounts of that type from
    `disk_partitions(all=True)` on top of the built-in list (issue #448)."""
    config = _config_with(tmp_path, monkeypatch, "[fs]\nallow=tmpfs\n")
    plugin = PluginModel(store, config)

    root, root_usage = _root()
    shm = Partition("shm", "/dev/shm", "tmpfs", "rw,nosuid")
    shm_usage = DiskUsage(1024**3, 0, 1024**3, 0.0)
    ext4_extra = Partition("/dev/sdb1", "/mnt/extra", "ext4", "rw")  # not tmpfs -> must NOT be added

    def fake_disk_partitions(all=False):
        return [root, shm, ext4_extra] if all else [root]

    usages = {"/": root_usage, "/dev/shm": shm_usage}

    with patch("glances.plugins.fs.model.psutil.disk_partitions", side_effect=fake_disk_partitions):
        with patch("glances.plugins.fs.model.psutil.disk_usage", side_effect=lambda mp: usages[mp]):
            await plugin.update()

    mnts = sorted(i["mnt_point"] for i in store.get("fs")["data"])
    assert mnts == ["/", "/dev/shm"]


async def test_allow_does_not_duplicate_already_tracked_mount(tmp_path, monkeypatch, store):
    """A mountpoint already returned by `disk_partitions(all=False)` is not
    added a second time even if it also matches `allow` (issue #2299)."""
    config = _config_with(tmp_path, monkeypatch, "[fs]\nallow=ext4\n")
    plugin = PluginModel(store, config)

    root, root_usage = _root()

    def fake_disk_partitions(all=False):
        return [root]  # same list either way -> root.fstype ('ext4') matches allow

    with patch("glances.plugins.fs.model.psutil.disk_partitions", side_effect=fake_disk_partitions):
        with patch("glances.plugins.fs.model.psutil.disk_usage", return_value=root_usage):
            await plugin.update()

    mnts = [i["mnt_point"] for i in store.get("fs")["data"]]
    assert mnts == ["/"]


async def test_update_skips_partition_when_disk_usage_raises(store, config):
    """A disk_usage() OSError on one partition (e.g. lazy-unmount) must
    not propagate — the partition is dropped from the payload."""
    plugin = PluginModel(store, config)

    parts = [_root()[0], _home()[0]]
    usages = {"/": _root()[1]}  # /home raises

    def fake_usage(mp):
        if mp == "/home":
            raise OSError("ejected")
        return usages[mp]

    with patch("glances.plugins.fs.model.psutil.disk_partitions", return_value=parts):
        with patch("glances.plugins.fs.model.psutil.disk_usage", side_effect=fake_usage):
            await plugin.update()

    mnts = [i["mnt_point"] for i in store.get("fs")["data"]]
    assert "/" in mnts
    assert "/home" not in mnts


async def test_a_mount_point_that_does_not_answer_is_skipped_until_it_does(store, config, monkeypatch):
    """`statvfs` on an unreachable NFS server never returns (#3290): the other
    mount points are published, and only one thread waits for the server."""
    monkeypatch.setattr("glances.plugins.fs.model._DISK_USAGE_TIMEOUT", 0.3, raising=False)
    plugin = PluginModel(store, config)
    parts = [_root()[0], Partition("nas:/export", "/mnt/nas", "nfs4", "rw"), _home()[0]]
    usages = {"/": _root()[1], "/mnt/nas": _home()[1], "/home": _home()[1]}
    server_is_back = threading.Event()
    nas_calls = []

    def fake_usage(mp):
        if mp == "/mnt/nas":
            nas_calls.append(threading.current_thread())
            server_is_back.wait(10)
        return usages[mp]

    def published():
        return [i["mnt_point"] for i in store.get("fs")["data"]]

    with patch("glances.plugins.fs.model.psutil.disk_partitions", return_value=parts):
        with patch("glances.plugins.fs.model.psutil.disk_usage", side_effect=fake_usage):
            try:
                for _ in range(3):
                    await asyncio.wait_for(plugin.update(), timeout=5)
                    assert published() == ["/", "/home"]
                assert len(nas_calls) == 1
                # Python waits for a non-daemon thread before it exits.
                assert nas_calls[0].daemon
            finally:
                server_is_back.set()
            nas_calls[0].join(5)

            await plugin.update()
            assert published() == ["/", "/mnt/nas", "/home"]


async def test_update_handles_permission_error_globally(store, config):
    """psutil.disk_partitions() can raise PermissionError on locked-down
    hosts — model returns an empty list, not a crash."""
    plugin = PluginModel(store, config)
    with patch("glances.plugins.fs.model.psutil.disk_partitions", side_effect=PermissionError("denied")):
        await plugin.update()
    payload = store.get("fs")
    assert payload["data"] == []


# ---------------------------------------------------------- _levels


async def test_levels_indexed_by_mnt_point(store, config):
    plugin = PluginModel(store, config)
    with _patch_psutil([_root(percent=85.0), _home(percent=30.0)]):
        await plugin.update()
    levels = store.get("fs")["_levels"]
    # New ladder is 70/80/90 → 85% sits in warning, 30% in ok.
    assert levels["/"]["percent"]["level"] == "warning"
    # prominent: False per schema — the cell is coloured, never reversed.
    assert levels["/"]["percent"]["prominent"] is False
    assert levels["/home"]["percent"]["level"] == "ok"


async def test_levels_skip_read_only_mounts(store, config):
    """v4 parity (`fs/__init__.py:270-271`, issue #3143): a mount whose
    options carry `ro` (squashfs snaps, ISO) is full by design -- no level,
    so no colour and no alert. `rw` mounts and an `ro`-prefixed option
    (`rootcontext=`) still get one."""
    total = 100 * 1024**2
    full = DiskUsage(total, total, 0, 100.0)
    plugin = PluginModel(store, config)
    with _patch_psutil(
        [
            (Partition("/dev/loop0", "/snap/core/1", "squashfs", "ro,nodev,relatime"), full),
            (Partition("/dev/sr0", "/media/iso", "iso9660", "nosuid,ro"), full),
            (Partition("/dev/sdb1", "/data", "ext4", "rw,rootcontext=x"), full),
        ]
    ):
        await plugin.update()
    levels = store.get("fs")["_levels"]
    assert "/snap/core/1" not in levels
    assert "/media/iso" not in levels
    assert levels["/data"]["percent"]["level"] == "critical"


# ---------------------------------------------------------- alias (design §5.5)


async def test_alias_published_for_matching_mountpoint(tmp_path, monkeypatch, store):
    config = _config_with(tmp_path, monkeypatch, "[fs]\nalias=/:Root\n")
    plugin = PluginModel(store, config)
    with _patch_psutil([_root(), _home()]):
        await plugin.update()
    data = {i["mnt_point"]: i for i in store.get("fs")["data"]}
    assert data["/"]["alias"] == "Root"
    assert "alias" not in data["/home"]
    assert data["/"]["mnt_point"] == "/"  # primary key untouched


async def test_alias_matches_mixed_case_mount_point(tmp_path, monkeypatch, store):
    config = _config_with(tmp_path, monkeypatch, "[fs]\nalias=/Volumes/SSD:SSD\n")
    plugin = PluginModel(store, config)
    ssd = Partition("/dev/disk2s1", "/Volumes/SSD", "apfs", "rw"), DiskUsage(100, 50, 50, 50.0)
    with _patch_psutil([ssd]):
        await plugin.update()
    item = store.get("fs")["data"][0]
    assert item["alias"] == "SSD"
    assert item["mnt_point"] == "/Volumes/SSD"


# ---------------------------------------------------------- free_space (design §5.4)


async def test_free_space_off_by_default(store, config):
    """`[fs] free_space` absent -> metadata flag stays False (v4 default,
    `main.py:643`)."""
    plugin = PluginModel(store, config)
    with _patch_psutil([_root()]):
        await plugin.update()
    assert store.get("fs")["free_space"] is False


async def test_free_space_reads_config_key(tmp_path, monkeypatch, store):
    """`[fs] free_space=True` (v4 `main.py:832`) publishes the flag in the
    payload — the renderer has no other way to reach the config."""
    config = _config_with(tmp_path, monkeypatch, "[fs]\nfree_space=True\n")
    plugin = PluginModel(store, config)
    with _patch_psutil([_root()]):
        await plugin.update()
    assert store.get("fs")["free_space"] is True


# ---------------------------------------------------------- export


async def test_get_export_strips_levels_but_keeps_metadata(store, config):
    """``get_export`` filters ``_*`` keys and ``exportable=False`` fields,
    not ``internal=True``. fs_type / options stay exportable — useful for
    InfluxDB / Prometheus / ... downstream consumers."""
    plugin = PluginModel(store, config)
    with _patch_psutil([_root()]):
        await plugin.update()
    exported = plugin.get_export()
    assert isinstance(exported, list)
    item = exported[0]
    assert "_levels" not in item
    assert "time_since_update" not in item
    # internal flag affects UI only — these fields ARE exported.
    assert item["fs_type"] == "ext4"
    assert "options" in item
    # user-facing fields present
    assert item["mnt_point"] == "/"
    assert item["percent"] == 25.0


# ---------------------------------------------------------- show / hide on the device name
# v4 `is_display_any(fs.mountpoint, fs.device)`; docs/aoa/fs.rst documents
# `show=/dev/sdb.*`. The generic collection filter only matched mnt_point.


async def test_show_matches_the_device_name(tmp_path, monkeypatch, store):
    config = _config_with(tmp_path, monkeypatch, "[fs]\nshow=/dev/sda1\n")
    plugin = PluginModel(store, config)
    with _patch_psutil([_root(), _home()]):
        await plugin.update()
    assert [item["mnt_point"] for item in store.get("fs")["data"]] == ["/"]


async def test_hide_matches_the_device_name(tmp_path, monkeypatch, store):
    config = _config_with(tmp_path, monkeypatch, "[fs]\nhide=/dev/sda2\n")
    plugin = PluginModel(store, config)
    with _patch_psutil([_root(), _home()]):
        await plugin.update()
    assert [item["mnt_point"] for item in store.get("fs")["data"]] == ["/"]


async def test_hide_still_matches_the_mount_point(tmp_path, monkeypatch, store):
    config = _config_with(tmp_path, monkeypatch, "[fs]\nhide=/home\n")
    plugin = PluginModel(store, config)
    with _patch_psutil([_root(), _home()]):
        await plugin.update()
    assert [item["mnt_point"] for item in store.get("fs")["data"]] == ["/"]


def test_zfs_stats_skips_blank_and_short_lines(tmp_path):
    from glances.plugins.fs.zfs import zfs_stats

    arcstats = tmp_path / "arcstats"
    arcstats.write_text("10 1 0x01 -1 0 1234 0\nname type data\nhits 4 100\n\nshort_line 4\nmisses 4 25\n")
    assert zfs_stats([str(arcstats)]) == {
        "arcstats.hits": 100,
        "arcstats.misses": 25,
    }
