#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""The stats streams are opened again after a restart of the container engine."""

from types import SimpleNamespace

import pytest

from glances.plugins.containers.engines import docker, podman

DOCKER_SAMPLES = [{'memory_stats': {'usage': usage, 'limit': 50}} for usage in (10, 20)]
PODMAN_COUNTERS = {'BlockInput': 0, 'BlockOutput': 0, 'NetInput': 0, 'NetOutput': 0}
PODMAN_SAMPLES = [{'Stats': [{'CPU': 1.5, 'MemUsage': usage, 'MemLimit': 50, **PODMAN_COUNTERS}]} for usage in (10, 20)]


def lost_connection(sample):
    yield sample
    raise ConnectionError


def closed_stream(sample):
    yield sample


def wait_for_the_end(fetcher):
    fetcher._streamer._thread.join(timeout=5)


@pytest.mark.parametrize('stream', [lost_connection, closed_stream])
@pytest.mark.parametrize(
    ('fetcher_class', 'samples'),
    [(docker.DockerStatsFetcher, DOCKER_SAMPLES), (podman.PodmanContainerStatsFetcher, PODMAN_SAMPLES)],
)
def test_an_ended_container_stream_is_opened_again(fetcher_class, samples, stream):
    streams = (stream(sample) for sample in samples)
    container = SimpleNamespace(
        id='deadbeef',
        attrs={},
        inspect=lambda: {'HostConfig': {}},
        stats=lambda decode: next(streams, iter(())),
    )
    fetcher = fetcher_class(container)
    wait_for_the_end(fetcher)
    assert fetcher.activity_stats['memory']['usage'] == 10

    wait_for_the_end(fetcher)
    assert fetcher.activity_stats['memory']['usage'] == 20


def test_the_podman_pods_are_read_again_after_an_error():
    def pod(name):
        return [{'Name': name, 'CID': 'deadbeef', 'Pod': 'cafe'}]

    answers = iter([pod('before'), ConnectionError(), pod('after'), ConnectionError()])

    def stats(decode):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    fetcher = podman.PodmanPodStatsFetcher(SimpleNamespace(stats=stats))
    wait_for_the_end(fetcher)
    assert fetcher.activity_stats['deadbeef']['name'] == 'before'

    wait_for_the_end(fetcher)
    assert fetcher.activity_stats['deadbeef']['name'] == 'after'
    fetcher.stop()
