#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances process filter on numeric keys."""

from glances.filter import GlancesFilter, GlancesFilterList


def _filter(value):
    f = GlancesFilter()
    f.filter = value
    return f


def test_filter_matches_numeric_key():
    assert _filter('pid:1234').is_filtered({'pid': 1234})
    assert not _filter('pid:1234').is_filtered({'pid': 12345})
    assert _filter('nice:-?1[0-9]').is_filtered({'nice': -10})


def test_filter_none_value_is_not_matched():
    assert not _filter('username:.*').is_filtered({'username': None})


def test_filter_list_matches_float_or_username():
    filters = GlancesFilterList()
    filters.filter = r'cpu_percent:12\.5,username:alice'
    assert filters.is_filtered({'cpu_percent': 12.5})
    assert filters.is_filtered({'username': 'alice'})
    assert not filters.is_filtered({'cpu_percent': 125})
