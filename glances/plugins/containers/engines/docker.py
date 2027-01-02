#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2024 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Docker Engine Monitoring unit for Glances' Containers plugin."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from glances.globals import nativestr, pretty_date, replace_special_chars
from glances.logger import logger
from glances.plugins.containers.engines import count_cpuset
from glances.secure import secure_option
from glances.stats_streamer import ThreadedIterableStreamer

# Docker-py library (optional and Linux-only)
# https://github.com/docker/docker-py
try:
    import docker
    import requests
    from dateutil import parser, tz
except Exception as e:
    disable_plugin_docker = True
    # Display debug message if import KeyError
    logger.warning(f"Error loading Docker deps Lib. Docker plugin is disabled ({e})")
else:
    disable_plugin_docker = False


# Issue #3559: number of containers inspected concurrently per update cycle.
# docker-py's default list() inspects each container sequentially (one synchronous
# API call per container). Kept under docker-py's default connection pool size to
# avoid "connection pool is full" warnings.
MAX_CONCURRENT_INSPECT = 6


class DockerStatsFetcher:
    MANDATORY_MEMORY_FIELDS = ['usage', 'limit']

    def __init__(self, container):
        self._container = container

        # Previous computes stats are stored in the self._old_computed_stats variable
        # We store time data to enable IoR/s & IoW/s calculations to avoid complexity for consumers of the APIs exposed.
        self._old_computed_stats = {}

        self._start_streamer()

    def _start_streamer(self):
        # Threaded Streamer
        stats_iterable = self._container.stats(decode=True)
        self._streamer = ThreadedIterableStreamer(stats_iterable, initial_stream_value={})

    def _log_debug(self, msg, exception=None):
        logger.debug(f"containers (Docker) ID: {self._container.id} - {msg} ({exception}) ")
        logger.debug(self._streamer.stats)

    def stop(self):
        self._streamer.stop()

    @property
    def activity_stats(self) -> dict[str, dict[str, Any]]:
        """Activity Stats

        Each successive access of activity_stats will cause computation of activity_stats
        """
        computed_activity_stats = self._compute_activity_stats()
        self._old_computed_stats = computed_activity_stats
        if self._streamer.stopped():
            # The stream ends with the Docker daemon, but the container keeps its id
            self._start_streamer()
        return computed_activity_stats

    def _compute_activity_stats(self) -> dict[str, dict[str, Any]]:
        with self._streamer.result_lock:
            io_stats = self._get_io_stats()
            cpu_stats = self._get_cpu_stats()
            memory_stats = self._get_memory_stats()
            network_stats = self._get_network_stats()

        return {
            "io": io_stats or {},
            "memory": memory_stats or {},
            "network": network_stats or {},
            "cpu": cpu_stats or {"total": 0.0},
        }

    def _compute_deltas(self, name: str, **counters) -> dict[str, Any]:
        """Return the counters with their increase since the previous sample.

        Docker sends totals since the container start, in a new sample every second or more.
        Until the next one, the last result is kept.
        """
        sampled_at = datetime.fromisoformat(self._streamer.stats['read']).timestamp()
        old = self._old_computed_stats.get(name)
        if old and old['sampled_at'] == sampled_at:
            return old

        stats = {'sampled_at': sampled_at}
        stats.update({f'cumulative_{key}': value for key, value in counters.items()})
        if old:
            stats['time_since_update'] = max(1, sampled_at - old['sampled_at'])
            # The counters restart from 0 with the container
            stats.update({key: max(0, value - old[f'cumulative_{key}']) for key, value in counters.items()})
        return stats

    def _get_cpu_stats(self) -> dict[str, float] | None:
        """Return the container CPU usage.

        Output: a dict {'total': 1.49, 'limit': 2.0}
        """
        stats = {'total': 0.0, 'limit': 0.0}

        try:
            cpu_stats = self._streamer.stats['cpu_stats']
            precpu_stats = self._streamer.stats['precpu_stats']
            cpu = {'system': cpu_stats['system_cpu_usage'], 'total': cpu_stats['cpu_usage']['total_usage']}
            precpu = {'system': precpu_stats['system_cpu_usage'], 'total': precpu_stats['cpu_usage']['total_usage']}

            # Issue #1857
            # If either precpu_stats.online_cpus or cpu_stats.online_cpus is nil
            # then for compatibility with older daemons the length of
            # the corresponding cpu_usage.percpu_usage array should be used.
            cpu['nb_core'] = cpu_stats.get('online_cpus') or len(cpu_stats['cpu_usage']['percpu_usage'] or [])
        except KeyError as e:
            self._log_debug("Can't grab CPU stats", e)
            return None

        try:
            # The counter restarts from 0 with the container
            cpu_delta = max(0, cpu['total'] - precpu['total'])
            system_cpu_delta = cpu['system'] - precpu['system']
            if system_cpu_delta <= 0:
                return None
            # CPU usage % = (cpu_delta / system_cpu_delta) * number_cpus * 100.0
            stats['total'] = (cpu_delta / system_cpu_delta) * cpu['nb_core'] * 100.0
        except TypeError as e:
            self._log_debug("Can't compute CPU usage", e)
            return None

        host_config = self._container.attrs.get('HostConfig', {})
        nano_cpus = host_config.get('NanoCpus', 0)
        if nano_cpus > 0:
            stats['limit'] = nano_cpus / 1e9
        else:
            cpu_quota = host_config.get('CpuQuota', 0)
            cpu_period = host_config.get('CpuPeriod', 100_000)
            if cpu_quota > 0 and cpu_period > 0:
                stats['limit'] = cpu_quota / cpu_period
            else:
                # The pinned CPUs (--cpuset-cpus), else all the CPUs of the host
                stats['limit'] = float(count_cpuset(host_config.get('CpusetCpus')) or cpu.get('nb_core', 0))

        # Return the stats
        return stats

    def _get_memory_stats(self) -> dict[str, float] | None:
        """Return the container MEMORY.

        Output: a dict {'usage': ..., 'limit': ..., 'inactive_file': ...}

        Note:the displayed memory usage is 'usage - inactive_file'
        """
        memory_stats = self._streamer.stats.get('memory_stats')

        # Checks for memory_stats & mandatory fields
        if not memory_stats or any(field not in memory_stats for field in self.MANDATORY_MEMORY_FIELDS):
            self._log_debug("Missing MEM usage fields")
            return None

        stats = {field: memory_stats[field] for field in self.MANDATORY_MEMORY_FIELDS}

        # Optional field stats: inactive_file
        if memory_stats.get('stats', {}).get('inactive_file') is not None:
            stats['inactive_file'] = memory_stats['stats']['inactive_file']

        # Return the stats
        return stats

    def _get_network_stats(self) -> dict[str, float] | None:
        """Return the container network usage using the Docker API (v1.0 or higher).

        Output: a dict {'time_since_update': 3000, 'rx': 10, 'tx': 65}.
        with:
            time_since_update: number of seconds elapsed between the two samples
            rx: Number of bytes received
            tx: Number of bytes transmitted
        """
        interfaces_stats = self._streamer.stats.get('networks') or {}

        # Checks for net_stats & mandatory fields
        # Note: a container can be attached to several networks (eth0, eth1...)
        # so all the interfaces should be aggregated (issue #3669)
        valid_interfaces = [
            interface_stats
            for interface_name, interface_stats in interfaces_stats.items()
            if interface_name != 'lo' and all(field in interface_stats for field in ['rx_bytes', 'tx_bytes'])
        ]
        if not valid_interfaces:
            self._log_debug("Missing Network usage fields")
            return None

        # Read the rx/tx stats (in bytes), summed over all the container interfaces
        return self._compute_deltas(
            'network',
            rx=sum(interface_stats['rx_bytes'] for interface_stats in valid_interfaces),
            tx=sum(interface_stats['tx_bytes'] for interface_stats in valid_interfaces),
        )

    def _get_io_stats(self) -> dict[str, float] | None:
        """Return the container IO usage using the Docker API (v1.0 or higher).

        Output: a dict {'time_since_update': 3000, 'ior': 10, 'iow': 65}.
        with:
            time_since_update: number of seconds elapsed between the two samples
            ior: Number of bytes read
            iow: Number of bytes written
        """
        io_service_bytes_recursive = self._streamer.stats.get('blkio_stats', {}).get('io_service_bytes_recursive')

        # Checks for net_stats
        if not io_service_bytes_recursive:
            self._log_debug("Missing blockIO usage fields")
            return None

        # Read the ior/iow stats (in bytes)
        try:
            # Read IOR and IOW value in the structure list of dict
            # Note: there is one read and one write entry per block device
            # so all the devices should be aggregated, as docker stats does
            cumulative_ior = sum(i['value'] for i in io_service_bytes_recursive if i['op'].lower() == 'read')
            cumulative_iow = sum(i['value'] for i in io_service_bytes_recursive if i['op'].lower() == 'write')
        except (TypeError, KeyError, AttributeError) as e:
            self._log_debug("Can't grab blockIO usage", e)  # stats do not have io information
            return None

        return self._compute_deltas('io', ior=cumulative_ior, iow=cumulative_iow)


class DockerEngineMonitor:
    """Glances' Containers Plugin's Docker Engine Monitoring unit"""

    ENGINE = "docker"
    CONTAINER_ACTIVE_STATUS = ['running', 'paused']

    def __init__(self, url: str | None = None):
        self.disable = disable_plugin_docker
        if self.disable:
            raise Exception("Missing libs required to run DockerEngineMonitor (Containers) ")

        self.display_error = True

        self.client = None
        self.ext_name = "containers (Docker)"
        self.url = url
        self.engine_url = secure_option('url', self.url)
        self.stats_fetchers = {}

        # Issue #3559: cache the (immutable) image tags per container id to avoid
        # one inspect_image API call per container on every refresh.
        self.image_cache = {}

        self.connect()

    def connect(self) -> None:
        """Connect to the Docker server."""
        # Init the Docker API Client
        try:
            # Do not use the timeout option (see issue #1878)
            self.client = docker.DockerClient(base_url=self.url) if self.url else docker.from_env()
        except Exception as e:
            logger.error(f"{self.ext_name} plugin - Can't connect to Docker ({e})")
            self.client = None

    def update_version(self):
        # Long and not useful anymore because the information is no more displayed in UIs
        # return self.client.version()
        return {}

    def stop(self) -> None:
        # Stop all streaming threads and release fetchers so a later update reopens them cleanly
        for t in self.stats_fetchers.values():
            t.stop()
        self.stats_fetchers.clear()

    def update(self, all_tag, no_stats=()) -> tuple[dict, list[dict]]:
        """Update Docker stats using the input method."""

        if not self.client or self.disable:
            return {}, []

        version_stats = self.update_version()

        # Update current containers list
        try:
            # Issue #1152: Docker module doesn't export details about stopped containers
            # The Containers/all key of the configuration file should be set to True
            # Issue #3559: docker-py's list() inspects each container sequentially (one
            # synchronous API call per container), which dominates the update time when
            # there are many containers. Use sparse=True to get the list in a single API
            # call, then inspect the containers concurrently (see _inspect_concurrently).
            containers = self.client.containers.list(all=all_tag, sparse=True)
            self.display_error = True
        except Exception as e:
            if self.display_error:
                logger.error(f"{self.ext_name} plugin - Can't get containers list ({e})")
                self.display_error = False
            else:
                logger.debug(f"{self.ext_name} plugin - Can't get containers list ({e})")
            return version_stats, []

        # Inspect the containers concurrently to populate their attributes (issue #3559)
        containers = self._inspect_concurrently(containers)

        # Exclude containers before opening their stats streams or starting threads.
        if no_stats:
            containers = [c for c in containers if not any(pattern.search(c.name) for pattern in no_stats)]

        # Start new thread for new container
        for container in containers:
            if container.id not in self.stats_fetchers:
                # StatsFetcher did not exist in the internal dict
                # Create it, add it to the internal dict
                logger.debug(f"{self.ext_name} plugin - Create thread for container {container.id[:12]}")
                self.stats_fetchers[container.id] = DockerStatsFetcher(container)

        # Stop threads for non-existing containers
        current_ids = {c.id for c in containers}
        absent_containers = set(self.stats_fetchers.keys()) - current_ids
        for container_id in absent_containers:
            # Stop the StatsFetcher
            logger.debug(f"{self.ext_name} plugin - Stop thread for old container {container_id[:12]}")
            self.stats_fetchers[container_id].stop()
            # Delete the StatsFetcher from the dict
            del self.stats_fetchers[container_id]

        # Drop image cache entries for non-existing containers (issue #3559)
        for container_id in set(self.image_cache) - current_ids:
            del self.image_cache[container_id]

        # Get stats for all containers
        container_stats = [self.generate_stats(container) for container in containers]
        return version_stats, container_stats

    def _inspect_concurrently(self, containers: list) -> list:
        """Inspect the given (sparse) containers concurrently and return the live ones.

        docker-py's `list()` inspects containers one at a time, i.e. O(N) synchronous
        API calls on the caller thread (issue #3559). `list(sparse=True)` returns
        summary-only objects in a single call; `reload()` performs the per-container
        inspect, which we parallelise here to keep the update time roughly independent
        of the number of containers. Containers removed between the list and the inspect
        are dropped.
        """
        if not containers:
            return []

        def reload_container(container):
            try:
                container.reload()
                return container
            except Exception as e:
                # Container removed between list and inspect, or inspect failed
                logger.debug(f"{self.ext_name} plugin - Can't inspect container {container.id[:12]} ({e})")
                return None

        max_workers = min(len(containers), MAX_CONCURRENT_INSPECT)
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            reloaded = executor.map(reload_container, containers)

        return [container for container in reloaded if container is not None]

    @property
    def key(self) -> str:
        """Return the key of the list."""
        return 'name'

    def _get_image(self, container):
        """Return the container image tags, cached per container id (issue #3559).

        `container.image` performs an inspect_image API call. The image of a container
        is immutable for its lifetime, so the result is cached to avoid one synchronous
        API call per container on every refresh.
        """
        if container.id in self.image_cache:
            return self.image_cache[container.id]

        try:
            # API fails on Unraid - See issue #2233
            # Access container.image only once (it triggers an inspect_image API call)
            tags = container.image.tags
            image = (','.join(tags if tags else []),)
        except (requests.exceptions.HTTPError, docker.errors.DockerException):
            # Container plugin crashes with docker.errors.NullResource on Podman pod infra containers issue #3498
            image = ''
        except requests.exceptions.RequestException as e:
            # Transient HTTP/socket errors (e.g. ReadTimeout, issue #3410): do not cache '' permanently
            ext_name = getattr(self, 'ext_name', 'containers (Docker)')
            logger.debug(f"{ext_name} plugin - Can't get image for container {container.id[:12]} ({e})")
            return ''

        self.image_cache[container.id] = image
        return image

    def generate_stats(self, container) -> dict[str, Any]:
        # Init the stats for the current container
        state = container.attrs['State']
        # Manage healthy status (see issue #3402)
        status = (state.get('Health') or state).get('Status', '')
        stats = {
            'key': self.key,
            'engine': self.ENGINE,
            'engine_url': self.engine_url,
            'name': nativestr(container.name),
            'id': container.id,
            'image': self._get_image(container),
            'status': status,
            'created': container.attrs['Created'],
            'command': [],
            'io': {},
            'cpu': {},
            'memory': {},
            'network': {},
            'io_rx': None,
            'io_wx': None,
            'cpu_percent': None,
            'memory_percent': None,
            'network_rx': None,
            'network_tx': None,
            'ports': '',
            'uptime': None,
            'started_at': None,
        }

        if container.attrs['Config'].get('Entrypoint', None):
            stats['command'].extend(container.attrs['Config'].get('Entrypoint', []))
        if container.attrs['Config'].get('Cmd', None):
            stats['command'].extend(container.attrs['Config'].get('Cmd', []))
        # Manage special chars in command (see issue#2733)
        stats['command'] = replace_special_chars(' '.join(stats['command'])) or None

        # The health status hides the container state: a running container can be
        # starting or unhealthy, and a stopped one is reported as unhealthy
        if state.get('Status', '') not in self.CONTAINER_ACTIVE_STATUS:
            return stats

        stats_fetcher = self.stats_fetchers[container.id]
        activity_stats = stats_fetcher.activity_stats
        stats.update(activity_stats)

        # Additional fields
        stats['cpu_percent'] = stats['cpu']['total']
        stats['cpu_limit'] = stats['cpu'].get('limit')
        stats['memory_usage'] = stats['memory'].get('usage')
        if stats['memory'].get('cache') is not None:
            stats['memory_usage'] -= stats['memory']['cache']
        stats['memory_inactive_file'] = stats['memory'].get('inactive_file')
        stats['memory_limit'] = stats['memory'].get('limit')

        if all(k in stats['io'] for k in ('ior', 'iow', 'time_since_update')):
            stats['io_rx'] = int(stats['io']['ior'] / stats['io']['time_since_update'])
            stats['io_wx'] = int(stats['io']['iow'] / stats['io']['time_since_update'])

        if all(k in stats['network'] for k in ('rx', 'tx', 'time_since_update')):
            stats['network_rx'] = int(stats['network']['rx'] / stats['network']['time_since_update'])
            stats['network_tx'] = int(stats['network']['tx'] / stats['network']['time_since_update'])

        started_at = container.attrs['State']['StartedAt']
        stats['uptime'] = pretty_date(parser.parse(started_at).astimezone(tz.tzlocal()).replace(tzinfo=None))
        stats['started_at'] = int(parser.parse(started_at).timestamp())

        # Manage ports (see issue#2054)
        if hasattr(container, 'ports'):
            stats['ports'] = ','.join(
                f'{host_port}->{cp}' if host_port else f'{cp}'
                for cp, bindings in container.ports.items()
                # One binding per host address: the same host port is often there for IPv4 and IPv6
                for host_port in dict.fromkeys(b['HostPort'] for b in bindings or [{'HostPort': None}])
            )

        return stats
