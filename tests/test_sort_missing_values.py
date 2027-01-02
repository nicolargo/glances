"""Sorting must not be discarded because one row has nothing to sort on.

`sort_stats` wraps the specific sort helpers in a try/except and falls back to
`cpu_percent` for the whole list. So a single row whose `cpu_times` is `{}` or whose
`io_counters` is empty does not fail loudly — it silently reorders every other row while
the header still reads TIME or IOR/IOW.

Those empty values are expected, not corrupt: `glances/programs.py` builds a program with
`p['cpu_times'] or {}` and `list(p['io_counters'] or NO_IO_COUNTERS)`, and its own comment
says "some values can be None, e.g. macOS system processes".
"""

import pytest

from glances.processes import _sort_cpu_times, _sort_io_counters, sort_stats


def _row(name, cpu_times, io_counters, cpu_percent):
    return {
        'name': name,
        'cpu_times': cpu_times,
        'io_counters': io_counters,
        'cpu_percent': cpu_percent,
        'memory_percent': 1.0,
    }


def test_sort_cpu_times_reads_a_missing_value_as_zero():
    assert _sort_cpu_times({'cpu_times': {}}) == 0
    assert _sort_cpu_times({'cpu_times': None}) == 0
    assert _sort_cpu_times({}) == 0
    assert _sort_cpu_times({'cpu_times': {'user': 5.0, 'system': 1.0}}) == 6.0


def test_sort_io_counters_reads_a_missing_value_as_zero():
    assert _sort_io_counters({'io_counters': []}) == 0
    assert _sort_io_counters({'io_counters': None}) == 0
    assert _sort_io_counters({}) == 0
    # A tuple is what programs.NO_IO_COUNTERS is, and a short list must not raise either.
    assert _sort_io_counters({'io_counters': (900, 90, 100, 10, 1)}) == 880
    assert _sort_io_counters({'io_counters': [900, 90]}) == 990


def test_one_row_without_cpu_times_does_not_reorder_the_others():
    # 'idle' has no cpu_times and the highest cpu_percent, so a fallback to cpu_percent
    # puts it first — which is exactly what used to happen.
    rows = [
        _row('editor', {'user': 5.0, 'system': 1.0}, [0, 0, 0, 0, 0], 1.0),
        _row('idle', {}, [0, 0, 0, 0, 0], 99.0),
        _row('compiler', {'user': 50.0, 'system': 9.0}, [0, 0, 0, 0, 0], 2.0),
    ]

    ordered = sort_stats(rows, sorted_by='cpu_times', sorted_by_secondary='memory_percent')

    assert [row['name'] for row in ordered] == ['compiler', 'editor', 'idle']


def test_one_row_without_io_counters_does_not_reorder_the_others():
    rows = [
        _row('editor', {'user': 0.0, 'system': 0.0}, [900, 90, 100, 10, 1], 1.0),
        _row('idle', {'user': 0.0, 'system': 0.0}, [], 99.0),
        _row('compiler', {'user': 0.0, 'system': 0.0}, [9000, 900, 1000, 100, 1], 2.0),
    ]

    ordered = sort_stats(rows, sorted_by='io_counters', sorted_by_secondary='memory_percent')

    assert [row['name'] for row in ordered] == ['compiler', 'editor', 'idle']


def test_one_row_without_username_does_not_reorder_the_others():
    # 'zsh' has no username, which is what psutil gives when access is denied. A fallback
    # to name puts the users in the order root, daemon, alice.
    rows = [
        {'name': 'login', 'username': 'alice', 'memory_percent': 1.0},
        {'name': 'bash', 'username': 'root', 'memory_percent': 1.0},
        {'name': 'cron', 'username': 'daemon', 'memory_percent': 1.0},
        {'name': 'zsh', 'username': None, 'memory_percent': 1.0},
    ]

    ordered = sort_stats(rows, sorted_by='username', reverse=False)

    assert [row['username'] for row in ordered] == ['alice', 'daemon', 'root', None]


@pytest.mark.parametrize('primary', ['io_counters', 'cpu_times'])
@pytest.mark.parametrize('reverse, expected', [(True, [0, 3, 2, 1]), (False, [1, 2, 3, 0])])
def test_computed_process_sort_breaks_ties_on_the_requested_field(primary, reverse, expected):
    def row(pid, total):
        return {'pid': pid, 'io_counters': [total, 0, 0, 0, 1], 'cpu_times': {'user': total}}

    rows = [row(2, 1), row(1, 1), row(3, 1), row(0, 2)]
    ordered = sort_stats(rows, sorted_by=primary, sorted_by_secondary='pid', reverse=reverse)
    assert [r['pid'] for r in ordered] == expected


def test_computed_secondary_sort_uses_the_same_value_as_a_primary_sort():
    rows = [
        {'name': 'c', 'cpu_percent': 20, 'cpu_times': {'user': 2, 'system': 0}},
        {'name': 'a', 'cpu_percent': 10, 'cpu_times': {'user': 9, 'system': 0}},
        {'name': 'b', 'cpu_percent': 20, 'cpu_times': {'user': 1, 'system': 3}},
    ]
    ordered = sort_stats(rows, sorted_by='cpu_percent', sorted_by_secondary='cpu_times')
    assert [r['name'] for r in ordered] == ['b', 'c', 'a']


def test_ascending_sort_puts_missing_secondary_values_last():
    rows = [
        {'pid': 1, 'username': 'alice', 'memory_percent': None},
        {'pid': 2, 'username': 'alice', 'memory_percent': 1.0},
        {'pid': 3, 'username': 'alice', 'memory_percent': 2.0},
        {'pid': 4, 'username': 'alice'},
        {'pid': 5, 'username': 'bob', 'memory_percent': 0.0},
    ]

    ordered = sort_stats(rows, sorted_by='username', sorted_by_secondary='memory_percent', reverse=False)
    assert [r['pid'] for r in ordered] == [2, 3, 1, 4, 5]


def test_descending_sort_keeps_missing_secondary_values_last():
    rows = [
        {'pid': 1, 'username': 'alice', 'memory_percent': None},
        {'pid': 2, 'username': 'alice', 'memory_percent': 1.0},
        {'pid': 3, 'username': 'alice', 'memory_percent': 2.0},
        {'pid': 4, 'username': 'alice'},
        {'pid': 5, 'username': 'bob', 'memory_percent': 0.0},
    ]

    ordered = sort_stats(rows, sorted_by='username', sorted_by_secondary='memory_percent', reverse=True)
    assert [r['pid'] for r in ordered] == [5, 3, 2, 1, 4]


@pytest.mark.parametrize('reverse, expected', [(False, [2, 3, 1, 4]), (True, [3, 2, 1, 4])])
def test_missing_primary_and_secondary_values_both_rank_last(reverse, expected):
    rows = [
        {'pid': 1, 'username': None, 'memory_percent': None},
        {'pid': 2, 'username': None, 'memory_percent': 1.0},
        {'pid': 3, 'username': None, 'memory_percent': 2.0},
        {'pid': 4, 'username': None},
    ]

    ordered = sort_stats(rows, sorted_by='username', sorted_by_secondary='memory_percent', reverse=reverse)
    assert [r['pid'] for r in ordered] == expected


def test_specific_sort_ascending_puts_missing_secondary_values_last():
    rows = [
        {'pid': 1, 'cpu_times': {'user': 5.0, 'system': 0.0}, 'memory_percent': None},
        {'pid': 2, 'cpu_times': {'user': 5.0, 'system': 0.0}, 'memory_percent': 1.0},
        {'pid': 3, 'cpu_times': {'user': 5.0, 'system': 0.0}, 'memory_percent': 2.0},
        {'pid': 4, 'cpu_times': {'user': 5.0, 'system': 0.0}},
    ]

    ordered = sort_stats(rows, sorted_by='cpu_times', sorted_by_secondary='memory_percent', reverse=False)
    assert [r['pid'] for r in ordered] == [2, 3, 1, 4]


def test_specific_sort_fallback_preserves_ascending_missing_last(monkeypatch):
    def broken_sort_lambda(*args, **kwargs):
        raise ValueError('boom')

    monkeypatch.setattr(
        'glances.processes._sort_lambda',
        lambda sorted_by='cpu_percent', sorted_by_secondary='memory_percent': (
            broken_sort_lambda if sorted_by == 'cpu_times' else None
        ),
    )
    rows = [
        {'pid': 1, 'cpu_percent': None, 'memory_percent': 1.0},
        {'pid': 2, 'cpu_percent': 1.0, 'memory_percent': None},
        {'pid': 3, 'cpu_percent': 1.0, 'memory_percent': 2.0},
        {'pid': 4, 'cpu_percent': 2.0, 'memory_percent': 0.5},
    ]

    ordered = sort_stats(rows, sorted_by='cpu_times', sorted_by_secondary='memory_percent', reverse=False)
    assert [r['pid'] for r in ordered] == [3, 2, 4, 1]
