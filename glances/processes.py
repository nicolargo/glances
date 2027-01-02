#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2024 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

import os

import psutil

from glances.filter import GlancesFilter, GlancesFilterList
from glances.globals import (
    BSD,
    LINUX,
    MACOS,
    WINDOWS,
    dictlist_first_key_value,
    list_of_namedtuple_to_list_of_dict,
    namedtuple_to_dict,
)
from glances.logger import logger
from glances.programs import processes_to_programs
from glances.timer import Timer, getTimeSinceLastUpdate

if WINDOWS:
    from glances.processes_windows import ProcessTable

psutil_version_info = tuple([int(num) for num in psutil.__version__.split('.')])

# This constant defines the list of mandatory processes stats. Thoses stats can not be disabled by the user
mandatory_processes_stats_list = ['pid', 'name']

# This constant defines the list of available processes sort key
sort_processes_stats_list = ['cpu_percent', 'memory_percent', 'username']
sort_processes_stats_list += ['cpu_times', 'io_counters', 'name', 'cpu_num']

# Sort dictionary for human
sort_for_human = {
    'io_counters': 'disk IO',
    'cpu_percent': 'CPU consumption',
    'memory_percent': 'memory consumption',
    'cpu_times': 'process time',
    'username': 'user name',
    'name': 'processs name',
    'cpu_num': 'CPU core number',
    None: 'None',
}


# Flag set by the Linux kernel on its own threads (PF_KTHREAD in include/linux/sched.h)
PF_KTHREAD = 0x00200000


class GlancesProcesses:
    """Get processed stats using the psutil library."""

    def __init__(self, cache_timeout=60):
        """Init the class to collect stats about processes."""
        # Init the args, coming from the classes derived from GlancesMode
        # Should be set by the set_args method
        self.args = None

        # The internals caches will be cleaned each 'cache_timeout' seconds
        self.cache_timeout = cache_timeout
        # First iteration, no cache
        self.cache_timer = Timer(0)

        # Init the io_old dict used to compute the IO bitrate
        # key = pid
        # value = [ read_bytes_old, write_bytes_old ]
        self.io_old = {}

        # Init stats
        self.auto_sort = None
        self._sort_key = None
        # Default processes sort key is 'auto'
        # Can be overwrite from the configuration file (issue#1536) => See glances_processlist.py init
        self.set_sort_key('auto', auto=True)
        self.processlist = []
        # Same, before the process filter and focus are applied
        self.processlist_full = []
        # The value of `process_filter_id` just before the filter was applied to `processlist`
        self.processlist_filter_id = None
        self.reset_processcount()

        # Aggregation of processlist, valid while _programs_source is still the current list
        self._programs = []
        self._programs_source = None

        # Cache is a dict with key=pid and value = dict of cached value
        self.processlist_cache = {}

        # Same for the stats which do not have to be read at each refresh, see get_fixed_stats
        self.fixed_stats = {}

        # Windows only: the stats of all the processes, read at once
        self.process_table = ProcessTable() if WINDOWS else None

        # List of processes to focus on
        self._filter_focus = GlancesFilterList()

        # List of processes stats to export
        # Only process matching one of the filter will be exported
        self._filter_export = GlancesFilterList()
        self.processlist_export = []

        # Tag to enable/disable the processes stats (to reduce the Glances CPU consumption)
        # Default is to enable the processes stats
        self.disable_tag = False

        # Extended stats for top process is enable by default
        self.disable_extended_tag = False
        self.extended_process = None

        # v5 TUI: the process to grab extended stats for, named by PID.
        # None (the default) leaves v4's position-based path
        # (`is_selected_extended_process`) in sole charge, so nothing changes
        # for a caller that never sets it.
        self.extended_pid = None

        # Tests (and disable if not available) optionals features
        self._test_grab()

        # Maximum number of processes showed in the UI (None if no limit)
        self._max_processes = None

        # Process filter
        self._filter = GlancesFilter()
        # Incremented each time the filter is set: the same pattern set twice has two IDs
        self.process_filter_id = 0

        # Whether or not to hide kernel threads
        self.no_kernel_threads = False

        # Store maximums values in a dict
        # Used in the UI to highlight the maximum value
        self._max_values_list = ('cpu_percent', 'memory_percent')
        # { 'cpu_percent': 0.0, 'memory_percent': 0.0 }
        self._max_values = {}
        self.reset_max_values()

        # Set the key's list be disabled in order to only display specific attribute in the process list
        self.disable_stats = []

    def _test_grab(self):
        """Test somes optionals features"""
        # Test if the system can grab io_counters
        try:
            p = psutil.Process()
            p.io_counters()
        except Exception as e:
            logger.warning(f'PsUtil can not grab processes io_counters ({e})')
            self.disable_io_counters = True
        else:
            logger.debug('PsUtil can grab processes io_counters')
            self.disable_io_counters = False

        # Test if the system can grab gids
        try:
            p = psutil.Process()
            p.gids()
        except Exception as e:
            logger.warning(f'PsUtil can not grab processes gids ({e})')
            self.disable_gids = True
        else:
            logger.debug('PsUtil can grab processes gids')
            self.disable_gids = False

        # Test if the system can grab cpu_num
        try:
            p = psutil.Process()
            p.cpu_num()
        except (AttributeError, Exception) as e:
            logger.warning(f'PsUtil can not grab process cpu_num ({e})')
            self.disable_cpu_num = True
        else:
            logger.debug('PsUtil can grab process cpu_num')
            self.disable_cpu_num = False

    def set_args(self, args):
        """Set args."""
        self.args = args

        if self.args.process_focus is not None:
            logger.info(f"Focus process filter (--process-focus option) is set to: {self.args.process_focus}")
            self.process_focus = self.args.process_focus

    def reset_internal_cache(self):
        """Reset the internal cache."""
        self.cache_timer = Timer(0)
        self.processlist_cache = {}
        self.fixed_stats = {}
        if hasattr(psutil.process_iter, 'cache_clear'):
            # Cache clear only available in PsUtil 6 or higher
            psutil.process_iter.cache_clear()

    def reset_processcount(self):
        """Reset the global process count"""
        self.processcount = {'total': 0, 'running': 0, 'sleeping': 0, 'thread': 0, 'pid_max': None}

    def update_processcount(self, plist):
        """Update the global process count from the current processes list"""
        # Update the maximum process ID (pid) number
        self.processcount['pid_max'] = self.pid_max
        # For each status key in the processcount dict
        # count the number of processes with the same status
        # Note: only the status keys should be counted, the other ones
        # ('pid_max', 'thread' and 'total') are computed separately (see issue #3637)
        for k in ('running', 'sleeping'):
            self.processcount[k] = len(list(filter(lambda v: v.get('status', '?') == k, plist)))
        # Compute thread
        try:
            self.processcount['thread'] = sum(i['num_threads'] for i in plist if i['num_threads'] is not None)
        except KeyError:
            self.processcount['thread'] = None
        # Compute total
        self.processcount['total'] = len(plist)

    def enable(self):
        """Enable process stats."""
        self.disable_tag = False
        self.update()

    def disable(self):
        """Disable process stats."""
        self.disable_tag = True

    def enable_extended(self):
        """Enable extended process stats."""
        self.disable_extended_tag = False
        self.update()

    def disable_extended(self):
        """Disable extended process stats."""
        self.disable_extended_tag = True

    @property
    def pid_max(self):
        """Get the maximum PID value.

        On Linux, the value is read from the `/proc/sys/kernel/pid_max` file.

        From `man 5 proc`:
        The default value for this file, 32768, results in the same range of
        PIDs as on earlier kernels. On 32-bit platforms, 32768 is the maximum
        value for pid_max. On 64-bit systems, pid_max can be set to any value
        up to 2^22 (PID_MAX_LIMIT, approximately 4 million).

        If the file is unreadable or not available for whatever reason,
        returns None.

        Some other OSes:
        - On FreeBSD and macOS the maximum is 99999.
        - On OpenBSD >= 6.0 the maximum is 99999 (was 32766).
        - On NetBSD the maximum is 30000.

        :returns: int or None
        """
        if LINUX:
            # XXX: waiting for https://github.com/giampaolo/psutil/issues/720
            try:
                with open('/proc/sys/kernel/pid_max', 'rb') as f:
                    return int(f.read())
            except OSError:
                return None
        else:
            return None

    @property
    def processes_count(self):
        """Get the current number of processes showed in the UI."""
        # Defensive guard: when _max_processes is not set (e.g. client/server
        # mode before the display class assigns it), return 0 instead of
        # raising TypeError. See issue #3221.
        if self._max_processes is None:
            return 0
        return min(self._max_processes - 2, glances_processes.processcount['total'] - 1)

    @property
    def max_processes(self):
        """Get the maximum number of processes showed in the UI."""
        return self._max_processes

    @max_processes.setter
    def max_processes(self, value):
        """Set the maximum number of processes showed in the UI."""
        self._max_processes = value

    @property
    def disable_stats(self):
        """Set disable_stats list"""
        return self._disable_stats

    @disable_stats.setter
    def disable_stats(self, stats_list):
        """Set disable_stats list"""
        self._disable_stats = [i for i in stats_list if i not in mandatory_processes_stats_list]

    @property
    def process_filter_input(self):
        """Get the process filter (given by the user)."""
        return self._filter.filter_input

    @property
    def process_filter(self):
        """Get the process filter (current apply filter)."""
        return self._filter.filter

    @process_filter.setter
    def process_filter(self, value):
        """Set the process filter."""
        self._filter.filter = value
        # Last: a list built meanwhile keeps the previous ID
        self.process_filter_id += 1

    @property
    def process_filter_key(self):
        """Get the process filter key."""
        return self._filter.filter_key

    @property
    def process_filter_re(self):
        """Get the process regular expression compiled."""
        return self._filter.filter_re

    # Process focus filter
    # List of Glances filter

    @property
    def process_focus(self):
        """Get the focus process filter."""
        return self._filter_focus.filter

    @process_focus.setter
    def process_focus(self, value):
        """Set the focus process filter list."""
        self._filter_focus.filter = value

    # Export filter
    # List of Glances filter

    @property
    def export_process_filter(self):
        """Get the export process filter (current export process filter list)."""
        return self._filter_export.filter

    @export_process_filter.setter
    def export_process_filter(self, value):
        """Set the export process filter list."""
        self._filter_export.filter = value

    # Kernel threads

    def disable_kernel_threads(self):
        """Ignore kernel threads in process list."""
        self.no_kernel_threads = True

    @property
    def sort_reverse(self):
        """Return True to sort processes in reverse 'key' order, False instead."""
        return self.sort_key not in ['name', 'username', 'cpu_num']

    def max_values(self):
        """Return the max values dict."""
        return self._max_values

    def get_max_values(self, key):
        """Get the maximum values of the given stat (key)."""
        return self._max_values[key]

    def set_max_values(self, key, value):
        """Set the maximum value for a specific stat (key)."""
        self._max_values[key] = value

    def reset_max_values(self):
        """Reset the maximum values dict."""
        self._max_values = {}
        for k in self._max_values_list:
            self._max_values[k] = 0.0

    def set_extended_stats(self, proc):
        """Set the extended stats for the given PID."""
        # - cpu_affinity (Linux, Windows, FreeBSD)
        # - ionice (Linux and Windows > Vista)
        # - num_ctx_switches (not available on Illumos/Solaris)
        # - num_fds (Unix-like)
        # - num_handles (Windows)
        # - memory_maps (only swap, Linux)
        #   https://www.cyberciti.biz/faq/linux-which-process-is-using-swap/
        # - connections (TCP and UDP)
        # - CPU min/max/mean

        # Set the extended stats list (OS dependent)
        # Keep what this psutil build exposes: `as_dict()` raises on an unknown
        # attribute name, which would disable the extended stats altogether
        # (macOS has no cpu_affinity/ionice, FreeBSD no ionice).
        # psutil 8.0 deprecates num_ctx_switches in favor of ctx_switches.
        ctx_switches = 'ctx_switches' if hasattr(psutil.Process, 'ctx_switches') else 'num_ctx_switches'
        extended_stats = [attr for attr in ('cpu_affinity', 'ionice', ctx_switches) if hasattr(psutil.Process, attr)]
        if LINUX:
            # num_fds only available on Unix system (see issue #1351)
            extended_stats += ['num_fds']
        if WINDOWS:
            extended_stats += ['num_handles']

        ret = {}
        try:
            logger.debug('Grab extended stats for process {}'.format(proc['pid']))

            # Get PID of the selected process
            selected_process = psutil.Process(proc['pid'])

            # Get the extended stats for the selected process
            ret = selected_process.as_dict(attrs=extended_stats, ad_value=None)
            # Keep the num_ctx_switches key whatever the psutil version
            if 'ctx_switches' in ret:
                ret['num_ctx_switches'] = ret.pop('ctx_switches')

            # Get memory swap for the selected process (Linux Only)
            ret['memory_swap'] = self.__get_extended_memory_swap(selected_process)

            # Get number of TCP and UDP network connections for the selected process
            ret['tcp'], ret['udp'] = self.__get_extended_connections(selected_process)
        except (psutil.NoSuchProcess, ValueError, AttributeError) as e:
            logger.error(f'Can not grab extended stats ({e})')
            self.extended_process = None
            ret['extended_stats'] = False
        else:
            # Compute CPU (%) and MEM (RES, bytes) min/max/mean
            # Merge the returned dict with the current on
            ret.update(self.__get_min_max_mean(proc))
            self.extended_process = ret
            ret['extended_stats'] = True
        return namedtuple_to_dict(ret)

    def get_extended_stats(self):
        """Return the extended stats.

        Return the process stat when extended_stats = True
        """
        for p in self.processlist:
            if p.get('extended_stats'):
                return p
        return None

    def __get_min_max_mean(self, proc):
        """Return the min/max/mean for the given process.

        CPU is in percent, MEMORY is the RES (RSS) in bytes.
        The accumulators live in self.extended_process and are reset on (re)pin.
        """
        ret = {}
        memory_info = proc.get('memory_info')
        if isinstance(memory_info, dict):
            rss = memory_info.get('rss')
        else:
            rss = getattr(memory_info, 'rss', None)
        for stat_prefix, value in (('cpu', proc.get('cpu_percent')), ('memory', rss)):
            min_key = stat_prefix + '_min'
            max_key = stat_prefix + '_max'
            mean_sum_key = stat_prefix + '_mean_sum'
            mean_counter_key = stat_prefix + '_mean_counter'
            if value is None:
                # Not available this cycle (e.g. access denied): keep the previous values
                for k in (min_key, max_key, mean_sum_key, mean_counter_key, stat_prefix + '_mean'):
                    if k in self.extended_process:
                        ret[k] = self.extended_process[k]
                continue
            if min_key not in self.extended_process:
                ret[min_key] = value
            else:
                ret[min_key] = min(value, self.extended_process[min_key])
            if max_key not in self.extended_process:
                ret[max_key] = value
            else:
                ret[max_key] = max(value, self.extended_process[max_key])
            if mean_sum_key not in self.extended_process:
                ret[mean_sum_key] = value
            else:
                ret[mean_sum_key] = self.extended_process[mean_sum_key] + value
            if mean_counter_key not in self.extended_process:
                ret[mean_counter_key] = 1
            else:
                ret[mean_counter_key] = self.extended_process[mean_counter_key] + 1
            ret[stat_prefix + '_mean'] = ret[mean_sum_key] / ret[mean_counter_key]
        return ret

    def __get_extended_memory_swap(self, process):
        """Return the memory swap for the given process"""
        if not LINUX:
            return None
        memory_swap = None
        try:
            memory_swap = sum([v.swap for v in process.memory_maps()])
        except (psutil.NoSuchProcess, KeyError):
            # (KeyError catch for issue #1551)
            # `pass` here left `memory_swap` UNBOUND, so the `return` below
            # raised UnboundLocalError instead of reporting "no swap figure".
            # Unreachable until v5 gained the `e` key (2.X-b3): nothing else
            # calls `set_extended_stats`, and the two ways in are a process
            # that exits mid-grab and issue #1551 -- the first of which is
            # exactly what pinning a short-lived process does.
            pass
        except (psutil.AccessDenied, NotImplementedError):
            # NotImplementedError: /proc/${PID}/smaps file doesn't exist
            # on kernel < 2.6.14 or CONFIG_MMU kernel configuration option
            # is not enabled (see psutil #533/glances #413).
            memory_swap = None
        return memory_swap

    def __get_extended_connections(self, process):
        """Return a tuple with (tcp, udp) connections count.

        The code is compliant with both PsUtil<6 and Psutil>=6
        """
        try:
            # Hack for issue #2754 (PsUtil 6+)
            if psutil_version_info[0] >= 6:
                tcp = len(process.net_connections(kind="tcp"))
                udp = len(process.net_connections(kind="udp"))
            else:
                tcp = len(process.connections(kind="tcp"))
                udp = len(process.connections(kind="udp"))
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            # Manage issue1283 (psutil.AccessDenied)
            tcp = None
            udp = None
        return tcp, udp

    def is_extended_pid(self, pid):
        """Return True if `pid` is the v5 TUI's selected process.

        v4 pushes its cursor POSITION into the engine through `set_args`
        (`is_selected_extended_process`). v5 does not hand the engine its
        argparse namespace at all — and a position is the wrong handle
        regardless: the list is re-sorted on every cycle, so position 3 names
        a different process from one refresh to the next and the extended
        block would describe a moving target. A PID does not move.
        """
        return self.extended_pid is not None and pid == self.extended_pid

    def is_selected_extended_process(self, position):
        """Return True if the process is the selected one for extended stats."""
        return (
            hasattr(self.args, 'programs')
            and not self.args.programs
            and hasattr(self.args, 'enable_process_extended')
            and self.args.enable_process_extended
            and not self.disable_extended_tag
            and hasattr(self.args, 'cursor_position')
            and position == self.args.cursor_position
            and not self.args.disable_cursor
        )

    def process_iter(self, attrs):
        # Same as psutil.process_iter(attrs=attrs, ad_value=None) but skip a process raising
        # NoSuchProcess or SystemError instead of aborting the whole list (see psutil
        # issue #3024 and issue #3811), and do not read the hidden kernel threads and the
        # fixed stats. On Windows, most of the stats come from the process table
        # Yield (process, info) pairs: setting Process.info is deprecated since psutil 8.0
        table = self.process_table.read(attrs) if self.process_table else {}
        for p in psutil.process_iter():
            if self.no_kernel_threads and LINUX and self.is_kernel_thread(p.pid):
                continue
            fixed = self.fixed_stats.get(p.pid)
            known = {**(fixed or {}), **table.get(p.pid, {})}
            try:
                info = p.as_dict(attrs=[a for a in attrs if a not in known] if known else attrs, ad_value=None)
            except (psutil.NoSuchProcess, SystemError):
                continue
            info.update(known)
            if fixed is None:
                self.fixed_stats[p.pid] = self.get_fixed_stats(p.pid, info)
            yield p, info

    def get_fixed_stats(self, pid, info):
        """Return the stats of a process which are kept until the cache is reset."""
        fixed = {}
        if LINUX and self.is_kernel_thread(pid):
            # No memory of its own, a single thread and the groups of root
            fixed = {k: info[k] for k in ('memory_info', 'memory_percent', 'num_threads', 'gids') if k in info}
        if 'io_counters' in info and info['io_counters'] is None:
            # Access denied: the process of another user
            fixed['io_counters'] = None
        return fixed

    @staticmethod
    def is_kernel_thread(pid):
        """Return True if pid is a Linux kernel thread."""
        try:
            with open(f'{psutil.PROCFS_PATH}/{pid}/stat', 'rb') as f:
                stat = f.read()
            # The second field is the process name, in parentheses. It can contain
            # spaces and parentheses, so start after the last one.
            return bool(int(stat.rpartition(b')')[2].split()[6]) & PF_KTHREAD)
        except (OSError, IndexError, ValueError):
            return False

    @staticmethod
    def is_running(p):
        """Return p.is_running(), but only ask psutil if /proc/<pid> is not the same as before.

        psutil creates a new Process for each call. On Linux, a new process with the same PID
        also has a new /proc/<pid>, so the inode shows if p is still the same process.
        """
        if not LINUX:
            return p.is_running()
        try:
            stat = os.stat(f'{psutil.PROCFS_PATH}/{p.pid}')
        except OSError:
            return p.is_running()
        inode = (stat.st_ino, stat.st_ctime_ns)
        if getattr(p, 'proc_inode', None) != inode:
            if not p.is_running():
                return False
            p.proc_inode = inode
        return True

    def build_process_list(self, sorted_attrs):
        # Build the processes stats list (it is why we need psutil>=5.3.0) (see issue #2755)
        processlist = list(
            filter(
                lambda p_info: (
                    not (BSD and p_info[1]['name'] == 'idle')
                    and not (WINDOWS and p_info[1]['name'] == 'System Idle Process')
                    and not (MACOS and p_info[1]['name'] == 'kernel_task')
                ),
                self.process_iter(sorted_attrs),
            )
        )

        # Only get the info dict
        # PsUtil 6+ no longer check PID reused #2755 so use is_running in the loop
        # Note: not sure it is realy needed but CPU consumption look the same with or without it
        running_processlist = []
        for p, info in processlist:
            try:
                if self.is_running(p):
                    running_processlist.append(info)
            except (psutil.Error, SystemError, TypeError) as e:
                logger.debug(f'Could not check process {p.pid}: {e}')
                # is_running() had no guard here at all. psutil.Error and SystemError
                # follow the same precedent as process_iter() above (psutil #3024);
                # TypeError is the one in issue #3935, raised by
                # psutil._psplatform.Process(pid) built by Process(self.pid) inside
                # is_running() (639 -> 314 -> 341). A process that can not be checked
                # stays in the list: dropping it would empty the list when the error
                # hits every process
                running_processlist.append(info)

        return running_processlist

    def get_sorted_attrs(self):
        defaults = ['cpu_percent', 'cpu_times', 'memory_percent', 'name', 'status', 'num_threads']
        optional = ['io_counters'] if not self.disable_io_counters else []

        return defaults + optional

    def get_displayed_attr(self):
        defaults = ['memory_info', 'nice', 'pid']
        optional = []
        if not self.disable_gids:
            optional.append('gids')
        if not self.disable_cpu_num:
            optional.append('cpu_num')

        return defaults + optional

    def get_cached_attrs(self):
        return ['cmdline', 'username']

    def maybe_add_cached_attrs(self, sorted_attrs, cached_attrs):
        # Some stats are not sort key
        # An optimisation can be done be only grabbed displayed_attr
        # for displayed processes (but only in standalone mode...)
        sorted_attrs.extend(self.get_displayed_attr())
        # Some stats are cached (not necessary to be refreshed every time)
        if self.cache_timer.finished():
            sorted_attrs += cached_attrs
            self.cache_timer.set(self.cache_timeout)
            self.cache_timer.reset()
            self.fixed_stats = {}
            is_cached = False
        else:
            is_cached = True

        return is_cached, sorted_attrs

    def get_pid_time_and_status(self, time_since_update, proc):
        # PID is the key
        proc['key'] = 'pid'

        # Time since last update (for disk_io rate computation)
        proc['time_since_update'] = time_since_update

        # Process status (only keep the first char)
        # A stopped process is T, as in ps: S is for the sleeping ones
        status = str(proc.get('status', '?'))
        proc['status'] = 'T' if status == psutil.STATUS_STOPPED else status[:1].upper()

        return proc

    def get_io_counters(self, proc):
        # procstat['io_counters'] is a list:
        # [read_bytes, write_bytes, read_bytes_old, write_bytes_old, io_tag]
        # If io_tag = 0 > Access denied or first time (display "?")
        # If io_tag = 1 > No access denied (display the IO rate)
        if 'io_counters' in proc and proc['io_counters'] is not None:
            io_new = [proc['io_counters'][2], proc['io_counters'][3]]
            # For IO rate computation
            # Append saved IO r/w bytes
            try:
                proc['io_counters'] = io_new + self.io_old[proc['pid']]
                io_tag = 1
            except KeyError:
                proc['io_counters'] = io_new + [0, 0]
                io_tag = 0
            # then save the IO r/w bytes
            self.io_old[proc['pid']] = io_new
        else:
            proc['io_counters'] = [0, 0] + [0, 0]
            io_tag = 0
        # Append the IO tag (for display)
        proc['io_counters'] += [io_tag]

        return proc

    def maybe_add_cached_stats(self, is_cached, cached_attrs, proc):
        if is_cached:
            # Grab cached values (in case of a new incoming process)
            if proc['pid'] not in self.processlist_cache:
                try:
                    self.processlist_cache[proc['pid']] = psutil.Process(pid=proc['pid']).as_dict(
                        attrs=cached_attrs, ad_value=None
                    )
                except (psutil.NoSuchProcess, SystemError, TypeError) as e:
                    # SystemError: see psutil issue #3024
                    # TypeError: psutil.Process(pid) for a process that is going away
                    # raises it from _psplatform.Process(pid) -> __init__ -> _init
                    logger.debug(f'Could not read cached stats for {proc["pid"]}: {e}')
            # Add cached value to current stat
            try:
                proc.update(self.processlist_cache[proc['pid']])
            except KeyError:
                pass
        else:
            # Save values to cache
            try:
                self.processlist_cache[proc['pid']] = {cached: proc[cached] for cached in cached_attrs}
            except KeyError:
                pass

        return proc

    def update(self):
        """Update the processes stats."""
        # Init new processes stats
        processlist = []

        # Do not process if disable tag is set
        if self.disable_tag:
            return processlist

        # Time since last update (for disk_io rate computation)
        time_since_update = getTimeSinceLastUpdate('process_disk')

        # Grab standard stats
        #####################
        sorted_attrs = self.get_sorted_attrs()

        # The following attributes are cached and only retrieve every self.cache_timeout seconds
        # Warning: 'name' can not be cached because it is used for filtering
        cached_attrs = self.get_cached_attrs()

        is_cached, sorted_attrs = self.maybe_add_cached_attrs(sorted_attrs, cached_attrs)

        # Remove attributes set by the user in the config file (see #1524)
        sorted_attrs = [i for i in sorted_attrs if i not in self.disable_stats]

        # Build the process list
        processlist = self.build_process_list(sorted_attrs)

        # Update the processcount (on the raw status strings: the metadata
        # pass below truncates 'status' to its first letter for display)
        self.update_processcount(processlist)

        # Loop over the processes to materialize the fields a sort key can
        # point at, BEFORE sorting. `io_counters` is still a psutil namedtuple
        # here — indexes 2/3 are read/write *counts*, not the previous-cycle
        # byte totals the sort lambda subtracts — and `cpu_times` a pcputimes
        # namedtuple with no .get(), which made the sort raise and silently
        # fall back to cpu_percent order (issue #3830). The cached attrs
        # (username, cmdline) only exist on each proc after this pass as well.
        for proc in processlist:
            # Meta data
            ###########
            proc = self.get_pid_time_and_status(time_since_update, proc)

            # Process IO
            proc = self.get_io_counters(proc)

            # Manage cached information
            proc = self.maybe_add_cached_stats(is_cached, cached_attrs, proc)

            # cpu_times reaches the sort (and consumers) as a dict, the shape
            # update_list produces with namedtuple_to_dict
            cpu_times = proc.get('cpu_times')
            if hasattr(cpu_times, '_asdict'):
                proc['cpu_times'] = cpu_times._asdict()

        # Sort the processes list by the current sort_key
        # This is needed so that cursor_position matches the displayed order (see issue #3400)
        processlist = sort_stats(processlist, sorted_by=self.sort_key, reverse=self.sort_reverse)

        # Loop over processes and add extended stats for the selected process
        # Whether the pinned process was still running this cycle. Without it,
        # a process that exits leaves `extended_process` holding its last
        # values forever -- nothing below ever runs again for a pid that is no
        # longer in the list, so every consumer keeps rendering a frozen block
        # for a process that no longer exists.
        extended_seen = False

        for position, proc in enumerate(processlist):
            # Extended stats
            ################

            # Get the selected process when the 'e' key is pressed.
            # Only on a new selection: replacing it on every cycle would wipe
            # the min/max/mean accumulators, leaving Min == Max == Mean.
            if (self.is_selected_extended_process(position) or self.is_extended_pid(proc.get('pid'))) and (
                self.extended_process is None or self.extended_process['pid'] != proc['pid']
            ):
                self.extended_process = proc

            # Grab extended stats only for the selected process (see issue #2225)
            if self.extended_process is not None and proc['pid'] == self.extended_process['pid']:
                proc.update(self.set_extended_stats(proc))
                self.extended_process = namedtuple_to_dict(proc)
                extended_seen = True

        # The pinned process is gone. Forget it, rather than leave the TUI and
        # the WebUI showing its last numbers under a `extended_stats: True`
        # that is no longer true. The PIN goes with the accumulator: a pin on
        # a dead pid can never come back, and leaving it set would keep the
        # TUI's cursor frozen on a block it no longer draws.
        if self.extended_process is not None and not extended_seen:
            self.extended_process = None
            self.extended_pid = None

        # Remove non running process from the cache (avoid issue #2976)
        self.remove_non_running_procs(processlist)

        # Filter and transform process export list
        self.processlist_export = self.update_export_list(processlist)

        # Filter and transform process list
        self.processlist_full = processlist
        filter_id = self.process_filter_id  # Before: the user can change the filter meanwhile
        processlist = self.update_list(processlist)

        # Compute the maximum value for keys in self._max_values_list: CPU, MEM
        # Useful to highlight the processes with maximum values
        self.compute_max_value(processlist)

        # Update the stats
        self.processlist = processlist
        self.processlist_filter_id = filter_id

        return self.processlist

    def compute_max_value(self, processlist):
        for k in [i for i in self._max_values_list if i not in self.disable_stats]:
            values_list = [i[k] for i in processlist if i[k] is not None]
            if values_list:
                self.set_max_values(k, max(values_list))

    def remove_non_running_procs(self, processlist):
        pids_running = {p['pid'] for p in processlist}
        for pid in [pid for pid in self.processlist_cache if pid not in pids_running]:
            self.processlist_cache.pop(pid, None)
        for pid in [pid for pid in self.fixed_stats if pid not in pids_running]:
            self.fixed_stats.pop(pid, None)
        # Same for the IO counters kept for the rate computation: without it,
        # io_old grows by one entry per pid ever seen (a slow leak on hosts
        # that spawn many short-lived processes).
        for pid in [pid for pid in self.io_old if pid not in pids_running]:
            self.io_old.pop(pid, None)

    def update_list(self, processlist):
        """Return the process list after filtering and transformation (namedtuple to dict)."""
        if self._filter_focus.filter is not None and self._filter_focus.filter != []:
            ret = list(filter(lambda p: self._filter_focus.is_filtered(p), processlist))
            return list_of_namedtuple_to_list_of_dict(ret)
        if self._filter.filter is None:
            return list_of_namedtuple_to_list_of_dict(processlist)
        ret = list(filter(lambda p: self._filter.is_filtered(p), processlist))
        return list_of_namedtuple_to_list_of_dict(ret)

    def update_export_list(self, processlist):
        """Return the process export list after filtering and transformation (namedtuple to dict)."""
        if self._filter_export.filter == []:
            return []
        ret = list(filter(lambda p: self._filter_export.is_filtered(p), processlist))
        return list_of_namedtuple_to_list_of_dict(ret)

    def get_count(self):
        """Get the number of processes."""
        return self.processcount

    def get_list(self, sorted=False, as_programs=False):
        """Get the processlist (sorted or not).

        By default, return the list of threads. If as_programs is True, return the list of programs.
        """
        if sorted:
            self.processlist = sort_stats(self.processlist, sorted_by=self.sort_key, reverse=self.sort_reverse)
            # One branch of sort_stats() reorders the list in place, so a changed order does
            # not always mean a different object.
            self._programs_source = None
        if as_programs:
            return self._get_programs()
        return self.processlist

    def get_full_list(self):
        """Get all the processes, whatever the process filter and focus.

        For the consumers which watch the system (AMPs, alerts), not the displayed list.
        """
        return self.processlist_full

    def _get_programs(self):
        """Return the programs list, cached until the process list object is replaced.

        Callers ask for the programs far more often than update() rebuilds the process list, and walking
        every process each time is the bulk of the programlist refresh. Both update() and a re-sort replace
        the list object, which is the invalidation.
        """
        if self._programs_source is not self.processlist:
            self._programs = processes_to_programs(self.processlist)
            self._programs_source = self.processlist
        return self._programs

    def get_export(self):
        """Return the processlist for export."""
        return self.processlist_export

    def get_stats(self, pid):
        """Get stats for the given pid."""
        return dictlist_first_key_value(self.processlist, 'pid', pid)

    @property
    def sort_key(self):
        """Get the current sort key."""
        return self._sort_key

    def set_sort_key(self, key, auto=True):
        """Set the current sort key."""
        if key == 'auto':
            self.auto_sort = True
            self._sort_key = 'cpu_percent'
        else:
            self.auto_sort = auto
            self._sort_key = key

    def nice_decrease(self, pid):
        """Decrease nice level.

        On UNIX this is a number which usually goes from -20 to 20.
        The higher the nice value, the lower the priority of the process.

        Return True when the new level was applied, False when the OS refused
        it. The v4 curses UI ignores the return and reads the log; the v5 TUI
        tells the user on screen, which it cannot do if a refusal only ever
        becomes a log line.
        """
        p = psutil.Process(pid)
        try:
            p.nice(p.nice() - 1)
            logger.info(f'Set nice level of process {pid} to {p.nice()} (higher the priority)')
        except psutil.AccessDenied:
            logger.warning(f'Can not decrease (higher the priority) the nice level of process {pid} (access denied)')
            return False
        return True

    def nice_increase(self, pid):
        """Increase nice level.

        On UNIX this is a number which usually goes from -20 to 20.
        The higher the nice value, the lower the priority of the process.

        Return True when the new level was applied, False when the OS refused
        it (see ``nice_decrease``).
        """
        p = psutil.Process(pid)
        try:
            p.nice(p.nice() + 1)
            logger.info(f'Set nice level of process {pid} to {p.nice()} (lower the priority)')
        except psutil.AccessDenied:
            logger.warning(f'Can not increase (lower the priority) the nice level of process {pid} (access denied)')
            return False
        return True

    def kill(self, pid, timeout=3):
        """Kill process with pid"""
        assert pid != os.getpid(), "Glances can kill itself..."
        p = psutil.Process(pid)
        logger.debug(f'Send kill signal to process: {p}')
        p.kill()
        return p.wait(timeout)


def sort_by_these_keys(first, second, reverse=True, *, primary_key=None):
    secondary_key = _sort_lambda(second)

    def keys(process):
        value = primary_key(process) if primary_key else process.get(first)
        tie = secondary_key(process) if secondary_key else process.get(second)
        # Missing primary and secondary values come last in both ascending and descending
        # order without comparing missing entries against present values.
        return (value is None) != reverse, value, (tie is None) != reverse, tie

    return keys


# A row whose value is missing sorts as zero rather than raising. sort_stats catches the
# exception and falls back to cpu_percent for the *whole* list, so one such row silently
# reorders every other one while the header still reads TIME or IOR/IOW.
def _sort_io_counters(process, sorted_by='io_counters', sorted_by_secondary='memory_percent'):
    """Specific case for io_counters

    :return: Sum of io_r + io_w
    """
    counters = process.get(sorted_by) or []
    # [read_bytes, write_bytes, read_bytes_old, write_bytes_old, io_tag]
    read, write, read_old, write_old = (list(counters) + [0, 0, 0, 0])[:4]
    return read - read_old + write - write_old


def _sort_cpu_times(process, sorted_by='cpu_times', sorted_by_secondary='memory_percent'):
    """Specific case for cpu_times

    Patch for "Sorting by process time works not as expected #1321"
    By default PsUtil only takes user time into account
    see (https://github.com/giampaolo/psutil/issues/1339)
    The following implementation takes user and system time into account
    """
    times = process.get(sorted_by) or {}
    return times.get('user', 0) + times.get('system', 0)


def _sort_lambda(sorted_by='cpu_percent', sorted_by_secondary='memory_percent'):
    """Return a sort lambda function for the sorted_by key"""
    return {'io_counters': _sort_io_counters, 'cpu_times': _sort_cpu_times}.get(sorted_by, None)


def sort_stats(stats, sorted_by='cpu_percent', sorted_by_secondary='memory_percent', reverse=True):
    """Return the stats (dict) sorted by (sorted_by).

    A secondary sort key should be specified.

    Reverse the sort if reverse is True.
    """
    if sorted_by is None and sorted_by_secondary is None:
        # No need to sort...
        return stats

    # Check if a specific sort should be done
    sort_lambda = _sort_lambda(sorted_by=sorted_by, sorted_by_secondary=sorted_by_secondary)

    if sort_lambda is not None:
        # Specific sort
        try:
            key = sort_by_these_keys(sorted_by, sorted_by_secondary, reverse, primary_key=sort_lambda)
            stats = sorted(stats, key=key, reverse=reverse)
        except Exception as e:
            # If an error is detected, fallback to cpu_percent
            logger.debug(f'Error while sorting by {sorted_by}, fallback to cpu_percent ({e})')
            stats = sorted(stats, key=sort_by_these_keys('cpu_percent', sorted_by_secondary, reverse), reverse=reverse)
    else:
        # Standard sort
        try:
            stats = sorted(stats, key=sort_by_these_keys(sorted_by, sorted_by_secondary, reverse), reverse=reverse)
        except (KeyError, TypeError) as e:
            # Fallback to name
            logger.debug(f'Error while sorting by {sorted_by}, fallback to name ({e})')
            stats.sort(key=lambda process: process['name'] if process['name'] is not None else '~', reverse=False)

    return stats


glances_processes = GlancesProcesses()

# End of file processes.py
