"""Tests for the Nginx AMP when its status page is unavailable."""

from argparse import Namespace

import pytest
import requests

import glances.amps.nginx as nginx_amp

STATUS_URL = 'http://user:secret@localhost/nginx_status'
STATUS = 'Active connections: 1 \nserver accepts handled requests\n 1 1 1 \nReading: 0 Writing: 1 Waiting: 0 \n'
UNAVAILABLE = 'Nginx status unavailable'


def make_response(status_code, text=''):
    response = requests.Response()
    response.status_code = status_code
    response._content = text.encode()
    return response


@pytest.fixture
def amp(monkeypatch):
    """An Nginx AMP which already shows the stats of a healthy status page."""
    monkeypatch.setattr(nginx_amp.requests, 'get', lambda *args, **kwargs: make_response(200, STATUS))
    amp = nginx_amp.Amp(name='nginx', args=Namespace())
    amp.configs = {'enable': 'true', 'refresh': '60', 'status_url': STATUS_URL}
    assert amp.update([]) == STATUS.rstrip()
    return amp


def test_an_http_error_replaces_the_last_stats(monkeypatch, amp):
    monkeypatch.setattr(nginx_amp.requests, 'get', lambda *args, **kwargs: make_response(500))

    assert amp.update([]) == UNAVAILABLE
    assert amp.result() == UNAVAILABLE


@pytest.mark.parametrize('error', [requests.ConnectionError, requests.Timeout])
def test_a_failed_request_replaces_the_last_stats(monkeypatch, amp, error):
    def fail(url, **kwargs):
        raise error(f'Can not reach {url}')

    monkeypatch.setattr(nginx_amp.requests, 'get', fail)

    # The result is public: it must not hold the URL, unlike the exception
    assert amp.update([]) == UNAVAILABLE
    assert amp.result() == UNAVAILABLE


def test_the_stats_come_back_with_the_status_page(monkeypatch, amp):
    healthy = nginx_amp.requests.get
    monkeypatch.setattr(nginx_amp.requests, 'get', lambda *args, **kwargs: make_response(500))
    amp.update([])

    monkeypatch.setattr(nginx_amp.requests, 'get', healthy)

    assert amp.update([]) == STATUS.rstrip()
