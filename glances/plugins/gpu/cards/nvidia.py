#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2024 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""NVidia Extension unit for Glances' GPU plugin."""

import os
import sys

from glances.globals import nativestr
from glances.logger import logger
from glances.plugins.gpu.cards import tegra

NVML_LIB = 'libnvidia-ml.so.1'

try:
    # Avoid importing pynvml if NVML_LIB is not installed
    from ctypes import CDLL

    if sys.platform[:3] == "win":
        try:
            CDLL(os.path.join(os.getenv("WINDIR", "C:/Windows"), "System32/nvml.dll"))
        except OSError:
            CDLL(os.path.join(os.getenv("ProgramFiles", "C:/Program Files"), "NVIDIA Corporation/NVSMI/nvml.dll"))
    else:
        CDLL(NVML_LIB)
    import pynvml
except OSError:
    nvidia_gpu_enable = False
    # NNVML_LIB lib not found (NVidia driver not installed)
    logger.debug(f"NVML Shared Library ({NVML_LIB}) not Found, Nvidia GPU plugin is disabled")
except Exception as e:
    nvidia_gpu_enable = False
    # Display warning message if import KeyError
    logger.debug(f"Missing Python Lib ({e}), Nvidia GPU plugin is disabled")
else:
    nvidia_gpu_enable = True


class NvidiaGPU:
    """GPU card class."""

    # True when the card temperature is also shown by the sensors plugin
    # (psutil.sensors_temperatures()). Source here: NVML / Tegra sysfs, not hwmon.
    TEMPERATURE_IN_SENSORS = False

    def __init__(self):
        """Init Nvidia GPU card class."""
        if not nvidia_gpu_enable:
            self.device_handles = []
        else:
            try:
                pynvml.nvmlInit()
                self.device_handles = get_device_list()
            except Exception:
                logger.debug("pynvml could not be initialized.")
                self.device_handles = []
        # Timestamp of the newest per-process utilisation sample seen, per device index.
        self._last_sample_ts = {}

    def exit(self):
        """Close NVidia GPU class."""
        if self.device_handles != []:
            try:
                pynvml.nvmlShutdown()
            except Exception as e:
                logger.debug(f"pynvml failed to shutdown correctly ({e})")

    def get_device_stats(self):
        """Get Nvidia GPU stats."""
        stats = []

        for index, device_handle in enumerate(self.device_handles):
            device_stats = {}
            # Dictionary key is the GPU_ID
            device_stats['key'] = 'gpu_id'
            # GPU id (for multiple GPU, start at 0)
            device_stats['gpu_id'] = f'nvidia{index}'
            # GPU name
            device_stats['name'] = get_device_name(device_handle)
            # Memory consumption in % (not available on all GPU)
            device_stats['mem'] = get_mem(device_handle)
            # Processor consumption in %
            device_stats['proc'] = get_proc(device_handle)
            # Processor temperature in °C
            device_stats['temperature'] = get_temperature(device_handle)
            # Fan speed in %
            device_stats['fan_speed'] = get_fan_speed(device_handle)
            # Tegra (Jetson) fallback: NVML enumerates the integrated GPU and
            # returns its name, but reports NVML_ERROR_NOT_SUPPORTED for the
            # telemetry queries above. Fill the gaps from Tegra sysfs nodes.
            if tegra.is_tegra(device_stats['name']):
                if device_stats['proc'] is None:
                    device_stats['proc'] = tegra.get_proc()
                if device_stats['temperature'] is None:
                    device_stats['temperature'] = tegra.get_temperature()
            stats.append(device_stats)

        return stats

    def get_process_stats(self):
        """Get the per-process Nvidia GPU usage as a list of {pid, gpu_id, proc, mem}."""
        stats = []

        for index, device_handle in enumerate(self.device_handles):
            gpu_id = f'nvidia{index}'
            try:
                total = pynvml.nvmlDeviceGetMemoryInfo(device_handle).total
            except pynvml.NVMLError:
                total = None
            used = get_process_mem_bytes(device_handle)
            # SM utilisation is sampled since the last call; the first call reports a short window.
            proc = {}
            try:
                samples = pynvml.nvmlDeviceGetProcessUtilization(device_handle, self._last_sample_ts.get(index, 0))
            except pynvml.NVMLError:
                # NOT_FOUND when no process ran since the last call, NOT_SUPPORTED on some boards.
                samples = []
            for sample in samples:
                proc[sample.pid] = float(sample.smUtil)
                self._last_sample_ts[index] = max(self._last_sample_ts.get(index, 0), sample.timeStamp)
            for pid in used.keys() | proc.keys():
                mem = used.get(pid)
                stats.append(
                    {
                        'pid': pid,
                        'gpu_id': gpu_id,
                        'proc': proc.get(pid),
                        'mem': mem * 100.0 / total if mem is not None and total else None,
                    }
                )

        return stats


def get_device_list():
    """Get a list of NVML device handles, one per device.

    Can throw NVMLError.
    """
    return [pynvml.nvmlDeviceGetHandleByIndex(i) for i in range(pynvml.nvmlDeviceGetCount())]


def get_device_name(device_handle):
    """Get GPU device name."""
    try:
        return nativestr(pynvml.nvmlDeviceGetName(device_handle))
    except pynvml.NVMLError:
        return "NVIDIA"


def get_mem(device_handle):
    """Get GPU device memory consumption in percent."""
    try:
        memory_info = pynvml.nvmlDeviceGetMemoryInfo(device_handle)
        return memory_info.used * 100.0 / memory_info.total
    except pynvml.NVMLError:
        return None


def get_proc(device_handle):
    """Get GPU device CPU consumption in percent."""
    try:
        return pynvml.nvmlDeviceGetUtilizationRates(device_handle).gpu
    except pynvml.NVMLError:
        return None


def get_temperature(device_handle):
    """Get GPU device CPU temperature in Celsius."""
    try:
        return pynvml.nvmlDeviceGetTemperature(device_handle, pynvml.NVML_TEMPERATURE_GPU)
    except pynvml.NVMLError:
        return None


def get_fan_speed(device_handle):
    """Get GPU device fan speed in percent."""
    try:
        return pynvml.nvmlDeviceGetFanSpeed(device_handle)
    except pynvml.NVMLError:
        return None


def get_process_mem_bytes(device_handle):
    """Get the memory used by each process on a GPU, as {pid: bytes or None}."""
    used = {}
    for getter in (pynvml.nvmlDeviceGetComputeRunningProcesses, pynvml.nvmlDeviceGetGraphicsRunningProcesses):
        try:
            for process in getter(device_handle):
                # usedGpuMemory is None when the driver does not report it (e.g. inside a container).
                used[process.pid] = process.usedGpuMemory
        except pynvml.NVMLError:
            continue
    return used
