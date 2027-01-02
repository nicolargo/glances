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


def test_filter_matches_arguments_of_processes_with_the_same_executable():
    worker = {'name': 'python3', 'cmdline': ['/usr/bin/python3', '-m', 'worker']}
    server = {'name': 'python3', 'cmdline': ['/usr/bin/python3', '-m', 'server']}
    for pattern in ('.*worker', 'cmdline:/usr/bin/python3 -m worker'):
        f = _filter(pattern)
        assert f.is_filtered(worker)
        assert not f.is_filtered(server)
    assert _filter('cmdline:/usr/bin/python3').is_filtered(worker)


def test_filter_handles_missing_command_arguments():
    assert not _filter('cmdline:.*worker').is_filtered({'cmdline': ['python3', None]})


def test_filter_list_matches_float_or_username():
    filters = GlancesFilterList()
    filters.filter = r'cpu_percent:12\.5,username:alice'
    assert filters.is_filtered({'cpu_percent': 12.5})
    assert filters.is_filtered({'username': 'alice'})
    assert not filters.is_filtered({'cpu_percent': 125})


def test_filter_keeps_a_regex_whose_colon_does_not_follow_a_field_name():
    server = {'name': 'python3', 'cmdline': ['/usr/bin/python3', '-m', 'http.server', '--bind', 'localhost:8080']}
    java = {'name': 'java', 'cmdline': ['java', '-jar', 'app.jar']}
    shell = {'name': 'bash', 'cmdline': ['bash']}
    processes = (server, java, shell)
    # A non-capturing group, an inline flag, a port: the colon is part of the regex.
    for pattern, expected in (
        ('(?:python|java).*', ['python3', 'java']),
        ('(?i:JAVA)', ['java']),
        ('.*localhost:8080', ['python3']),
        (r'.*:\d+', ['python3']),
    ):
        f = _filter(pattern)
        assert f.filter_key is None
        assert f.filter == pattern
        assert [p['name'] for p in processes if f.is_filtered(p)] == expected


def test_filter_reads_a_field_name_before_the_colon_as_the_key():
    f = _filter('cmdline:.*localhost:8080')
    assert f.filter_key == 'cmdline'
    assert f.filter == '.*localhost:8080'
    assert f.is_filtered({'cmdline': ['python3', '--bind', 'localhost:8080']})
    f = _filter('cpu_percent:(?:12|13)\\.5')
    assert f.filter_key == 'cpu_percent'
    assert f.is_filtered({'cpu_percent': 13.5})
