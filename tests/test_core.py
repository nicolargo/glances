#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2022 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#
# Refactor by @ariel-anieli in 2024

"""Glances unit tests for the shared helpers (globals, filter, bars)."""

from datetime import datetime

import pytest

from glances.filter import GlancesFilter, GlancesFilterList
from glances.globals import (
    auto_unit,
    is_true,
    pretty_date,
    split_esc,
    string_value_to_float,
    subsample,
    time_series_subsample,
)
from glances.outputs.glances_bars import Bar


@pytest.mark.parametrize(
    'value, expected',
    [
        *((value, True) for value in ('true', 'True', '1', 'yes', 'on', ' on ', 1, 1.0, True)),
        *((value, False) for value in ('false', '0', 'no', 'off', '', 'once', '10', 0.0, 10.0, False, None)),
    ],
)
def test_is_true_accepts_every_documented_boolean(value, expected):
    assert is_true(value) is expected


@pytest.mark.parametrize('length, sampling', [(3, 4), (4, 4), (7, 4), (8, 4), (799, 4), (7999, 800)])
def test_subsample_returns_requested_number_of_points(length, sampling):
    data = list(range(1, length + 1))

    points = subsample(data, sampling)

    assert len(points) == min(length, sampling)


def test_subsample_avoids_empty_slices_at_graph_export_defaults():
    assert len(subsample(list(range(1200)), 800)) == 800


def test_subsample_includes_the_last_values_in_the_final_mean():
    points = subsample(list(range(1000)), 800)

    assert points[-1] == 998.5  # Mean of 998 and 999.


@pytest.mark.parametrize(
    'length, sampling, last_point',
    [
        (3, 4, (2, 2.0)),
        (8, 4, (6, 6.5)),
        (15, 10, (13, 13.5)),
        (1000, 800, (998, 998.5)),
        (1200, 800, (1198, 1198.5)),
        (8000, 800, (7990, 7994.5)),
    ],
)
def test_time_series_subsample_keeps_first_timestamp_and_averages_through_the_end(length, sampling, last_point):
    data = [(t, float(t)) for t in range(length)]

    points = time_series_subsample(data, sampling)

    assert len(points) == min(length, sampling)
    assert points[0][0] == 0
    assert points[-1] == last_point


@pytest.mark.parametrize(
    'text, expected',
    [('32kB', 32000.0), ('32 KB', 32000.0), ('15.5MB', 15500000.0), ('25.9', 25.9), ('12', 12)],
)
def test_string_value_to_float_parses_numbers_with_or_without_units(text, expected):
    assert string_value_to_float(text) == expected


def test_string_value_to_float_returns_none_for_missing_value():
    assert string_value_to_float('--') is None


def test_unqualified_filter_matches_process_names():
    process_filter = GlancesFilter()
    process_filter.filter = '.*python.*'

    assert process_filter.filter == '.*python.*'
    assert process_filter.filter_key is None
    assert process_filter.is_filtered({'name': 'python'})
    assert process_filter.is_filtered({'name': '/usr/bin/python -m glances'})
    assert not process_filter.is_filtered({'noname': 'python'})
    assert not process_filter.is_filtered({'name': 'snake'})


def test_qualified_filter_matches_only_the_named_field():
    process_filter = GlancesFilter()
    process_filter.filter = 'username:nicolargo'

    assert process_filter.filter == 'nicolargo'
    assert process_filter.filter_key == 'username'
    assert process_filter.is_filtered({'username': 'nicolargo'})
    assert not process_filter.is_filtered({'username': 'notme'})
    assert not process_filter.is_filtered({'notuser': 'nicolargo'})


@pytest.mark.parametrize(
    'key, pattern, match, mismatch',
    [
        ('cmdline', 'C:/Program Files/.*', 'C:/Program Files/app.exe', 'D:/Other/app.exe'),
        ('name', 'foo:bar', 'foo:bar', 'foo'),
        ('cmdline', r'C:\\Windows\\.*', r'C:\Windows\system32', r'D:\Windows\system32'),
    ],
)
def test_filter_preserves_colons_and_regex_escapes_after_the_field_name(key, pattern, match, mismatch):
    process_filter = GlancesFilter()

    process_filter.filter = f'{key}:{pattern}'

    assert process_filter.filter_key == key
    assert process_filter.filter == pattern
    assert process_filter.is_filtered({key: match})
    assert not process_filter.is_filtered({key: mismatch})


@pytest.mark.parametrize(
    'process, expected',
    [
        ({'name': 'python is in the place'}, True),
        ({'name': 'snake is in the place'}, False),
        ({'name': 'snake is in the place', 'username': 'nicolargo'}, True),
        ({'name': 'snake is in the place', 'username': 'notme'}, False),
    ],
)
def test_filter_list_matches_when_any_filter_matches(process, expected):
    filters = GlancesFilterList()
    filters.filter = '.*python.*,username:nicolargo'

    assert filters.is_filtered(process) is expected


def test_setting_filter_list_replaces_previous_filters():
    # Given a process filter from glances.conf
    filters = GlancesFilterList()
    filters.filter = '.*firefox.*'

    # When --process-focus overrides the configured filter
    filters.filter = '.*python.*'

    # Then only the new filter applies
    assert [f.filter for f in filters.filter] == ['.*python.*']
    assert filters.is_filtered({'name': 'python is in the place'})
    assert not filters.is_filtered({'name': 'firefox is in the place'})


@pytest.mark.parametrize(
    'reference, expected',
    [
        (datetime(2024, 1, 1, 12, 0), 'just now'),
        (datetime(2024, 1, 1, 11, 59), 'a min'),
        (datetime(2024, 1, 1, 11, 55), '5 mins'),
        (datetime(2024, 1, 1, 11, 0), 'an hour'),
        (datetime(2024, 1, 1), '12 hours'),
        (datetime(2023, 12, 20), 'a week'),
        (datetime(2023, 12, 5), '3 weeks'),
        (datetime(2023, 12, 1), 'a month'),
        (datetime(2023, 6, 1), '7 months'),
        (datetime(2023, 1, 1), 'an year'),
        (datetime(2020, 1, 1), '4 years'),
    ],
)
def test_pretty_date_describes_elapsed_time(reference, expected):
    assert pretty_date(reference, datetime(2024, 1, 1, 12, 0)) == expected


def test_pretty_date_accepts_a_timestamp():
    now = datetime(2024, 1, 1, 12, 0)
    assert pretty_date(now.timestamp(), now) == 'just now'


@pytest.mark.parametrize(
    'text, expected',
    [
        ('', []),
        ('\\', []),
        ('abcd', ['abcd']),
        ('abcd efg', ['abcd', 'efg']),
        ('abcd      \n\t\f efg', ['abcd', 'efg']),
        (r'abcd\ efg', ['abcd efg']),
    ],
)
def test_split_esc_splits_on_unescaped_whitespace_by_default(text, expected):
    assert split_esc(text) == expected


def test_split_esc_leading_whitespace_does_not_count_toward_maxsplit():
    assert split_esc('  abcd efg', maxsplit=1) == ['abcd', 'efg']


@pytest.mark.parametrize('text', ['abcd ', 'abcd  ', 'abcd   '])
def test_split_esc_trailing_whitespace_is_dropped_after_maxsplit(text):
    assert split_esc(text, maxsplit=1) == text.split(maxsplit=1) == ['abcd']


@pytest.mark.parametrize(
    'text, separator, expected',
    [
        ('', ':', ['']),
        ('abcd', ':', ['abcd']),
        ('abcd:efg', ':', ['abcd', 'efg']),
        (r'abcd\:efg', ':', ['abcd:efg']),
        ('abcd:efg:hijk', ':', ['abcd', 'efg', 'hijk']),
        (r'abcd\:efg:hijk', ':', ['abcd:efg', 'hijk']),
        ('ahellobhelloc', 'hello', ['a', 'b', 'c']),
        (r'a\hellobhelloc', 'hello', ['ahellob', 'c']),
        (r'ahe\llobhelloc', 'hello', ['ahellob', 'c']),
    ],
)
def test_split_esc_respects_escaped_separators(text, separator, expected):
    assert split_esc(text, separator) == expected


@pytest.mark.parametrize(
    'maxsplit, expected',
    [
        (0, [r'abcd\:efg:hijk\:lmnop:qrs']),
        (1, ['abcd:efg', r'hijk\:lmnop:qrs']),
        (10, ['abcd:efg', 'hijk:lmnop', 'qrs']),
    ],
)
def test_split_esc_leaves_remaining_escapes_intact_after_maxsplit(maxsplit, expected):
    assert split_esc(r'abcd\:efg:hijk\:lmnop:qrs', ':', maxsplit=maxsplit) == expected


@pytest.mark.parametrize('number, expected', [(1.1234, '1.12'), (1024, '1024'), (1025, '1K')])
def test_auto_unit_adds_a_suffix_only_above_1024(number, expected):
    assert auto_unit(number) == expected


@pytest.mark.parametrize(
    'number, expected, low_precision',
    [
        (613421788, '585M', '585M'),
        (5307033647, '4.94G', '4.9G'),
        (44968414685, '41.9G', '41.9G'),
        (838471403472, '781G', '781G'),
        (9683209690677, '8.81T', '8.8T'),
        (1073741824, '1024M', '1024M'),
        (1181116006, '1.10G', '1.1G'),
    ],
)
def test_auto_unit_formats_large_values_at_both_precisions(number, expected, low_precision):
    assert auto_unit(number) == expected
    assert auto_unit(number, low_precision=True) == low_precision


@pytest.mark.parametrize(
    'mebibytes, expected',
    [
        (9.9, '9.90M'),
        (9.99, '9.99M'),
        (9.991, '9.99M'),
        (9.994, '9.99M'),
        (9.995, '9.99M'),
        (9.996, '10.0M'),
        (9.999, '10.0M'),
        (10, '10.0M'),
        (99, '99.0M'),
        (99.9, '99.9M'),
        (99.91, '99.9M'),
        (99.94, '99.9M'),
        (99.95, '100M'),
        (99.96, '100M'),
        (99.99, '100M'),
        (100, '100M'),
    ],
)
def test_auto_unit_keeps_columns_aligned_when_rounding_changes_the_digit_count(mebibytes, expected):
    assert auto_unit(mebibytes * 2**20) == expected


@pytest.mark.parametrize(
    'number, expected',
    [(10 * 2**20 - 1, '10.0M'), (100 * 2**20 - 1, '100M'), (10 * 2**30 - 1, '10.0G'), (100 * 2**30 - 1, '100G')],
)
def test_auto_unit_rounds_up_one_byte_below_a_digit_boundary(number, expected):
    assert auto_unit(number) == expected


@pytest.mark.parametrize('percent, expected', [(-1, 0), (101, 101)])
def test_bar_clamps_only_the_lower_bound(percent, expected):
    bar = Bar(size=1)

    bar.percent = percent

    assert bar.percent == expected


@pytest.mark.parametrize(
    'percent, expected',
    [
        (0, ' ' * 46 + '0.0%'),
        (70, '|' * 31 + ' ' * 14 + '70.0%'),
        (100, '|' * 44 + '  100%'),
        (110, '|' * 44 + ' >100%'),
    ],
)
def test_bar_renders_a_fixed_width_including_percentages_over_100(percent, expected):
    bar = Bar(size=50)

    bar.percent = percent

    assert bar.get() == expected
