.. _api:

Python API documentation
========================

This page describes the Glances v5 Python API. Every example below is a real
read, taken when the page was generated.

.. note::

    During the Glances 5 alphas the module is ``glances.api``. It becomes
    ``glances.api`` with Glances 5.0.0, replacing the Glances 4 API.

TL;DR
-----

.. code-block:: python

    >>> from glances import api
    >>> gl = api.GlancesAPI()
    >>> gl.cpu
    {'cpucore': 16,
     'ctx_switches': 0.0,
     'guest': 0.0,
     'idle': 86.3,
     'interrupts': 0.0,
     'iowait': 0.0,
     'irq': 0.0,
     'nice': 0.0,
     'soft_interrupts': 0.0,
     'steal': 0.0,
     'syscalls': 0.0,
     'system': 2.9,
     'time_since_update': 0.4371658079980989,
     'total': 13.7,
     'user': 10.8}
    >>> gl.cpu["total"]
    13.7
    >>> gl.mem["used"]
    8816857088
    >>> gl.auto_unit(gl.mem["used"])
    '8.21G'
    >>> gl.network.keys()
    ['wlp0s20f3', 'tailscale0']
    >>> gl.network["wlp0s20f3"]
    {'bytes_recv': 454.6156976096096,
     'bytes_recv_cumul': 4183973550,
     'bytes_sent': 553.4451970899595,
     'bytes_sent_cumul': 127230354,
     'bytes_speed_rate_per_sec': 0.0,
     'dropped_in': 0.0,
     'dropped_out': 0.0,
     'errors_in': 0.0,
     'errors_out': 0.0,
     'hidden': False,
     'interface_name': 'wlp0s20f3',
     'is_up': True}

On demand, or in the background
-------------------------------

By default the API collects **on demand**: reading ``gl.<plugin>`` updates
that plugin when its last update is older than ``[global] refresh`` (2 seconds
by default), and nothing runs between two reads. That suits a script.

With ``background=True`` the Glances scheduler runs in a thread: the stats stay
fresh, and the history and the alerts fill up between reads. That suits a
notebook or a long-running tool.

.. code-block:: python

    >>> with api.GlancesAPI(background=True) as gl:
    ...     time.sleep(60)
    ...     gl.cpu.history(nb=30)
    ...     gl.alerts()

In both modes the API reads ``glances.conf`` as Glances does (``config_path``
adds a file on top), never the command line of the script that uses it.
``refresh=1`` overrides ``[global] refresh``, as ``-t`` does on the command
line: the cache duration on demand, the collection cadence in the background.
``plugins=["cpu", "mem"]`` builds only those plugins, plus what they depend
on. Alerts are recorded, but the actions ``glances.conf`` configures for them
never run, and no exporter is started.

Close the API when done, or use it as a context manager: some plugins hold
background resources until then.

Plugin views
------------

``gl.<plugin>`` returns a read-only snapshot of the plugin, taken when it was
read. It is a mapping: ``[]``, ``get``, ``keys``, ``items``, ``len``, ``in``.
A collection plugin (network interfaces, file systems, processes...) is keyed
by its primary key; a scalar plugin by its field names.

* ``raw``: the payload, as ``/api/5/<plugin>`` serves it
* ``fields``: each field's description and unit
* ``limits``: the thresholds in effect
* ``levels``: the alert level of each watched field
* ``history()``: the recorded history, as ``/api/5/<plugin>/history`` serves it

Changing a view changes nothing Glances, or a later read, sees. Read
``gl.<plugin>`` again for fresh values.

Plugins list
------------

.. code-block:: python

    >>> gl.plugins()
    ['amps', 'containers', 'core', 'cpu', 'diskio', 'folders', 'fs', 'gpu', 'ip',
     'load', 'mem', 'memswap', 'network', 'now', 'percpu', 'ports', 'processcount',
     'processlist', 'programlist', 'psutilversion', 'quicklook', 'sensors',
     'system', 'uptime', 'version', 'wifi']

Glances amps
------------

.. code-block:: python

    >>> gl.amps.keys()
    ['Dropbox', 'Python', 'Conntrack', 'Nginx', 'Systemd', 'SystemV']
    >>> gl.amps['Dropbox']
    {'count': 0,
     'countmax': None,
     'countmin': 1.0,
     'name': 'Dropbox',
     'refresh': 3.0,
     'regex': True,
     'result': None,
     'result_float': None,
     'timer': 0.48745274543762207}

Amps fields:

* ``name``: AMP name. (unit is *string*)
* ``result``: AMP result (a string, possibly multi-line). (unit is *string*)
* ``result_float``: Numeric value of \`result\` when it parses as a number, else None. (unit is *number*)
* ``refresh``: AMP refresh interval. (unit is *second*)
* ``timer``: Time until next refresh. (unit is *second*)
* ``count``: Number of matching processes. (unit is *number*)
* ``countmin``: Minimum number of matching processes. (unit is *number*)
* ``countmax``: Maximum number of matching processes. (unit is *number*)
* ``regex``: True when a regex is configured for this AMP. (unit is *bool*)

Glances containers
------------------

.. code-block:: python

    >>> gl.containers.keys()
    []

Containers fields:

* ``name``: Container name. (unit is *string*)
* ``id``: Container ID. (unit is *string*)
* ``image``: Container image. (unit is *string*)
* ``status``: Container status. (unit is *string*)
* ``created``: Container creation date. (unit is *string*)
* ``command``: Container command. (unit is *string*)
* ``cpu_percent``: Container CPU consumption. (unit is *percent*)
* ``cpu_limit``: Container CPU limit. (unit is *number*)
* ``memory_usage``: Container memory usage (v4 export value: usage − cache when present). Feeds export/REST. (unit is *byte*)
* ``memory_usage_no_cache``: Container memory usage minus inactive\_file. TUI display value. (unit is *byte*)
* ``memory_inactive_file``: Container memory inactive file. (unit is *byte*)
* ``memory_limit``: Container memory limit. (unit is *byte*)
* ``memory_percent``: Container memory usage as a percentage of its limit. (unit is *percent*)
* ``io_rx``: Container IO bytes read rate. (unit is *bytepersecond*)
* ``io_wx``: Container IO bytes write rate. (unit is *bytepersecond*)
* ``network_rx``: Container network RX bitrate. (unit is *bitpersecond*)
* ``network_tx``: Container network TX bitrate. (unit is *bitpersecond*)
* ``ports``: Container ports. (unit is *string*)
* ``started_at``: Container start time (Unix timestamp, seconds). None when the container is not active. (unit is *number*)
* ``engine``: Container engine (Docker, Podman, LXD). (unit is *string*)
* ``engine_url``: Container engine base URL / endpoint (creds are hidden). (unit is *string*)
* ``pod_name``: Pod name (Podman only). (unit is *string*)
* ``pod_id``: Pod ID (Podman only). (unit is *string*)

Glances core
------------

.. code-block:: python

    >>> gl.core
    {'log': 16, 'phys': 10, 'time_since_update': 0.4415473690023646}

Core fields:

* ``phys``: Number of physical cores (hyper-thread CPUs excluded). (unit is *number*)
* ``log``: Number of logical CPU cores (physical cores × threads per core). (unit is *number*)

Glances cpu
-----------

.. code-block:: python

    >>> gl.cpu
    {'cpucore': 16,
     'ctx_switches': 0.0,
     'guest': 0.0,
     'idle': 86.3,
     'interrupts': 0.0,
     'iowait': 0.0,
     'irq': 0.0,
     'nice': 0.0,
     'soft_interrupts': 0.0,
     'steal': 0.0,
     'syscalls': 0.0,
     'system': 2.9,
     'time_since_update': 0.4371658079980989,
     'total': 13.7,
     'user': 10.8}

Cpu fields:

* ``total``: Sum of all CPU percentages (except idle and iowait). (unit is *percent*)
* ``system``: Percent time spent in kernel space. System CPU time is the time spent running code in the operating system kernel. (unit is *percent*)
* ``user``: Percent time spent in user space. User CPU time is the time spent on the processor running the program's code (or code in libraries). (unit is *percent*)
* ``iowait``: (Linux) Percent time spent by the CPU waiting for I/O operations to complete. (unit is *percent*)
* ``dpc``: (Windows) Percent time spent servicing deferred procedure calls (DPCs). (unit is *percent*)
* ``idle``: Percent of CPU not used by any program. Every program or task that runs occupies a certain amount of processing time on the CPU; when the CPU has completed all tasks it is idle. (unit is *percent*)
* ``irq``: (Linux and BSD) Percent time spent servicing hardware and software interrupts. (unit is *percent*)
* ``nice``: (UNIX) Percent time occupied by user-level processes with a positive nice value (processes that have been niced down). (unit is *percent*)
* ``steal``: (Linux) Percentage of time a virtual CPU waits for a real CPU while the hypervisor is servicing another virtual processor. (unit is *percent*)
* ``guest``: (Linux) Time spent running a virtual CPU for guest operating systems under the control of the Linux kernel. (unit is *percent*)
* ``ctx_switches``: Number of context switches (voluntary + involuntary) per second. A context switch is the procedure a CPU follows to change from one task to another while ensuring the tasks do not conflict. (unit is *number*)
* ``interrupts``: Number of interrupts per second. (unit is *number*)
* ``soft_interrupts``: Number of software interrupts per second. Always 0 on Windows and SunOS. (unit is *number*)
* ``syscalls``: Number of system calls per second. Always 0 on Linux. (unit is *number*)
* ``cpucore``: Total number of logical CPU cores. (unit is *number*)

Cpu limits:

.. code-block:: python

    >>> gl.cpu.limits
    {'ctx_switches': {'careful': 25000.0, 'critical': 50000.0, 'warning': 37500.0},
     'dpc': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'iowait': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'steal': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'system': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'total': {'careful': 65.0, 'critical': 85.0, 'warning': 75.0},
     'user': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0}}

Glances diskio
--------------

.. code-block:: python

    >>> gl.diskio.keys()
    ['nvme0n1', 'nvme0n1p1', 'nvme0n1p2', 'nvme0n1p3', 'dm-0', 'dm-1']
    >>> gl.diskio['nvme0n1']
    {'disk_name': 'nvme0n1',
     'hidden': False,
     'read_bytes': 445066.35799167765,
     'read_bytes_cumul': 33496173568,
     'read_count': 63.38428763716112,
     'read_count_cumul': 2116890,
     'read_latency': 0,
     'read_time': 4.52744911694008,
     'write_bytes': 18099365.22499489,
     'write_bytes_cumul': 36779533312,
     'write_count': 541.0301694743396,
     'write_count_cumul': 3040591,
     'write_latency': 0,
     'write_time': 192.4165874699534}

Diskio fields:

* ``disk_name``: Disk name (e.g. sda, nvme0n1). (unit is *string*)
* ``read_count``: Read operations per second (rate of psutil read\_count counter). (unit is *number*)
* ``write_count``: Write operations per second (rate of psutil write\_count counter). (unit is *number*)
* ``read_time``: Time spent reading, in milliseconds per second (rate of psutil read\_time counter). (unit is *number*)
* ``write_time``: Time spent writing, in milliseconds per second (rate of psutil write\_time counter). (unit is *number*)
* ``read_latency``: Mean time spent reading per operation, in milliseconds. (unit is *number*)
* ``write_latency``: Mean time spent writing per operation, in milliseconds. (unit is *number*)
* ``read_bytes_cumul``: Bytes read since boot (cumulative counter). (unit is *bytes*)
* ``write_bytes_cumul``: Bytes written since boot (cumulative counter). (unit is *bytes*)
* ``read_count_cumul``: Read operations since boot (cumulative counter). (unit is *number*)
* ``write_count_cumul``: Write operations since boot (cumulative counter). (unit is *number*)
* ``read_bytes``: Bytes read per second (rate of psutil read\_bytes counter). (unit is *bytespers*)
* ``write_bytes``: Bytes written per second (rate of psutil write\_bytes counter). (unit is *bytespers*)

Glances folders
---------------

.. code-block:: python

    >>> gl.folders.keys()
    []

Folders fields:

* ``path``: Absolute path. (unit is *string*)
* ``size``: Folder size in bytes. (unit is *bytes*)
* ``refresh``: Refresh interval in seconds. (unit is *seconds*)
* ``errno``: Return code when retrieving folder size (0 is no error). (unit is *number*)
* ``careful``: Careful threshold in MB. (unit is *megabyte*)
* ``warning``: Warning threshold in MB. (unit is *megabyte*)
* ``critical``: Critical threshold in MB. (unit is *megabyte*)

Glances fs
----------

.. code-block:: python

    >>> gl.fs.keys()
    ['/']
    >>> gl.fs['/']
    {'device_name': '/dev/mapper/ubuntu--vg-ubuntu--lv',
     'free': 420014768128,
     'fs_type': 'ext4',
     'mnt_point': '/',
     'options': 'rw,relatime',
     'percent': 55.9,
     'size': 1003736440832,
     'used': 532659167232}

Fs fields:

* ``mnt_point``: Mount point. (unit is *string*)
* ``device_name``: Device name backing the filesystem (e.g. /dev/sda1). (unit is *string*)
* ``fs_type``: File system type (e.g. ext4, xfs, btrfs). (unit is *string*)
* ``options``: Mount options string (comma-separated). (unit is *string*)
* ``size``: Total size of the filesystem in bytes. (unit is *bytes*)
* ``used``: Used size in bytes. (unit is *bytes*)
* ``free``: Free size in bytes. (unit is *bytes*)
* ``percent``: Filesystem usage as a percentage of total size. (unit is *percent*)

Fs limits:

.. code-block:: python

    >>> gl.fs.limits
    {'percent': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0}}

Glances gpu
-----------

.. code-block:: python

    >>> gl.gpu.keys()
    ['intel0', 'intel1']
    >>> gl.gpu['intel0']
    {'fan_speed': None,
     'gpu_id': 'intel0',
     'hide_temperature': True,
     'mem': 5,
     'name': 'UHD Graphics',
     'proc': 0,
     'temperature': None}

Gpu fields:

* ``gpu_id``: GPU identifier (e.g. nvidia0). (unit is *string*)
* ``name``: GPU product name. (unit is *string*)
* ``proc``: GPU processor consumption. (unit is *percent*)
* ``mem``: GPU memory consumption. (unit is *percent*)
* ``temperature``: GPU temperature. (unit is *celsius*)
* ``hide_temperature``: Display hint: the temperature is not shown for this card (already in sensors, or [gpu] hide\_temperature). (unit is *bool*)
* ``fan_speed``: GPU fan speed. (unit is *percent*)

Gpu limits:

.. code-block:: python

    >>> gl.gpu.limits
    {'mem': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'proc': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'temperature': {'careful': 60.0, 'critical': 80.0, 'warning': 70.0}}

Glances ip
----------

.. code-block:: python

    >>> gl.ip
    {'address': '192.168.1.44',
     'mask': '255.255.255.0',
     'mask_cidr': 24,
     'time_since_update': 0.4252620829938678}

Ip fields:

* ``address``: Private IP address. (unit is *string*)
* ``mask``: Private IP mask. (unit is *string*)
* ``mask_cidr``: Private IP mask in CIDR format. (unit is *number*)
* ``gateway``: Private IP gateway. (unit is *string*)
* ``public_address``: Public IP address. (unit is *string*)
* ``public_info_human``: Public IP information (human readable). (unit is *string*)

Glances load
------------

.. code-block:: python

    >>> gl.load
    {'cpucore': 16,
     'min1': 0.74072265625,
     'min15': 0.8046875,
     'min5': 0.78466796875,
     'time_since_update': 0.4254840669964324}

Load fields:

* ``min1``: Average number of processes waiting in the run-queue plus those currently executing, over 1 minute. (unit is *float*)
* ``min5``: Average number of processes waiting in the run-queue plus those currently executing, over 5 minutes. (unit is *float*)
* ``min15``: Average number of processes waiting in the run-queue plus those currently executing, over 15 minutes. (unit is *float*)
* ``cpucore``: Total number of logical CPU cores. (unit is *number*)

Load limits:

.. code-block:: python

    >>> gl.load.limits
    {'min15': {'careful': 0.7, 'critical': 5.0, 'warning': 1.0},
     'min5': {'careful': 0.7, 'critical': 5.0, 'warning': 1.0}}

Glances mem
-----------

.. code-block:: python

    >>> gl.mem
    {'active': 7627272192,
     'available': 7063195648,
     'buffers': 241098752,
     'cached': 5897338624,
     'free': 891711488,
     'inactive': 4409290752,
     'percent': 55.5,
     'shared': 855396352,
     'slab': 2024898560,
     'time_since_update': 0.4071372589969542,
     'total': 15880052736,
     'used': 8816857088}

Mem fields:

* ``total``: Total physical memory available. (unit is *bytes*)
* ``available``: Actual amount of available memory that can be given instantly to processes that request more memory; calculated by summing different memory values depending on the platform (e.g. free + buffers + cached on Linux). Suitable for monitoring actual memory usage in a cross-platform fashion. (unit is *bytes*)
* ``percent``: Percentage usage calculated as (total - available) / total \* 100. (unit is *percent*)
* ``used``: Memory used, calculated differently depending on the platform and designed for informational purposes only. (unit is *bytes*)
* ``free``: Memory not being used at all (zeroed) that is readily available; note that this does not reflect the actual memory available — use \`available\` instead. (unit is *bytes*)
* ``active``: (UNIX) Memory currently in use or very recently used, resident in RAM. (unit is *bytes*)
* ``inactive``: (UNIX) Memory that is marked as not used. (unit is *bytes*)
* ``buffers``: (Linux, BSD) Cache for items like filesystem metadata. (unit is *bytes*)
* ``cached``: (Linux, BSD) Cache for various things (including ZFS cache). (unit is *bytes*)
* ``shared``: (BSD) Memory that may be simultaneously accessed by multiple processes. (unit is *bytes*)
* ``wired``: (BSD, macOS) Memory marked to always stay in RAM — never paged to disk. (unit is *bytes*)
* ``slab``: (Linux) In-kernel data structures cache. (unit is *bytes*)

Mem limits:

.. code-block:: python

    >>> gl.mem.limits
    {'percent': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0}}

Glances memswap
---------------

.. code-block:: python

    >>> gl.memswap
    {'free': 2409205760,
     'percent': 43.9,
     'sin': 0.0,
     'sout': 0.0,
     'time_since_update': 0.42537473399715964,
     'total': 4294963200,
     'used': 1885757440}

Memswap fields:

* ``total``: Total swap memory. (unit is *bytes*)
* ``used``: Used swap memory. (unit is *bytes*)
* ``free``: Free swap memory. (unit is *bytes*)
* ``percent``: Used swap memory as a percentage of total. (unit is *percent*)
* ``sin``: Bytes the system has swapped in from disk (per second — v4 reports the cumulative counter; v5 converts it to a rate). (unit is *bytespers*)
* ``sout``: Bytes the system has swapped out to disk (per second — v4 reports the cumulative counter; v5 converts it to a rate). (unit is *bytespers*)

Memswap limits:

.. code-block:: python

    >>> gl.memswap.limits
    {'percent': {'careful': 60.0, 'critical': 95.0, 'warning': 80.0}}

Glances network
---------------

.. code-block:: python

    >>> gl.network.keys()
    ['wlp0s20f3', 'tailscale0']
    >>> gl.network['wlp0s20f3']
    {'bytes_recv': 454.6156976096096,
     'bytes_recv_cumul': 4183973550,
     'bytes_sent': 553.4451970899595,
     'bytes_sent_cumul': 127230354,
     'bytes_speed_rate_per_sec': 0.0,
     'dropped_in': 0.0,
     'dropped_out': 0.0,
     'errors_in': 0.0,
     'errors_out': 0.0,
     'hidden': False,
     'interface_name': 'wlp0s20f3',
     'is_up': True}

Network fields:

* ``interface_name``: Network interface name. (unit is *string*)
* ``bytes_recv``: Bytes received per second. (unit is *bytespers*)
* ``bytes_sent``: Bytes sent per second. (unit is *bytespers*)
* ``bytes_recv_cumul``: Bytes received since the interface came up (cumulative counter). (unit is *bytes*)
* ``bytes_sent_cumul``: Bytes sent since the interface came up (cumulative counter). (unit is *bytes*)
* ``errors_in``: Receive errors per second. (unit is *number*)
* ``errors_out``: Send errors per second. (unit is *number*)
* ``dropped_in``: Receive packets dropped per second. (unit is *number*)
* ``dropped_out``: Send packets dropped per second. (unit is *number*)
* ``bytes_speed_rate_per_sec``: Per-direction bandwidth capacity in bytes/s. Computed from net\_if\_stats().speed (Mbit/s), each direction getting the full link speed: speed\_mbits \* 1e6 / 8. Returns 0 when the OS does not report a link speed (loopback, virtual interfaces) — in which case threshold normalisation is skipped for bytes\_recv / bytes\_sent. (unit is *bytespers*)
* ``is_up``: Whether the interface is up. (unit is *bool*)

Network limits:

.. code-block:: python

    >>> gl.network.limits
    {'bytes_recv': {'careful': 0.7, 'critical': 0.9, 'warning': 0.8},
     'bytes_sent': {'careful': 0.7, 'critical': 0.9, 'warning': 0.8},
     'errors_in': {'careful': 1.0, 'critical': 20.0, 'warning': 5.0},
     'errors_out': {'careful': 1.0, 'critical': 20.0, 'warning': 5.0}}

Glances now
-----------

.. code-block:: python

    >>> gl.now
    {'custom': '2026-12-24 18:13:07 CET',
     'iso': '2026-12-24T18:13:07+01:00',
     'time_since_update': 0.42455504900135566}

Now fields:

* ``custom``: Current date in custom format. (unit is *string*)
* ``iso``: Current date in ISO 8601 format. (unit is *string*)

Glances percpu
--------------

.. code-block:: python

    >>> gl.percpu.keys()
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
    >>> gl.percpu[0]
    {'cpu_number': 0,
     'guest': 0.0,
     'guest_nice': 0.0,
     'idle': 81.8,
     'iowait': 0.0,
     'irq': 0.0,
     'nice': 0.0,
     'softirq': 0.0,
     'steal': 0.0,
     'system': 9.1,
     'total': 18.2,
     'user': 9.1}

Percpu fields:

* ``cpu_number``: CPU core number (zero-based logical core index). (unit is *number*)
* ``total``: Sum of CPU percentages (except idle and iowait) for this core. (unit is *percent*)
* ``system``: Percent time spent in kernel space on this core. System CPU time is the time spent running code in the operating system kernel. (unit is *percent*)
* ``user``: Percent time spent in user space on this core. User CPU time is the time spent on the processor running the program's code. (unit is *percent*)
* ``idle``: Percent time this core was idle. (unit is *percent*)
* ``iowait``: (Linux) Percent time this core spent waiting for I/O operations to complete. (unit is *percent*)
* ``irq``: (Linux and BSD) Percent time this core spent servicing hardware/software interrupts. (unit is *percent*)
* ``softirq``: (Linux) Percent time this core spent handling software interrupts. (unit is *percent*)
* ``nice``: (UNIX) Percent time this core spent on niced user-level processes. (unit is *percent*)
* ``steal``: (Linux) Percentage of time this virtual CPU waited for a real CPU while the hypervisor was servicing another virtual processor. (unit is *percent*)
* ``guest``: (Linux) Percent of time this core spent running a virtual CPU for guest OSes. (unit is *percent*)
* ``guest_nice``: (Linux) Percent of time this core spent running a niced guest virtual CPU. (unit is *percent*)
* ``dpc``: (Windows) Percent of time this core spent handling deferred procedure calls. (unit is *percent*)
* ``interrupt``: (Windows) Percent of time this core spent handling software interrupts. (unit is *percent*)
* ``max_cpu_display``: Maximum number of CPU cores displayed before the mean row ([percpu] max\_cpu\_display). (unit is *number*)
* ``thresholds``: Effective [percpu] thresholds per column, used to colour the CPU\* mean row. (unit is *string*)
* ``stat_fields``: OS-specific stat columns, in the order the TUI renders them (define\_headers\_from\_os). (unit is *string*)

Percpu limits:

.. code-block:: python

    >>> gl.percpu.limits
    {'system': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'user': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0}}

Glances ports
-------------

.. code-block:: python

    >>> gl.ports.keys()
    ['port_0']
    >>> gl.ports['port_0']
    {'description': 'DefaultGateway',
     'host': '192.168.1.254',
     'indice': 'port_0',
     'port': 0,
     'refresh': 30,
     'rtt_warning': None,
     'status': 0.004057,
     'timeout': 3}

Ports fields:

* ``indice``: Unique indice for the host/port. (unit is *string*)
* ``description``: Human readable description for the host/port/URL. (unit is *string*)
* ``host``: Measurement is done on this host (or IP address). (unit is *string*)
* ``port``: Measurement is done on this port (0 for ICMP). (unit is *number*)
* ``url``: Measurement is done on this URL (HEAD request). (unit is *string*)
* ``status``: Measurement result: None while scanning, 0/False on timeout, the RTT in seconds for a port, or the HTTP status code for a URL. (unit is *second*)
* ``elapsed``: HTTP response time (URL items only). (unit is *second*)
* ``rtt_warning``: Warning threshold (in seconds) for the measurement. (unit is *second*)
* ``timeout``: Timeout (in seconds) for the measurement. (unit is *second*)
* ``refresh``: Refresh time (in seconds) for this host/port. (unit is *second*)

Glances processcount
--------------------

.. code-block:: python

    >>> gl.processcount
    {'auto_sort': True,
     'pid_max': 4194304,
     'running': 0,
     'sleeping': 328,
     'sort_key': 'cpu_percent',
     'thread': 1904,
     'time_since_update': 0.4017245169961825,
     'total': 489}

Processcount fields:

* ``total``: Total number of processes. (unit is *number*)
* ``running``: Number of running processes. (unit is *number*)
* ``sleeping``: Number of sleeping processes. (unit is *number*)
* ``thread``: Total number of threads across all processes. (unit is *number*)
* ``pid_max``: Maximum PID value supported by the kernel (Linux) or None. (unit is *number*)
* ``sort_key``: Key the processes, containers and VMs are sorted by. (unit is *string*)
* ``auto_sort``: True when the sort key is chosen automatically (from the alerts). (unit is *bool*)

Glances processlist
-------------------

.. code-block:: python

    >>> gl.processlist.keys()
    [10180, 542822, 11426, 128, 415833, 523554, 178672, 12451, 12040, 12032, 441145,
     518297, 3614, 8280, 10621, 416453, 12053, 13560, 416948, 10618, 538249, 416203,
     538809, 542689, 541710, 478231, 10630, 542788, 501702, 4241, 534581, 534678,
     535719, 3615, 10104, 3297, 8703, 8679, 12022, 416656, 635, 10582, 416549, 8449,
     8360, 8537, 368432, 9705, 8462, 3627, 8613, 7702, 9680, 3426, 3600, 1, 7696,
     8373, 4273, 4262, 7709, 9952, 8406, 3326, 9676, 3280, 10703, 10566, 8744, 8636,
     8594, 8352, 368352, 416631, 9730, 8405, 7646, 3649, 478362, 8780, 3616, 3549,
     8420, 3430, 415869, 416645, 416632, 7700, 9668, 706, 8263, 8408, 7371, 4403,
     3256, 533616, 9504, 540685, 8398, 8396, 68192, 8476, 3547, 8564, 682, 8695,
     3334, 3329, 8394, 8443, 8395, 3267, 8453, 416263, 534839, 8633, 8393, 3301,
     8460, 7896, 4278, 473607, 8765, 3548, 8320, 8254, 8632, 8602, 8435, 3303, 7818,
     8411, 3319, 8851, 8329, 8403, 8260, 368423, 8592, 8828, 7695, 4209, 8840,
     10287, 8237, 8413, 8361, 7822, 8835, 3255, 7869, 10960, 13038, 3321, 676, 8238,
     8239, 679, 8327, 68834, 24340, 68741, 416663, 7701, 68839, 68495, 56817, 3261,
     542784, 417625, 7705, 4866, 3294, 3063, 3073, 4269, 7674, 542787, 4267, 7829,
     4514, 4282, 10194, 4136, 4271, 24341, 10402, 316573, 316824, 4515, 316574,
     316403, 316401, 2, 3, 4, 5, 6, 7, 8, 10, 13, 14, 15, 16, 17, 18, 19, 20, 21,
     22, 23, 24, 25, 27, 28, 29, 30, 31, 33, 34, 35, 36, 37, 39, 40, 41, 42, 43, 45,
     46, 47, 48, 49, 51, 52, 53, 54, 55, 57, 58, 59, 60, 61, 63, 64, 65, 66, 67, 69,
     70, 71, 72, 73, 75, 76, 77, 78, 79, 81, 82, 83, 84, 85, 87, 88, 89, 90, 91, 93,
     94, 95, 96, 97, 99, 100, 101, 102, 103, 105, 106, 107, 108, 109, 111, 112, 113,
     114, 115, 116, 117, 118, 121, 122, 123, 124, 125, 126, 127, 133, 134, 135, 136,
     137, 138, 139, 140, 141, 143, 144, 145, 146, 147, 148, 152, 155, 156, 157, 158,
     175, 260, 263, 266, 267, 268, 269, 275, 319, 320, 324, 485, 486, 487, 488, 497,
     524, 525, 527, 528, 535, 537, 555, 558, 559, 665, 666, 667, 678, 710, 711, 712,
     713, 842, 947, 948, 1115, 1128, 1159, 1160, 1161, 1163, 1170, 1171, 1268, 1338,
     1339, 1340, 1341, 1342, 1343, 1344, 1345, 1346, 1347, 1348, 1349, 1350, 1351,
     1352, 1353, 1686, 1708, 1737, 1845, 2127, 2319, 2320, 2321, 2322, 2323, 2324,
     2325, 2326, 2327, 2328, 2329, 2330, 2331, 2332, 2333, 2334, 2335, 2336, 2337,
     2426, 4358, 4492, 4493, 4494, 4495, 4496, 4497, 4498, 4500, 4501, 4502, 4503,
     4504, 4505, 4506, 4507, 4508, 5368, 68515, 317209, 408245, 446368, 465880,
     466535, 467659, 468319, 468482, 473317, 484000, 484150, 484898, 485246, 485282,
     489568, 490166, 490608, 491080, 495460, 495809, 496613, 496751, 500850, 501188,
     502021, 502104, 502106, 502209, 502456, 504281, 504484, 508760, 508779, 508781,
     508782, 508783, 508798, 509139, 509514, 511922, 517830, 517918, 518425, 518431,
     518885, 523514, 523517, 523542, 523545, 523551, 523556, 523557, 529605, 530576,
     534079, 535233, 535260, 535366, 535698, 537244, 538471, 541663, 541709, 541819,
     542765]
    >>> gl.processlist[10180]
    {'cmdline': ['/snap/firefox/8995/usr/lib/firefox/firefox'],
     'cpu_num': 12,
     'cpu_percent': 73.8,
     'cpu_times': {'children_system': 1.34,
                   'children_user': 0.32,
                   'iowait': 0.0,
                   'system': 893.89,
                   'user': 3365.42},
     'gids': {'effective': 1000, 'real': 1000, 'saved': 1000},
     'io_counters': [3007960064, 5343981568, 3007841280, 5330206720, 1],
     'key': 'pid',
     'memory_info': {'data': 1210478592,
                     'dirty': 0,
                     'lib': 0,
                     'rss': 741560320,
                     'shared': 180191232,
                     'text': 475136,
                     'vms': 21717270528},
     'memory_percent': 4.6697598070243584,
     'name': 'firefox',
     'nice': 0,
     'num_threads': 130,
     'pid': 10180,
     'status': 'S',
     'time_since_update': 0.424053430557251,
     'username': 'nicolargo'}

Processlist fields:

* ``pid``: Process identifier (PID). (unit is *number*)
* ``name``: Process name. (unit is *string*)
* ``username``: Process owner (user name). (unit is *string*)
* ``status``: Process status (single letter — S sleeping, R running, etc.). (unit is *string*)
* ``nice``: Process nice value. (unit is *number*)
* ``num_threads``: Number of threads spawned by the process. (unit is *number*)
* ``cpu_percent``: Process CPU consumption (can exceed 100% on multi-threaded workloads spread across cores). (unit is *percent*)
* ``memory_percent``: Process resident memory consumption as a percentage of total RAM. (unit is *percent*)
* ``cmdline``: Command line of the process (list of argv tokens). (unit is *list*)
* ``cpu_num``: CPU core number where the process is currently running. (unit is *number*)
* ``memory_info``: Process memory information (psutil pmem namedtuple). (unit is *byte*)
* ``cpu_times``: Process CPU times (psutil pcputimes namedtuple). (unit is *second*)
* ``io_counters``: Process I/O counters (list [read\_bytes, write\_bytes, ..., io\_tag]). (unit is *byte*)
* ``gids``: Process group IDs (psutil pgids namedtuple). (unit is *number*)
* ``time_since_update``: Wall-clock interval since the previous engine refresh (seconds). (unit is *second*)
* ``key``: Name of the primary key field (always \`\`pid\`\`). (unit is *string*)
* ``cpucore``: Number of logical CPU cores (divisor of the Irix-mode CPU%). (unit is *number*)
* ``disable_virtual_memory``: Hide the VIRT column (\`[processlist] disable\_virtual\_memory\`). (unit is *boolean*)

Processlist limits:

.. code-block:: python

    >>> gl.processlist.limits
    {'_categorical': {'nice': {'warning': ['-1',
                                           '-10',
                                           '-11',
                                           '-12',
                                           '-13',
                                           '-14',
                                           '-15',
                                           '-16',
                                           '-17',
                                           '-18',
                                           '-19',
                                           '-2',
                                           '-20',
                                           '-3',
                                           '-4',
                                           '-5',
                                           '-6',
                                           '-7',
                                           '-8',
                                           '-9',
                                           '1',
                                           '10',
                                           '11',
                                           '12',
                                           '13',
                                           '14',
                                           '15',
                                           '16',
                                           '17',
                                           '18',
                                           '19',
                                           '2',
                                           '3',
                                           '4',
                                           '5',
                                           '6',
                                           '7',
                                           '8',
                                           '9']},
                      'status': {'critical': ['D', 'Z'],
                                 'ok': ['I', 'P', 'R', 'W']}},
     'cpu_percent': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'memory_percent': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0}}

Glances programlist
-------------------

.. code-block:: python

    >>> gl.programlist.keys()
    ['firefox', 'python', 'WebExtensions', 'irq/9-acpi', 'zed-editor',
     'kworker/u64:16-kcryptd-252:0-1', 'Isolated Web Co', 'protonvpn-app',
     'multipassd', 'gnome-shell', 'Privileged Cont', 'claude', 'dropbox',
     'MainThread', 'terminator', 'Isolated Servic', 'claude-agent-acp',
     'Web Content', 'gjs', 'RDD Process', 'uv', 'python3', 'dockerd', 'tailscaled',
     'fwupd', 'snapd', 'localsearch-3', 'evolution-calendar-factory',
     'Utility Process', 'systemd-journald', 'Socket Process', 'update-notifier',
     'evolution-source-registry', 'goa-daemon', 'cups-browsed',
     'xdg-desktop-portal-gnome', 'evolution-alarm-notify', 'containerd',
     'wireplumber', 'mutter-x11-frames', 'NetworkManager', 'systemd', 'pipewire',
     'libvirtd', 'ollama', 'pipewire-pulse', 'xdg-desktop-portal-gtk', 'gsd-power',
     'udisksd', 'xdg-desktop-portal', 'polkitd', 'snap', 'forkserver',
     'evolution-addressbook-factory', 'snap-store', 'ibus-extension-gtk3',
     'gnome-shell-calendar-server', 'cupsd', 'gvfsd-recent', 'ibus-x11',
     'gsd-media-keys', 'colord', 'gvfsd-wsdd', 'gvfs-udisks2-volume-monitor',
     'unattended-upgr', 'upowerd', 'gsd-sharing', 'wpa_supplicant', 'gvfsd-dnssd',
     'gvfsd-network', 'gnome-keyring-daemon', 'gsd-xsettings', 'systemd-resolved',
     'gnome-session-service', 'gsd-print-notifications', 'gdm-session-worker',
     'gdm3', 'dbus-daemon', 'bash', 'gvfsd-trash', 'sleep', 'gsd-housekeeping',
     'gsd-datetime', 'gvfsd-http', 'gsd-disk-utility-notify', 'ModemManager',
     'gsd-printer', 'systemd-udevd', 'Xwayland', 'virtlogd', 'virtlockd',
     'gsd-a11y-settings', 'gsd-sound', 'gsd-color', 'iio-sensor-proxy',
     'gsd-usb-protection', 'gvfsd-metadata', 'ibus-daemon', 'accounts-daemon',
     'gsd-wwan', 'gnome-session-init-worker', 'snmpd', 'zed', 'ibus-engine-simple',
     'boltd', 'at-spi-bus-launcher', 'gvfsd', 'goa-identity-service', 'ibus-portal',
     'gsd-smartcard', 'switcheroo-control', 'xdg-document-portal', 'gsd-rfkill',
     'systemd-logind', 'gvfs-mtp-volume-monitor', 'at-spi2-registryd',
     'gsd-keyboard', 'gvfsd-fuse', 'dbus', 'ibus-memconf',
     'gvfs-gphoto2-volume-monitor', 'thermald', 'gvfs-afc-volume-monitor',
     'snapd-desktop-integration', 'gcr-ssh-agent', 'gsd-screensaver-proxy',
     'dconf-service', 'xdg-permission-store', 'gvfs-goa-volume-monitor',
     'bluetoothd', 'gdm-wayland-session', 'ssh-agent', 'systemd-machined',
     'systemd-timesyncd', 'gnome-session-ctl', 'systemd-oomd', 'sd_dummy',
     'avahi-daemon', 'sd_espeak-ng', 'uuidd', 'mpris-proxy', 'speech-dispatcher',
     'rsyslogd', 'fsidd', 'make', 'taplo', 'rtkit-daemon', 'smartd', 'rpcbind',
     'nfsdcld', 'cron', '(sd-pam)', 'sh', 'rpc.idmapd', 'fusermount3', 'dnsmasq',
     'rpc.statd', 'user-session-helper', 'rpc.mountd', 'crashhelper',
     'run-cups-browse', 'cups-proxyd', 'run-cupsd', 'kthreadd',
     'pool_workqueue_release', 'kworker/R-rcu_gp', 'kworker/R-sync_wq',
     'kworker/R-kvfree_rcu_reclaim', 'kworker/R-slub_flushwq', 'kworker/R-netns',
     'kworker/0:0H-kblockd', 'kworker/R-mm_percpu_wq', 'ksoftirqd/0', 'rcu_preempt',
     'rcu_exp_par_gp_kthread_worker/0', 'rcu_exp_gp_kthread_worker', 'migration/0',
     'kprobe-optimizer', 'idle_inject/0', 'cpuhp/0', 'cpuhp/2', 'idle_inject/2',
     'migration/2', 'ksoftirqd/2', 'kworker/2:0H-kblockd', 'cpuhp/4',
     'idle_inject/4', 'migration/4', 'ksoftirqd/4', 'kworker/4:0H-kblockd',
     'cpuhp/6', 'idle_inject/6', 'migration/6', 'ksoftirqd/6',
     'kworker/6:0H-kblockd', 'cpuhp/8', 'idle_inject/8', 'migration/8',
     'ksoftirqd/8', 'kworker/8:0H-kblockd', 'cpuhp/10', 'idle_inject/10',
     'migration/10', 'ksoftirqd/10', 'kworker/10:0H-kblockd', 'cpuhp/12',
     'idle_inject/12', 'migration/12', 'ksoftirqd/12', 'kworker/12:0H-kblockd',
     'cpuhp/13', 'idle_inject/13', 'migration/13', 'ksoftirqd/13',
     'kworker/13:0H-kblockd', 'cpuhp/14', 'idle_inject/14', 'migration/14',
     'ksoftirqd/14', 'kworker/14:0H-kblockd', 'cpuhp/15', 'idle_inject/15',
     'migration/15', 'ksoftirqd/15', 'kworker/15:0H-kblockd', 'cpuhp/1',
     'idle_inject/1', 'migration/1', 'ksoftirqd/1', 'kworker/1:0H-kblockd',
     'cpuhp/3', 'idle_inject/3', 'migration/3', 'ksoftirqd/3',
     'kworker/3:0H-kblockd', 'cpuhp/5', 'idle_inject/5', 'migration/5',
     'ksoftirqd/5', 'kworker/5:0H-kblockd', 'cpuhp/7', 'idle_inject/7',
     'migration/7', 'ksoftirqd/7', 'kworker/7:0H-kblockd', 'cpuhp/9',
     'idle_inject/9', 'migration/9', 'ksoftirqd/9', 'kworker/9:0H-kblockd',
     'cpuhp/11', 'idle_inject/11', 'migration/11', 'ksoftirqd/11',
     'kworker/11:0H-kblockd', 'kdevtmpfs', 'kworker/R-inet_frag_wq',
     'rcu_tasks_kthread', 'rcu_tasks_rude_kthread', 'kauditd', 'khungtaskd',
     'oom_reaper', 'kworker/R-writeback', 'kcompactd0', 'ksmd', 'khugepaged',
     'kworker/R-kblockd', 'kworker/R-blkcg_punt_bio', 'kworker/R-kintegrityd',
     'kworker/R-tpm_dev_wq', 'kworker/R-ata_sff', 'kworker/R-md_bitmap',
     'kworker/R-md_llbitmap_io', 'kworker/R-md_llbitmap_unplug',
     'kworker/R-edac-poller', 'kworker/R-devfreq_wq', 'watchdogd',
     'kworker/R-quota_events_unbound', 'kswapd0', 'ecryptfs-kthread',
     'kworker/R-kthrotld', 'irq/123-pciehp', 'irq/124-pciehp',
     'kworker/R-acpi_thermal_pm', 'hwrng', 'kworker/R-hfi-updates', 'kworker/R-mld',
     'kworker/R-ipv6_addrconf', 'kworker/R-kstrp', 'kworker/R-charger_manager',
     'irq/178-VEN_04F3:00', 'spi0', 'kworker/R-nvme-wq', 'kworker/R-nvme-reset-wq',
     'kworker/R-nvme-delete-wq', 'kworker/R-nvme-auth-wq',
     'kworker/R-USBC000:00-con1', 'kworker/R-USBC000:00-con2',
     'kworker/R-USBC000:00-con3', 'kworker/6:1H-kblockd',
     'kworker/R-kdmflush/252:0', 'kworker/R-kcryptd_io-252:0-1',
     'kworker/R-kcryptd-252:0-1', 'dmcrypt_write/252:0', 'kworker/R-kdmflush/252:1',
     'kworker/0:1H-kblockd', 'kworker/15:1H-i915_cleanup', 'kworker/14:1H-kblockd',
     'kworker/13:1H-i915_cleanup', 'kworker/4:1H-kblockd',
     'kworker/2:1H-i915_cleanup', 'kworker/5:1H-kblockd', 'jbd2/dm-1-8',
     'kworker/R-ext4-rsv-conversion', 'kworker/11:1H-kblockd',
     'kworker/10:1H-kblockd', 'kworker/8:1H-i915_cleanup', 'kworker/1:1H-kblockd',
     'kworker/7:1H-kblockd', 'kworker/12:1H-kblockd', 'kworker/3:1H-kblockd',
     'psimon', 'irq/16-processor_thermal_device_pci', 'jbd2/nvme0n1p2-8',
     'kworker/R-ttm', 'kworker/R-cfg80211', 'card1-crtc0', 'card1-crtc1',
     'card1-crtc2', 'card1-crtc3', 'kworker/R-rpciod', 'kworker/R-xprtiod',
     'irq/203-iwlwifi:default_queue', 'irq/204-iwlwifi:queue_1',
     'irq/205-iwlwifi:queue_2', 'irq/206-iwlwifi:queue_3',
     'irq/207-iwlwifi:queue_4', 'irq/208-iwlwifi:queue_5',
     'irq/209-iwlwifi:queue_6', 'irq/210-iwlwifi:queue_7',
     'irq/211-iwlwifi:queue_8', 'irq/212-iwlwifi:queue_9',
     'irq/213-iwlwifi:queue_10', 'irq/214-iwlwifi:queue_11',
     'irq/215-iwlwifi:queue_12', 'irq/216-iwlwifi:queue_13',
     'irq/217-iwlwifi:queue_14', 'irq/218-iwlwifi:exception', 'irq/200-mei_gsc',
     'irq/201-mei_gsc', 'irq/197-cs35l41 IRQ1 Controller', 'irq/233-AudioDSP',
     'spl_system_task', 'spl_delay_taskq', 'spl_dynamic_tas', 'spl_kmem_cache',
     'zvol_tq-0', 'zvol_tq-1', 'zvol_tq-2', 'arc_prune', 'arc_evict', 'arc_flush',
     'arc_reap', 'dbu_evict', 'dbuf_evict', 'z_vdev_file', 'l2arc_feed',
     'kworker/9:1H-kblockd', 'lockd', 'nfsd', 'krfcommd', 'sd_espeak-ng-mb',
     'kworker/5:2-mm_percpu_wq', 'kworker/10:1-events', 'kworker/7:2-events',
     'kworker/u64:10-kcryptd-252:0-1', 'kworker/9:3-events',
     'kworker/14:0-kdmflush/252:0', 'kworker/0:4-events', 'irq/202-mei_me',
     'kworker/11:0', 'kworker/15:2-events', 'kworker/13:2-events',
     'kworker/11:1-mm_percpu_wq', 'kworker/u64:5-kcryptd-252:0-1',
     'kworker/2:2-events', 'kworker/u64:14-kcryptd-252:0-1',
     'kworker/3:2-i915-unordered', 'kworker/12:1-events',
     'kworker/15:0-cgroup_bpf_destroy', 'kworker/u64:4-kcryptd-252:0-1',
     'kworker/1:2-mm_percpu_wq', 'kworker/u65:0-hci0', 'kworker/0:0-events',
     'kworker/14:1', 'kworker/u65:1-rb_allocator', 'kworker/10:2-kdmflush/252:0',
     'kworker/8:0-events', 'kworker/6:0-events', 'kworker/13:1-events',
     'kworker/9:0-events', 'kworker/4:2-events', 'kworker/3:1-mm_percpu_wq',
     'kworker/u64:7-kcryptd-252:0-1', 'kworker/u64:9-kcryptd-252:0-1',
     'kworker/u64:11-events_unbound', 'kworker/u64:13-kcryptd-252:0-1',
     'kworker/2:1-events', 'kworker/12:2-events', 'kworker/8:1-events',
     'kworker/u64:15-kcryptd-252:0-1', 'kworker/6:1-mm_percpu_wq',
     'kworker/5:1-events', 'kworker/1:0-kdmflush/252:0', 'kworker/u65:2-hci0',
     'kworker/11:2-cgroup_release', 'kworker/u64:0-kcryptd-252:0-1',
     'kworker/u64:2-kcryptd-252:0-1', 'kworker/u64:3-kcryptd-252:0-1',
     'kworker/u64:6-kcryptd-252:0-1', 'kworker/u64:12-kcryptd-252:0-1',
     'kworker/u64:18-kcryptd-252:0-1', 'kworker/u64:19-kcryptd-252:0-1',
     'kworker/4:0-events', 'kworker/9:2-mm_percpu_wq', 'kworker/7:0',
     'kworker/5:0-mm_percpu_wq', 'kworker/0:1', 'kworker/u65:3-rb_allocator',
     'kworker/12:0', 'kworker/8:2-events', 'kworker/13:0', 'kworker/15:1-events',
     'kworker/6:2', 'kworker/4:1', 'kworker/9:1-events']
    >>> gl.programlist['firefox']
    {'cmdline': ['firefox'],
     'cpu_percent': 73.8,
     'cpu_times': {'children_system': 1.34,
                   'children_user': 0.32,
                   'iowait': 0.0,
                   'system': 893.89,
                   'user': 3365.42},
     'io_counters': [3007960064, 5343981568, 3007841280, 5330206720, 1],
     'memory_info': {'data': 1210478592,
                     'dirty': 0,
                     'lib': 0,
                     'rss': 741560320,
                     'shared': 180191232,
                     'text': 475136,
                     'vms': 21717270528},
     'memory_percent': 4.6697598070243584,
     'name': 'firefox',
     'nice': 0,
     'nprocs': 1,
     'num_threads': 130,
     'status': 'S',
     'time_since_update': 0.424053430557251,
     'username': 'nicolargo'}

Programlist fields:

* ``name``: Program name (shared process name aggregating its threads). (unit is *string*)
* ``username``: Program owner (user name, '\_' when children differ). (unit is *string*)
* ``nprocs``: Number of child processes aggregated into this program. (unit is *number*)
* ``status``: Program status ('\_' when children differ). (unit is *string*)
* ``nice``: Program nice value ('\_' when children differ). (unit is *number*)
* ``num_threads``: Total number of threads across the program's children. (unit is *number*)
* ``cpu_percent``: Program CPU consumption (sum across children — can exceed 100%). (unit is *percent*)
* ``memory_percent``: Program resident memory consumption (sum across children). (unit is *percent*)
* ``cmdline``: Command line (the program name, as a single-token list). (unit is *list*)
* ``memory_info``: Aggregated memory information (dict with rss/vms keys). (unit is *byte*)
* ``cpu_times``: Aggregated CPU times (dict with user/system keys). (unit is *second*)
* ``io_counters``: Aggregated I/O counters (concatenated per-child blocks). (unit is *byte*)
* ``time_since_update``: Wall-clock interval since the previous engine refresh (seconds). (unit is *second*)
* ``cpucore``: Number of logical CPU cores (divisor of the Irix-mode CPU%). (unit is *number*)
* ``disable_virtual_memory``: Hide the VIRT column (\`[processlist] disable\_virtual\_memory\`). (unit is *boolean*)

Programlist limits:

.. code-block:: python

    >>> gl.programlist.limits
    {'cpu_percent': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'memory_percent': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0}}

Glances psutilversion
---------------------

.. code-block:: python

    >>> gl.psutilversion
    {'time_since_update': 0.4058925999997882, 'version': '7.2.2'}

Psutilversion fields:

* ``version``: psutil version. (unit is *string*)

Glances quicklook
-----------------

.. code-block:: python

    >>> gl.quicklook
    {'bar_char': '▪',
     'cpu': 13.7,
     'cpu_hz': 4475000000,
     'cpu_hz_current': 1091528875,
     'cpu_log_core': 16,
     'cpu_name': '13th Gen Intel(R) Core(TM) i7-13620H',
     'cpu_phys_core': 10,
     'gpu_mem': 2.5,
     'gpu_proc': 0.0,
     'load': 5.0,
     'max_cpu_display': 4,
     'mem': 55.5,
     'percpu': [{'cpu_number': 0, 'level': 'ok', 'total': 18.2},
                {'cpu_number': 1, 'level': 'ok', 'total': 0.0},
                {'cpu_number': 2, 'level': 'ok', 'total': 8.3},
                {'cpu_number': 3, 'level': 'ok', 'total': 0.0},
                {'cpu_number': 4, 'level': 'critical', 'total': 100.0},
                {'cpu_number': 5, 'level': 'ok', 'total': 7.7},
                {'cpu_number': 6, 'level': 'careful', 'total': 69.2},
                {'cpu_number': 7, 'level': 'ok', 'total': 0.0},
                {'cpu_number': 8, 'level': 'ok', 'total': 8.3},
                {'cpu_number': 9, 'level': 'ok', 'total': 0.0},
                {'cpu_number': 10, 'level': 'ok', 'total': 7.7},
                {'cpu_number': 11, 'level': 'ok', 'total': 0.0},
                {'cpu_number': 12, 'level': 'ok', 'total': 0.0},
                {'cpu_number': 13, 'level': 'ok', 'total': 8.3},
                {'cpu_number': 14, 'level': 'ok', 'total': 8.3},
                {'cpu_number': 15, 'level': 'ok', 'total': 8.3}],
     'percpu_other': {'level': 'ok', 'total': 4.05},
     'stats_list': ['cpu', 'mem', 'load'],
     'swap': 43.9,
     'time_since_update': 0.4055701940014842}

Quicklook fields:

* ``cpu``: CPU percent usage. (unit is *percent*)
* ``mem``: MEM percent usage. (unit is *percent*)
* ``swap``: SWAP percent usage. (unit is *percent*)
* ``load``: LOAD percent usage (15 min, normalized by core count). (unit is *percent*)
* ``gpu_mem``: Average GPU memory consumption. (unit is *percent*)
* ``gpu_proc``: Average GPU processor consumption. (unit is *percent*)
* ``percpu``: Per-core CPU usage (list of {cpu\_number, total, level}). (unit is *percent*)
* ``percpu_other``: Mean + level of the CPU cores hidden by max\_cpu\_display ({total, level}), or None when every core is shown. (unit is *percent*)
* ``max_cpu_display``: Number of per-core bars shown before collapsing the rest into percpu\_other ([percpu] max\_cpu\_display). (unit is *number*)
* ``cpu_log_core``: Number of logical CPU cores. (unit is *number*)
* ``cpu_phys_core``: Number of physical CPU cores. (unit is *number*)
* ``cpu_name``: CPU name. (unit is *string*)
* ``cpu_hz_current``: CPU current frequency (Hz). (unit is *hertz*)
* ``cpu_hz``: CPU max frequency (Hz). (unit is *hertz*)
* ``stats_list``: Stats displayed as bars, in display order ([quicklook] list). (unit is *string*)
* ``bar_char``: Character used to fill the bars ([quicklook] bar\_char). (unit is *string*)

Quicklook limits:

.. code-block:: python

    >>> gl.quicklook.limits
    {'cpu': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'gpu_mem': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'gpu_proc': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'load': {'careful': 70.0, 'critical': 500.0, 'warning': 100.0},
     'mem': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0},
     'swap': {'careful': 50.0, 'critical': 90.0, 'warning': 70.0}}

Glances sensors
---------------

.. code-block:: python

    >>> gl.sensors.keys()
    ['Ambient (mean)', 'BAT BAT0', 'CPU', 'CPU Fan', 'Composite', 'Core (mean)',
     'HDD', 'Package id 0', 'SODIMM', 'Sensor (mean)', 'Video Fan',
     'dell_smm (mean)', 'i915 0', 'iwlwifi_1 0', 'temp']
    >>> gl.sensors['Ambient (mean)']
    {'critical': None,
     'label': 'Ambient (mean)',
     'type': 'temperature_core',
     'unit': 'C',
     'value': 39,
     'warning': 0}

Sensors fields:

* ``label``: Sensor label. (unit is *string*)
* ``type``: Sensor type (temperature\_core, fan\_speed, battery). (unit is *string*)
* ``unit``: Sensor unit. (unit is *string*)
* ``value``: Sensor value. (unit is *number*)
* ``warning``: Hardware warning threshold. (unit is *number*)
* ``critical``: Hardware critical threshold. (unit is *number*)
* ``status``: Battery charge status. (unit is *string*)

Glances system
--------------

.. code-block:: python

    >>> gl.system
    {'hostname': 'nicolargo-xps15',
     'hr_name': 'Ubuntu 26.04 64bit / Linux 7.0.0-44-generic',
     'linux_distro': 'Ubuntu 26.04',
     'os_name': 'Linux',
     'os_version': '7.0.0-44-generic',
     'platform': '64bit',
     'time_since_update': 0.21628358899761224}

System fields:

* ``os_name``: Operating system name. (unit is *string*)
* ``hostname``: Hostname. (unit is *string*)
* ``platform``: Platform (32 or 64 bits). (unit is *string*)
* ``linux_distro``: Linux distribution. (unit is *string*)
* ``os_version``: Operating system version. (unit is *string*)
* ``hr_name``: Human readable operating system name. (unit is *string*)

Glances uptime
--------------

.. code-block:: python

    >>> gl.uptime
    {'seconds': 350130, 'time_since_update': 0.21657230599521426}

Uptime fields:

* ``seconds``: Seconds elapsed since the system booted. (unit is *seconds*)

Glances version
---------------

.. code-block:: python

    >>> gl.version
    {'time_since_update': 0.21675497999967774, 'version': '5.0.1'}

Version fields:

* ``version``: Glances version. (unit is *string*)

Glances wifi
------------

.. code-block:: python

    >>> gl.wifi.keys()
    ['wlp0s20f3']
    >>> gl.wifi['wlp0s20f3']
    {'quality_level': -72.0, 'quality_link': 38.0, 'ssid': 'wlp0s20f3'}

Wifi fields:

* ``ssid``: Wi-Fi network name (interface name). (unit is *string*)
* ``quality_link``: Signal quality level. (unit is *dBm*)
* ``quality_level``: Signal strength level. (unit is *dBm*)

Helpers
-------

Human-readable units, as the terminal interface shows them:

.. code-block:: python

    >>> gl.auto_unit(gl.mem["used"])
    '8.21G'

A percentage as a text bar:

.. code-block:: python

    >>> gl.bar(gl.mem["percent"])
    '■■■■■■■■■■□□□□□□□□'

The top processes (the API's own process is left out):

.. code-block:: python

    >>> gl.top_process()
    [{'cpu_percent': 73.8,
      'memory_percent': 4.6697598070243584,
      'name': 'firefox',
      'pid': 10180},
     {'cpu_percent': 46.8,
      'memory_percent': 9.62095102201051,
      'name': 'WebExtensions',
      'pid': 11426},
     {'cpu_percent': 2.5,
      'memory_percent': 2.2089437978047783,
      'name': 'zed-editor',
      'pid': 415833}]

Reference
---------

.. code-block:: python

    GlancesAPI(config_path: 'str | None' = None, background: 'bool' = False, plugins: 'list[str] | None' = None, refresh: 'float | None' = None, disable_config_exec: 'bool' = False) -> 'None'

.. code-block:: text

    Glances' stats, from Python.
    
    Args:
        config_path: an extra ``glances.conf``, layered over the usual search
            path (system file, XDG file, ``GLANCES_<SECTION>__<KEY>``), as
            ``-C`` does. ``sys.argv`` is never read.
        background: run the v5 scheduler in a thread, so stats stay fresh and
            the history and alerts fill up between reads. Off by default: then
            a plugin is updated when it is read.
        plugins: build only these plugins (and what they depend on), e.g.
            ``["cpu", "mem"]``. Default: every plugin ``glances.conf`` enables.
        refresh: seconds, overriding ``[global] refresh`` as ``-t`` does: how
            long a read stays cached on demand, and the scheduler's cadence in
            the background (per-plugin ``[<plugin>] refresh`` keys still win).
        disable_config_exec: as ``--disable-config-exec``: the commands that
            ``glances.conf`` gives the AMPs run without shell operators.
    
    Use it as a context manager, or call ``close()``: some plugins hold
    background resources until then.

.. code-block:: python

    GlancesAPI.alerts() -> 'list[dict[str, Any]]'

.. code-block:: text

    The alert events recorded so far, as ``/api/5/alert`` serves them.

.. code-block:: python

    GlancesAPI.auto_unit(number: 'Any', low_precision: 'bool' = False, min_symbol: 'str' = 'K', none_symbol: 'str' = '-') -> 'str'

.. code-block:: text

    A number as a human-readable string with a unit suffix (``6.07G``). Same as v4.

.. code-block:: python

    GlancesAPI.bar(value: 'float', size: 'int' = 18, bar_char: 'str' = '■', empty_char: 'str' = '□', pre_char: 'str' = '', post_char: 'str' = '') -> 'str'

.. code-block:: text

    A percentage as a text bar (``■■□□□□``). Same as v4.

.. code-block:: python

    GlancesAPI.close() -> 'None'

.. code-block:: text

    Stop the scheduler if it runs, release the plugins' resources, stop the loop.

.. code-block:: python

    GlancesAPI.plugins() -> 'list[str]'

.. code-block:: text

    The plugins this API built (enabled in glances.conf, and in `plugins=` if given).

.. code-block:: python

    GlancesAPI.top_process(limit: 'int' = 3, sorted_by: 'str' = 'cpu_percent', sorted_by_secondary: 'str' = 'memory_percent') -> 'list[dict[str, Any]]'

.. code-block:: text

    The top processes, sorted by `sorted_by` then `sorted_by_secondary`.
    
    Leaves out kernel threads (no command line), as v4 does, and this
    process itself, which is the one reading its own load. v4 matched
    "glances" as a whole argument instead, which missed `/usr/bin/glances`.

.. code-block:: python

    PluginView(plugin: 'GlancesPluginBase') -> 'None'

.. code-block:: text

    A read-only snapshot of one plugin, as it was when it was read (design §5.4).
    
    A mapping: ``view[key]``, ``get``, ``keys``, ``items``, ``len``, ``in``.
    For a collection plugin the keys are the primary-key values
    (``gl.network["eth0"]``, ``gl.processlist[1234]``, ``gl.fs["/home"]``);
    for a scalar plugin they are the field names.
    
    Everything it holds is a copy: changing it changes nothing Glances, or a
    later read, sees. Read ``gl.<plugin>`` again for fresh values.
    
    Attributes:
        name: the plugin name.
        raw: the payload, as ``/api/5/<plugin>`` serves it without its
            ``_``-prefixed metadata (v4 ``get_raw()``).
        fields: the schema, ``fields_description`` (``/api/5/<plugin>/info``).
        limits: the effective thresholds (v4 ``.limits``).
        levels: the alert level of each watched field, ``_levels``.

.. code-block:: python

    PluginView.history(nb: 'int' = 0, field: 'str | None' = None, item: 'str | None' = None) -> 'dict[str, Any]'

.. code-block:: text

    The plugin's history, as ``/api/5/<plugin>/history`` serves it.
    
    Read when called, not when the view was taken. Raises ``KeyError`` for
    a field the plugin does not historise or an item it has no series for.
