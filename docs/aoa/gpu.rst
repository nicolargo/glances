.. _gpu:

GPU
===

For the moment, following GPU are supported:

- NVidia (thanks to the `nvidia-ml-py`_ library)
- NVidia Jetson / Tegra integrated GPU (NVML reports the device but not its
  telemetry, so usage and temperature are read from Tegra sysfs)
- AMD (only on Linux Operating system with kernel 5.14 or higher)
- Intel (only on Linux Operating system; drivers: i915, xe)
- ARM (only on Linux Operating system with kernel 6.0 or higher;
  drivers: msm/Adreno, Panfrost, Panthor, v3d, Lima, Etnaviv)

The GPU stats are shown as a percentage of value and for the configured
refresh time. It displays:

- GPU usage (NVidia, AMD, ARM and Intel) or frequency (Intel fallback on the
  first sample, or when ``/proc/*/fdinfo`` cannot be fully read, for example
  without permission to inspect other users' processes)
- memory consumption (NVidia, AMD, ARM and Intel when exposed by fdinfo)
- temperature (if available, and not already displayed by the sensors
  plugin)

.. note::
    For Intel, discrete GPUs are measured against the size of their
    prefetchable PCI memory aperture, which equals the video memory only when
    resizable BAR is enabled. Without it, the memory is not shown once the
    resident memory exceeds the aperture. Integrated GPUs are measured
    against the system memory. The ``xe`` driver is untested.

.. note::
    For ``panthor`` and ``panfrost``, per-engine sampling
    (``drm-engine-*`` and ``drm-cycles-*`` fdinfo counters) is disabled
    by default to save power. Enable it via sysfs:

    .. code-block:: bash

        echo 1 > /sys/bus/platform/drivers/panthor/*.gpu/profiling
        echo 1 > /sys/bus/platform/drivers/panfrost/*.gpu/profiling

.. image:: ../_static/gpu.png

If you have more than one GPU, the per-GPU view (one line per GPU) is
displayed by default. Click on the ``6`` short key to switch between the
per-GPU view and the mean view (above):

.. image:: ../_static/pergpu.png

.. note::
    You can also start Glances with the ``--meangpu`` option to display
    the mean view by default.

The temperature of AMD and Intel cards is read from hwmon, so the
:ref:`sensors <sensors>` plugin already displays it: the GPU plugin does not
repeat it. NVIDIA (NVML, Tegra) and ARM cards keep their temperature in the GPU
plugin. To hide it for every card:

.. code-block:: ini

    [gpu]
    hide_temperature=True

or to show it for every card, AMD and Intel included:

.. code-block:: ini

    [gpu]
    hide_temperature=False

The temperature stays available in the API and in the exports, and its
thresholds still apply.

The process list also shows what each process uses on the GPU, in the ``GPU%``
and ``GMEM%`` columns (GPU processor and GPU memory, as a percentage of the
card). It is available for NVIDIA (NVML), AMD and Intel cards. A process using
several GPUs reports the one it uses the most. AMD and Intel read the DRM
``fdinfo`` of each process, so a process of another user is only visible when
Glances runs as root; the percentage of a process needs two refreshes to show.
The columns are hidden when no GPU is detected. To stop collecting them (on AMD
and Intel this scans ``/proc/*/fdinfo``) and hide the columns:

.. code-block:: ini

    [gpu]
    disable_processes=True

You can change the threshold limits in the configuration file:

.. code-block:: ini

    [gpu]
    # Default processor values if not defined: 70/80/90
    proc_careful=50
    proc_warning=70
    proc_critical=90
    # Default memory values if not defined: 70/80/90
    mem_careful=50
    mem_warning=70
    mem_critical=90
    # Temperature (default values if not defined: 60/70/80)
    temperature_careful=60
    temperature_warning=70
    temperature_critical=80

Thresholds can also be defined for a specific GPU with the
``<gpu_id>_<stat>_<level>`` keys (example: ``nvidia0_temperature_critical=85``).

Legend (with the default configuration file):

============== ============
GPU (PROC/MEM) Status
============== ============
``<50%``       ``OK``
``>50%``       ``CAREFUL``
``>70%``       ``WARNING``
``>90%``       ``CRITICAL``
============== ============

.. _nvidia-ml-py: https://pypi.org/project/nvidia-ml-py/
