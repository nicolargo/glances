#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2024 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

from typing import Any, Protocol


def count_cpuset(cpuset: str | None) -> int:
    """Return the number of CPUs in a `--cpuset-cpus` value ("0-3", "0,2"), 0 when there is none."""
    cpus = set()
    try:
        for part in (cpuset or '').split(','):
            first, _, last = part.partition('-')
            cpus.update(range(int(first), int(last or first) + 1))
    except ValueError:
        # Not set, or not a list of CPUs
        return 0
    return len(cpus)


class ContainerEngineMonitor(Protocol):
    """Abstraction for any container engine monitor that needs to be supported by glances

    Each Monitor instance would be monitoring one instance of an engine. A system may contain multiple engine instances
    running parallely
    """

    def stop(self) -> None:
        raise NotImplementedError

    def update(self, all_tag) -> tuple[dict, list[dict[str, Any]]]:
        raise NotImplementedError
