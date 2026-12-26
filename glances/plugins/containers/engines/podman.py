#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2022 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only

"""Podman Engine Monitoring unit for Glances' Containers plugin."""

from datetime import datetime
from typing import Any

import psutil

from glances.globals import nativestr, pretty_date, replace_special_chars, string_value_to_float
from glances.logger import logger
from glances.secure import secure_option
from glances.stats_streamer import ThreadedIterableStreamer

# Podman library (optional and Linux-only)
# https://pypi.org/project/podman/
try:
    from podman import PodmanClient
except Exception as e:
    disable_plugin_podman = True
    # Display debug message if import KeyError
    logger.warning(f"Error loading Podman deps Lib. Podman feature in the Containers plugin is disabled ({e})")
else:
    disable_plugin_podman = False


class PodmanContainerStatsFetcher:
    MANDATORY_FIELDS = ["CPU", "MemUsage", "MemLimit", "BlockInput", "BlockOutput"]

    def __init__(self, container):
        self._container = container

        # Full inspection to get limits (see issue #1152: List API doesn't include HostConfig)
        try:
            self._inspect_data = self._container.inspect()
        except Exception:
            self._inspect_data = {}

        # Only containers with a healthcheck get a fresh inspect on each refresh
        # (see health_status), so the others cost no extra API call.
        self._has_healthcheck = bool(
            self._inspect_data.get("Config", {}).get("Healthcheck") or self._inspect_data.get("State", {}).get("Health")
        )

        # Previous stats are stored in the self._old_computed_stats variable
        # We store time data to enable rate calculations to avoid complexity for consumers of the APIs exposed.
        self._old_computed_stats = {}

        self._start_streamer()

    def _start_streamer(self):
        # Threaded Streamer
        stats_iterable = self._container.stats(decode=True)
        self._streamer = ThreadedIterableStreamer(stats_iterable, initial_stream_value={})

    def stop(self):
        self._streamer.stop()

    def get_streamed_stats(self) -> dict[str, Any] | None:
        stats = self._streamer.stats
        if stats is None or stats.get("Error", False):
            logger.error(f"containers (Podman) Container({self._container.id}): Stats fetching failed")
            logger.debug(f"containers (Podman) Container({self._container.id}): ", stats)
            return None

        samples = stats.get("Stats")
        return samples[0] if samples else None

    def health_status(self) -> str | None:
        """Return the healthcheck status (starting, healthy or unhealthy), or None."""
        # The list API used to enumerate containers does not report health, and the
        # inspect done at start-up is a snapshot, so inspect again (health changes).
        if not self._has_healthcheck:
            return None
        try:
            return self._container.inspect()["State"]["Health"]["Status"] or None
        except Exception:
            return None

    @property
    def activity_stats(self) -> dict[str, Any]:
        """Activity Stats

        Each successive access of activity_stats will cause computation of activity_stats
        """
        computed_activity_stats = self._compute_activity_stats()
        self._old_computed_stats = computed_activity_stats
        if self._streamer.stopped():
            # The stream ends with the Podman service, but the container keeps its id
            self._start_streamer()
        return computed_activity_stats

    def _compute_activity_stats(self) -> dict[str, dict[str, Any]]:
        stats = {"cpu": {}, "memory": {}, "io": {}, "network": {}}
        api_stats = self.get_streamed_stats()

        if api_stats is None:
            return stats

        if any(field not in api_stats for field in self.MANDATORY_FIELDS) or (
            "Network" not in api_stats and any(k not in api_stats for k in ["NetInput", "NetOutput"])
        ):
            logger.error(f"containers (Podman) Container({self._container.id}): Missing mandatory fields")
            return stats

        try:
            stats["cpu"]["total"] = api_stats["CPU"]
            # CPU limit
            host_config = self._inspect_data.get('HostConfig') or {}
            nano_cpus = host_config.get('NanoCpus', 0)
            if nano_cpus > 0:
                stats['cpu']['limit'] = nano_cpus / 1e9
            else:
                cpu_quota = host_config.get('CpuQuota', 0)
                cpu_period = host_config.get('CpuPeriod', 0)
                if cpu_quota > 0 and cpu_period > 0:
                    stats['cpu']['limit'] = cpu_quota / cpu_period
                else:
                    # Fallback to the number of available cores
                    stats['cpu']['limit'] = float(psutil.cpu_count() or 1)

            stats["memory"]["usage"] = api_stats["MemUsage"]
            stats["memory"]["limit"] = api_stats["MemLimit"]

            sampled_at = api_stats.get("SystemNano")
            stats["io"] = self._compute_deltas(
                "io", sampled_at, ior=api_stats["BlockInput"], iow=api_stats["BlockOutput"]
            )

            if "Network" not in api_stats:
                # Podman 4 and older: one total for all the interfaces
                stats["network"] = self._compute_deltas(
                    "network", sampled_at, rx=api_stats["NetInput"], tx=api_stats["NetOutput"]
                )
            elif api_stats["Network"] is not None:
                # api_stats["Network"] can be None if the infra container of the pod is killed
                stats["network"] = self._compute_deltas(
                    "network",
                    sampled_at,
                    rx=sum(interface["RxBytes"] for interface in api_stats["Network"].values()),
                    tx=sum(interface["TxBytes"] for interface in api_stats["Network"].values()),
                )

        except ValueError as e:
            logger.error(
                f"containers (Podman) Container({self._container.id}): Non float stats values found",
                e,
            )

        return stats

    def _compute_deltas(self, name: str, sampled_at: int | None, **counters) -> dict[str, Any]:
        """Return the counters with their increase since the previous sample.

        Podman sends totals since the container start, in a new sample every 5 seconds.
        `sampled_at` is the time of the sample (in ns, Podman clock): until the next one,
        the last result is kept.
        """
        old = self._old_computed_stats.get(name)
        if old and old["sampled_at"] == sampled_at:
            return old

        stats = {"sampled_at": sampled_at}
        stats.update({f"cumulative_{key}": value for key, value in counters.items()})
        if old:
            stats["time_since_update"] = max(1, round((sampled_at - old["sampled_at"]) / 1e9))
            # The counters restart from 0 with the container
            stats.update({key: max(0, value - old[f"cumulative_{key}"]) for key, value in counters.items()})
        return stats


class PodmanPodStatsFetcher:
    def __init__(self, pod_manager):
        self._pod_manager = pod_manager

        self._start_streamer()

    def _start_streamer(self):
        # Threaded Streamer
        # Temporary patch to get podman monitor working
        stats_iterable = (self._pod_manager.stats(decode=True) for _ in iter(int, 1))
        # WARNING: Podman API doesn't specify the rate at which stats are sent, so we set it to 1 second
        # to avoid overloading the system with stats calculations. With a lot of pods, this can cause some
        # delay in stats display but it is better than overloading the system.
        self._streamer = ThreadedIterableStreamer(stats_iterable, initial_stream_value={}, sleep_duration=1)

    def _log_debug(self, msg, exception=None):
        logger.debug(f"containers (Podman): Pod Manager - {msg} ({exception})")
        logger.debug(self._streamer.stats)

    def stop(self):
        self._streamer.stop()

    @property
    def activity_stats(self):
        result_stats = {}
        container_stats = self._streamer.stats
        if self._streamer.stopped():
            # The stream ends when the Podman service can not be reached
            self._start_streamer()
        for stat in container_stats:
            io_stats = self._get_io_stats(stat)
            cpu_stats = self._get_cpu_stats(stat)
            memory_stats = self._get_memory_stats(stat)
            network_stats = self._get_network_stats(stat)

            computed_stats = {
                "name": stat["Name"],
                "cid": stat["CID"],
                "pod_id": stat["Pod"],
                "io": io_stats or {},
                "memory": memory_stats or {},
                "network": network_stats or {},
                "cpu": cpu_stats or {},
            }
            result_stats[stat["CID"]] = computed_stats

        return result_stats

    def _get_cpu_stats(self, stats: dict) -> dict | None:
        """Return the container CPU usage.

        Output: a dict {'total': 1.49}
        """
        if "CPU" not in stats:
            self._log_debug("Missing CPU usage fields")
            return None

        try:
            cpu_usage = string_value_to_float(stats["CPU"].rstrip("%"))
        except (AttributeError, KeyError, ValueError) as e:
            self._log_debug("Compute CPU usage failed", e)
            return None

        return {"total": cpu_usage}

    def _get_memory_stats(self, stats) -> dict | None:
        """Return the container MEMORY.

        Output: a dict {'usage': ..., 'limit': ...}
        """
        if "MemUsage" not in stats or "/" not in stats["MemUsage"]:
            self._log_debug("Missing MEM usage fields")
            return None

        memory_usage_str = stats["MemUsage"]
        usage_str, limit_str = memory_usage_str.split("/")

        try:
            usage = string_value_to_float(usage_str)
            limit = string_value_to_float(limit_str)
        except (KeyError, ValueError) as e:
            self._log_debug("Compute MEM usage failed", e)
            return None

        return {"usage": usage, "limit": limit, "inactive_file": 0}

    def _get_network_stats(self, stats) -> dict | None:
        """Return the container network usage using the Docker API (v1.0 or higher).

        Output: a dict {'time_since_update': 3000, 'rx': 10, 'tx': 65}.
        with:
            time_since_update: number of seconds elapsed between the latest grab
            rx: Number of bytes received
            tx: Number of bytes transmitted
        """
        if "NetIO" not in stats or "/" not in stats["NetIO"]:
            self._log_debug("Compute MEM usage failed")
            return None

        net_io_str = stats["NetIO"]
        rx_str, tx_str = net_io_str.split("/")

        try:
            rx = string_value_to_float(rx_str)
            tx = string_value_to_float(tx_str)
        except (KeyError, ValueError) as e:
            self._log_debug("Compute MEM usage failed", e)
            return None

        # Hardcode `time_since_update` to 1 as podman docs don't specify the rate calculation procedure
        return {"rx": rx, "tx": tx, "time_since_update": 1}

    def _get_io_stats(self, stats) -> dict | None:
        """Return the container IO usage using the Docker API (v1.0 or higher).

        Output: a dict {'time_since_update': 3000, 'ior': 10, 'iow': 65}.
        with:
            time_since_update: number of seconds elapsed between the latest grab
            ior: Number of bytes read
            iow: Number of bytes written
        """
        if "BlockIO" not in stats or "/" not in stats["BlockIO"]:
            self._log_debug("Missing BlockIO usage fields")
            return None

        block_io_str = stats["BlockIO"]
        ior_str, iow_str = block_io_str.split("/")

        try:
            ior = string_value_to_float(ior_str)
            iow = string_value_to_float(iow_str)
        except (KeyError, ValueError) as e:
            self._log_debug("Compute BlockIO usage failed", e)
            return None

        # Hardcode `time_since_update` to 1 as podman docs don't specify the rate calculation procedure
        return {"ior": ior, "iow": iow, "time_since_update": 1}


class PodmanEngineMonitor:
    """Glances' Containers Plugin's Podman Engine Monitoring unit"""

    ENGINE = "podman"
    CONTAINER_ACTIVE_STATUS = ["running", "healthy", "paused"]

    def __init__(self, url: str):
        self.disable = disable_plugin_podman
        if self.disable:
            raise Exception("Missing libs required to run PodmanEngineMonitor (Containers)")

        self.display_error = True

        self.client = None
        self.ext_name = "containers (Podman)"
        self.url = url
        self.engine_url = secure_option('url', self.url)
        self.pods_stats_fetcher = None
        self.container_stats_fetchers = {}

        # Issue #3559: cache the (immutable) image tags per container id to avoid
        # one inspect_image API call per container on every refresh.
        self.image_cache = {}

        self.connect()

    def connect(self):
        """Connect to Podman."""
        try:
            self.client = PodmanClient(base_url=self.url)
            # PodmanClient works lazily, so make a ping to determine if socket is open
            self.client.ping()
        except Exception as e:
            logger.debug(f"{self.ext_name} plugin - Can't connect to Podman ({e})")
            self.client = None
            self.disable = True

    def update_version(self):
        # Long and not useful anymore because the information is no more displayed in UIs
        # return self.client.version()
        return {}

    def stop(self) -> None:
        # Stop all streaming threads
        for t in self.container_stats_fetchers.values():
            t.stop()

        if self.pods_stats_fetcher:
            self.pods_stats_fetcher.stop()

    def update(self, all_tag) -> tuple[dict, list[dict[str, Any]]]:
        """Update Podman stats using the input method."""

        if not self.client or self.disable:
            return {}, []

        version_stats = self.update_version()

        # Update current containers list
        try:
            # Issue #1152: Podman module doesn't export details about stopped containers
            # The Containers/all key of the configuration file should be set to True
            containers = self.client.containers.list(all=all_tag)
            if not self.pods_stats_fetcher:
                self.pods_stats_fetcher = PodmanPodStatsFetcher(self.client.pods)
            self.display_error = True
        except Exception as e:
            if self.display_error:
                logger.error(f"{self.ext_name} plugin - Can't get containers list ({e})")
                self.display_error = False
            else:
                logger.debug(f"{self.ext_name} plugin - Can't get containers list ({e})")
            return version_stats, []

        # Start new thread for new container
        for container in containers:
            if container.id not in self.container_stats_fetchers:
                # StatsFetcher did not exist in the internal dict
                # Create it, add it to the internal dict
                logger.debug(f"{self.ext_name} plugin - Create thread for container {container.id[:12]}")
                self.container_stats_fetchers[container.id] = PodmanContainerStatsFetcher(container)

        # Stop threads for non-existing containers
        current_ids = {c.id for c in containers}
        absent_containers = set(self.container_stats_fetchers.keys()) - current_ids
        for container_id in absent_containers:
            # Stop the StatsFetcher
            logger.debug(f"{self.ext_name} plugin - Stop thread for old container {container_id[:12]}")
            self.container_stats_fetchers[container_id].stop()
            # Delete the StatsFetcher from the dict
            del self.container_stats_fetchers[container_id]

        # Drop image cache entries for non-existing containers (issue #3559)
        for container_id in set(self.image_cache) - current_ids:
            del self.image_cache[container_id]

        # Get stats for all containers
        container_stats = [self.generate_stats(container) for container in containers]

        pod_stats = self.pods_stats_fetcher.activity_stats
        for stats in container_stats:
            if stats["id"][:12] in pod_stats:
                stats["pod_name"] = pod_stats[stats["id"][:12]]["name"]
                stats["pod_id"] = pod_stats[stats["id"][:12]]["pod_id"]

        return version_stats, container_stats

    @property
    def key(self) -> str:
        """Return the key of the list."""
        return "name"

    def _get_image(self, container):
        """Return the container image tags, cached per container id (issue #3559).

        `container.image` performs an inspect_image API call. The image of a container
        is immutable for its lifetime, so the result is cached to avoid one synchronous
        API call per container on every refresh.
        """
        if container.id not in self.image_cache:
            try:
                # Access container.image only once (it triggers an inspect_image API call)
                tags = container.image.tags
            except Exception as e:
                # No image (pod infra container, see issue #3498, or podman run --rootfs) or
                # its tag was removed: use the name given by Podman, as podman ps does
                logger.debug(f"{self.ext_name} plugin - Can't get image for container {container.id[:12]} ({e})")
                tags = [container.attrs.get("Image", "")]
            self.image_cache[container.id] = ",".join(tags if tags else [])
        return self.image_cache[container.id]

    def generate_stats(self, container) -> dict[str, Any]:
        # Init the stats for the current container
        stats = {
            "key": self.key,
            "engine": self.ENGINE,
            "engine_url": self.engine_url,
            "name": nativestr(container.name),
            "id": container.id,
            "image": self._get_image(container),
            "status": container.attrs["State"],
            "created": container.attrs["Created"],
            "command": container.attrs.get("Command") or [],
            "io": {},
            "cpu": {},
            "memory": {},
            "network": {},
            "io_rx": None,
            "io_wx": None,
            "cpu_percent": None,
            "memory_percent": None,
            "network_rx": None,
            "network_tx": None,
            "ports": "",
            "uptime": None,
            "started_at": None,
        }

        stats_fetcher = self.container_stats_fetchers[container.id]
        activity_stats = stats_fetcher.activity_stats
        stats.update(activity_stats)

        # Show the healthcheck status in place of the run state, like the Docker
        # engine does. The run state is kept apart for the activity check below.
        state = container.attrs["State"]
        if state == "running":
            stats["status"] = stats_fetcher.health_status() or state

        # Additional fields
        stats["cpu_percent"] = stats["cpu"].get("total")
        stats["cpu_limit"] = stats["cpu"].get("limit")
        stats["memory_usage"] = stats["memory"].get("usage")
        if stats["memory"].get("cache") is not None:
            stats["memory_usage"] -= stats["memory"]["cache"]
        stats["memory_inactive_file"] = stats["memory"].get("inactive_file")
        stats["memory_limit"] = stats["memory"].get("limit")

        if all(k in stats["io"] for k in ("ior", "iow", "time_since_update")):
            stats["io_rx"] = stats["io"]["ior"] // stats["io"]["time_since_update"]
            stats["io_wx"] = stats["io"]["iow"] // stats["io"]["time_since_update"]

        if all(k in stats["network"] for k in ("rx", "tx", "time_since_update")):
            stats["network_rx"] = stats["network"]["rx"] // stats["network"]["time_since_update"]
            stats["network_tx"] = stats["network"]["tx"] // stats["network"]["time_since_update"]

        # Podman keeps StartedAt after the container stops, and gives the year 1
        # for a container never started: datetime can not always read it
        if state in self.CONTAINER_ACTIVE_STATUS:
            stats["uptime"] = pretty_date(datetime.fromtimestamp(container.attrs["StartedAt"]))
            stats["started_at"] = int(container.attrs["StartedAt"])

        # Manage special chars in command (see issue#2733)
        stats["command"] = replace_special_chars(" ".join(stats["command"]))

        # Manage ports (see issue#2054)
        if hasattr(container, "ports"):
            stats["ports"] = ",".join(
                [
                    (f'{container.ports[cp][0]["HostPort"]}->{cp}' if container.ports[cp] else f"{cp}")
                    for cp in container.ports
                ]
            )

        return stats


# End of file
