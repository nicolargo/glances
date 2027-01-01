#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — rate limiting (architecture §4.5).

Two limits, per client address:
- the general one, `[outputs] rate_limit_per_minute` / `rate_limit_burst`,
  off by default;
- failed authentication, `[outputs] auth_fail_per_minute` (10 by default):
  a request carrying credentials that ends in a 401 spends one token, and an
  address with none left gets 429 before its credentials are checked.
"""

from __future__ import annotations

import asyncio
import base64
import os
import threading

import pytest
from fastapi.testclient import TestClient

from glances import ratelimit, security
from glances.config import GlancesConfig
from glances.security import hash_password
from glances.stats_store import StatsStore
from glances.webserver import build_app

PASSWORD_HASH = hash_password("hunter2")


@pytest.fixture
def config_factory(tmp_path, monkeypatch):
    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "no-system.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for env_key in list(os.environ):
        if env_key.startswith("GLANCES_"):
            monkeypatch.delenv(env_key, raising=False)

    def make(**outputs) -> GlancesConfig:
        for key, value in outputs.items():
            monkeypatch.setenv(f"GLANCES_OUTPUTS__{key.upper()}", str(value))
        return GlancesConfig()

    return make


@pytest.fixture
def clock(monkeypatch):
    """A frozen monotonic clock the test moves by hand."""
    now = [1000.0]
    monkeypatch.setattr(ratelimit, "_now", lambda: now[0])
    return now


@pytest.fixture
def pbkdf2_calls(monkeypatch):
    """Count the password checks the auth middleware runs."""
    calls = []
    real = security.verify_password

    def counting(password, password_hash):
        calls.append(password)
        return real(password, password_hash)

    monkeypatch.setattr(security, "verify_password", counting)
    return calls


def _client(config, ip="192.0.2.1") -> TestClient:
    return TestClient(build_app(config=config, store=StatsStore()), client=(ip, 50000))


def _basic(user: str, password: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


# ----------------------------------------------------------- general limit


def test_the_general_limit_is_off_by_default(config_factory, clock):
    client = _client(config_factory())
    assert {client.get("/api/5/pluginslist").status_code for _ in range(200)} == {200}


def test_the_general_limit_answers_429_past_the_burst(config_factory, clock):
    client = _client(config_factory(rate_limit_per_minute=60, rate_limit_burst=3))
    assert [client.get("/api/5/pluginslist").status_code for _ in range(4)] == [200, 200, 200, 429]
    refused = client.get("/api/5/pluginslist")
    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == "1"
    assert refused.json() == {"detail": "Too many requests"}


def test_the_bucket_refills_at_the_configured_rate(config_factory, clock):
    client = _client(config_factory(rate_limit_per_minute=60, rate_limit_burst=1))
    assert client.get("/api/5/pluginslist").status_code == 200
    assert client.get("/api/5/pluginslist").status_code == 429
    clock[0] += 1.0  # 60 per minute: one token a second
    assert client.get("/api/5/pluginslist").status_code == 200


def test_a_zero_burst_means_one_minute_of_requests(config_factory, clock):
    client = _client(config_factory(rate_limit_per_minute=5))
    assert [client.get("/api/5/pluginslist").status_code for _ in range(6)] == [200] * 5 + [429]


def test_the_probes_are_never_limited(config_factory, clock):
    client = _client(config_factory(rate_limit_per_minute=60, rate_limit_burst=1))
    client.get("/api/5/pluginslist")
    assert {client.get(path).status_code for path in ["/status", "/healthz"] * 5} == {200}


def test_the_token_route_is_limited(config_factory, clock):
    client = _client(config_factory(password=PASSWORD_HASH, rate_limit_per_minute=60, rate_limit_burst=1))
    client.get("/status")
    client.post("/api/5/token", headers=_basic("glances", "hunter2"))
    assert client.post("/api/5/token", headers=_basic("glances", "hunter2")).status_code == 429


def test_each_address_has_its_own_bucket(config_factory, clock):
    config = config_factory(rate_limit_per_minute=60, rate_limit_burst=1)
    app = build_app(config=config, store=StatsStore())
    first = TestClient(app, client=("192.0.2.1", 50000))
    second = TestClient(app, client=("192.0.2.2", 50000))
    assert first.get("/api/5/pluginslist").status_code == 200
    assert first.get("/api/5/pluginslist").status_code == 429
    assert second.get("/api/5/pluginslist").status_code == 200


def test_an_ipv6_slash_64_shares_one_bucket(config_factory, clock):
    """One host owns a whole /64: rotating inside it must not reset the limit."""
    config = config_factory(rate_limit_per_minute=60, rate_limit_burst=1)
    app = build_app(config=config, store=StatsStore())
    assert TestClient(app, client=("2001:db8::1", 50000)).get("/api/5/pluginslist").status_code == 200
    assert TestClient(app, client=("2001:db8::2", 50000)).get("/api/5/pluginslist").status_code == 429
    assert TestClient(app, client=("2001:db8:0:1::1", 50000)).get("/api/5/pluginslist").status_code == 200


# --------------------------------------------------- failed authentication


def test_failed_logins_are_cut_off_before_the_password_check(config_factory, clock, pbkdf2_calls):
    client = _client(config_factory(password=PASSWORD_HASH))
    codes = [client.get("/api/5/pluginslist", headers=_basic("glances", "guess")).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]
    assert len(pbkdf2_calls) == 10, "the 11th guess must not reach PBKDF2"
    # Even the right password waits: the address is out of tries.
    assert client.get("/api/5/pluginslist", headers=_basic("glances", "hunter2")).status_code == 429


def test_failed_logins_on_the_token_route_count_too(config_factory, clock):
    client = _client(config_factory(password=PASSWORD_HASH, auth_fail_per_minute=2))
    codes = [client.post("/api/5/token", headers=_basic("glances", "guess")).status_code for _ in range(3)]
    assert codes == [401, 401, 429]


def test_a_request_without_credentials_is_not_a_failed_login(config_factory, clock):
    """A browser's first request carries no credentials and gets the 401 challenge."""
    client = _client(config_factory(password=PASSWORD_HASH, auth_fail_per_minute=2))
    assert {client.get("/api/5/pluginslist").status_code for _ in range(10)} == {401}
    assert client.get("/api/5/pluginslist", headers=_basic("glances", "hunter2")).status_code == 200


def test_successful_logins_spend_nothing(config_factory, clock):
    client = _client(config_factory(password=PASSWORD_HASH, auth_fail_per_minute=2))
    for _ in range(10):
        assert client.get("/api/5/pluginslist", headers=_basic("glances", "hunter2")).status_code == 200
    assert client.get("/api/5/pluginslist", headers=_basic("glances", "guess")).status_code == 401


def test_the_failed_login_tries_come_back(config_factory, clock):
    client = _client(config_factory(password=PASSWORD_HASH, auth_fail_per_minute=2))
    for _ in range(2):
        client.get("/api/5/pluginslist", headers=_basic("glances", "guess"))
    assert client.get("/api/5/pluginslist", headers=_basic("glances", "hunter2")).status_code == 429
    clock[0] += 30.0  # 2 per minute: one try back every 30 s
    assert client.get("/api/5/pluginslist", headers=_basic("glances", "hunter2")).status_code == 200


def test_the_failed_login_limit_can_be_turned_off(config_factory, clock):
    client = _client(config_factory(password=PASSWORD_HASH, auth_fail_per_minute=0))
    assert {client.get("/api/5/pluginslist", headers=_basic("glances", "guess")).status_code for _ in range(15)} == {
        401
    }


def test_another_address_is_not_locked_out(config_factory, clock):
    config = config_factory(password=PASSWORD_HASH, auth_fail_per_minute=1)
    app = build_app(config=config, store=StatsStore())
    attacker = TestClient(app, client=("192.0.2.66", 50000))
    for _ in range(3):
        attacker.get("/api/5/pluginslist", headers=_basic("glances", "guess"))
    user = TestClient(app, client=("192.0.2.1", 50000))
    assert user.get("/api/5/pluginslist", headers=_basic("glances", "hunter2")).status_code == 200


def test_a_user_already_logged_in_is_not_locked_out_by_a_neighbour(config_factory, clock, pbkdf2_calls):
    """Audit M3: behind one proxy or NAT, the attacker and the users share an address."""
    client = _client(config_factory(password=PASSWORD_HASH, auth_fail_per_minute=2))
    assert client.get("/api/5/pluginslist", headers=_basic("glances", "hunter2")).status_code == 200
    codes = [client.get("/api/5/pluginslist", headers=_basic("glances", "guess")).status_code for _ in range(4)]
    assert codes == [401, 401, 429, 429]
    assert client.get("/api/5/pluginslist", headers=_basic("glances", "hunter2")).status_code == 200
    assert pbkdf2_calls == ["hunter2", "guess", "guess"], "a known header is not checked twice"


def test_a_valid_token_is_never_locked_out(config_factory, clock):
    client = _client(config_factory(password=PASSWORD_HASH, auth_fail_per_minute=2))
    token = client.post("/api/5/token", headers=_basic("glances", "hunter2")).json()["access_token"]
    for _ in range(3):
        client.get("/api/5/pluginslist", headers=_basic("glances", "guess"))
    assert client.get("/api/5/pluginslist", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert client.get("/api/5/pluginslist", headers={"Authorization": "Bearer forged"}).status_code == 429


async def test_known_credentials_reserve_no_try(clock):
    """Many requests in flight with known credentials: none is refused."""
    started = []

    async def app(scope, receive, send):
        started.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    class AllKnown:
        def is_known(self, authorization):
            return True

    limiter = ratelimit.RateLimitMiddleware(
        app, per_minute=0, burst=0, auth_fail_per_minute=1, known_credentials=AllKnown()
    )
    scope = {
        "type": "http",
        "path": "/api/5/cpu",
        "client": ("192.0.2.1", 1),
        "headers": [(b"authorization", b"Basic eDp5")],
    }
    assert limiter._auth.take(ratelimit._client_key(scope)) == 0.0, "the only try is now taken"

    async def receive():
        return {"type": "http.request"}

    async def send(message):
        pass

    await limiter(scope, receive, send)
    assert started == ["/api/5/cpu"]


# ----------------------------------------------- guesses from many addresses

LOGIN_ROUTES = [("POST", "/api/5/token"), ("GET", "/api/5/pluginslist")]


@pytest.fixture
def held_checks(monkeypatch):
    """Password checks that last until the event is set."""
    release = threading.Event()
    monkeypatch.setattr(security, "verify_password", lambda password, _: release.wait(20) and password == "hunter2")
    yield release
    release.set()


async def _send(app, route, password, ip) -> tuple[int, dict[bytes, bytes]]:
    """One request on the test's own event loop, so that many can be in flight."""
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    authorization = _basic("glances", password)["Authorization"].encode()
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": route[0],
        "scheme": "http",
        "path": route[1],
        "query_string": b"",
        "headers": [(b"host", b"localhost"), (b"authorization", authorization)],
        "client": (ip, 50000),
        "server": ("localhost", 61208),
    }
    await app(scope, receive, send)
    return messages[0]["status"], dict(messages[0]["headers"])


def _flood(app, route, count) -> list[asyncio.Task]:
    return [asyncio.create_task(_send(app, route, f"guess{i}", f"198.51.100.{i}")) for i in range(count)]


@pytest.mark.parametrize("route", LOGIN_ROUTES)
async def test_guesses_from_many_addresses_do_not_pile_up(config_factory, clock, held_checks, route):
    """The failed-login limit is per address: guesses from many of them waited
    for PBKDF2 without bound, in memory and ahead of every new login."""
    app = build_app(config=config_factory(password=PASSWORD_HASH), store=StatsStore())
    limit = security._MAX_PENDING_CHECKS
    guesses = _flood(app, route, limit + 40)
    try:
        done, waiting = await asyncio.wait(guesses, timeout=2)
        assert (len(done), len(waiting)) == (40, limit)
        for status, headers in (task.result() for task in done):
            assert status == 503
            assert headers[b"retry-after"] == b"1"
    finally:
        held_checks.set()
        await asyncio.gather(*guesses)
    assert {task.result()[0] for task in waiting} == {401}
    assert (await _send(app, route, "hunter2", "192.0.2.1"))[0] == 200, "the places are given back"


@pytest.mark.parametrize("route", LOGIN_ROUTES)
async def test_a_login_refused_as_busy_spends_no_try(config_factory, clock, held_checks, route):
    config = config_factory(password=PASSWORD_HASH, auth_fail_per_minute=2)
    app = build_app(config=config, store=StatsStore())
    guesses = _flood(app, route, security._MAX_PENDING_CHECKS)
    try:
        await asyncio.sleep(0.2)
        tries = [asyncio.create_task(_send(app, route, "hunter2", "192.0.2.1")) for _ in range(2)]
        done, _ = await asyncio.wait(tries, timeout=2)
        assert [task.result()[0] for task in done] == [503, 503]
    finally:
        held_checks.set()
        await asyncio.gather(*guesses, *tries)
    assert (await _send(app, route, "hunter2", "192.0.2.1"))[0] == 200


async def test_a_known_client_renews_its_token_during_a_flood(config_factory, clock, held_checks):
    app = build_app(config=config_factory(password=PASSWORD_HASH), store=StatsStore())
    token = ("POST", "/api/5/token")
    held_checks.set()
    assert (await _send(app, token, "hunter2", "192.0.2.1"))[0] == 200
    held_checks.clear()
    guesses = _flood(app, token, security._MAX_PENDING_CHECKS + 40)
    try:
        await asyncio.sleep(0.2)
        renewed = await asyncio.wait_for(_send(app, token, "hunter2", "192.0.2.1"), timeout=2)
        assert renewed[0] == 200
    finally:
        held_checks.set()
        await asyncio.gather(*guesses)


def test_a_token_does_not_buy_another_token(config_factory, clock):
    client = _client(config_factory(password=PASSWORD_HASH))
    token = client.post("/api/5/token", headers=_basic("glances", "hunter2")).json()["access_token"]
    assert client.post("/api/5/token", headers={"Authorization": f"Bearer {token}"}).status_code == 401


# ------------------------------------------------------------------ table


async def test_concurrent_guesses_cannot_overspend(clock):
    """A try is reserved on the way in, so parallel guesses cannot all slip through."""
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["path"])
        await send({"type": "http.response.start", "status": 401, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    limiter = ratelimit.RateLimitMiddleware(app, per_minute=0, burst=0, auth_fail_per_minute=2)
    scope = {
        "type": "http",
        "path": "/api/5/cpu",
        "client": ("192.0.2.1", 1),
        "headers": [(b"authorization", b"Basic eDp5")],
    }
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request"}

    # Reserve two tries without letting either finish, then a third arrives.
    assert limiter._auth.take(ratelimit._client_key(scope)) == 0.0
    assert limiter._auth.take(ratelimit._client_key(scope)) == 0.0
    await limiter(scope, receive, send)
    assert sent[0]["status"] == 429
    assert seen == []


def test_the_table_stays_bounded(clock, monkeypatch):
    monkeypatch.setattr(ratelimit, "_MAX_CLIENTS", 3)
    buckets = ratelimit.Buckets(per_minute=60, capacity=1)
    for i in range(10):
        buckets.take(f"192.0.2.{i}")
    assert len(buckets) <= 3


def test_filling_the_table_does_not_free_a_locked_out_address(clock, monkeypatch):
    """Audit 2026-10-17, A1 / B-7: evicting the least recently seen entry handed it a full bucket."""
    monkeypatch.setattr(ratelimit, "_MAX_CLIENTS", 3)
    buckets = ratelimit.Buckets(per_minute=60, capacity=2)
    assert buckets.take("locked") == buckets.take("locked") == 0.0 and buckets.take("locked") > 0, "locked out"
    for i in range(10):
        buckets.take(f"192.0.2.{i}")
    assert len(buckets) <= 3
    assert buckets.wait("locked") > 0, "still locked out"


# ---------------------------------------------------------------- logging


def test_a_lockout_is_logged_once(config_factory, clock, caplog):
    """One WARNING when an address runs out of tries, naming it (for fail2ban)."""
    client = _client(config_factory(password=PASSWORD_HASH, auth_fail_per_minute=2), ip="192.0.2.66")
    with caplog.at_level("WARNING", logger="glances.ratelimit"):
        for _ in range(5):
            client.get("/api/5/pluginslist", headers=_basic("glances", "guess"))
    lockouts = [r.getMessage() for r in caplog.records if r.name == "glances.ratelimit"]
    assert lockouts == ["Too many failed authentications from 192.0.2.66: refused for 30 s"]


def test_failed_logins_short_of_the_limit_log_nothing(config_factory, clock, caplog):
    client = _client(config_factory(password=PASSWORD_HASH, auth_fail_per_minute=2))
    with caplog.at_level("WARNING", logger="glances.ratelimit"):
        client.get("/api/5/pluginslist", headers=_basic("glances", "guess"))
    assert not [r for r in caplog.records if r.name == "glances.ratelimit"]


# ------------------------------- password check queue (GHSA-r8cv-8799-x5hw)


@pytest.mark.parametrize(("method", "path"), [("POST", "/api/5/token"), ("GET", "/api/5/pluginslist")])
def test_a_full_password_queue_answers_503(method, path, config_factory, clock, pbkdf2_calls, monkeypatch):
    client = _client(config_factory(password=PASSWORD_HASH))
    monkeypatch.setattr(security, "_pending_checks", security._MAX_PENDING_CHECKS)
    # More than `auth_fail_per_minute`: nothing was checked, so no try is spent
    # and the right password is not locked out by the flood.
    for _ in range(12):
        refused = client.request(method, path, headers=_basic("glances", "hunter2"))
        assert refused.status_code == 503
        assert refused.headers["Retry-After"] == "1"
    assert pbkdf2_calls == []
    monkeypatch.setattr(security, "_pending_checks", 0)
    assert client.request(method, path, headers=_basic("glances", "hunter2")).status_code == 200


def test_known_credentials_are_served_while_the_password_queue_is_full(config_factory, clock, monkeypatch):
    client = _client(config_factory(password=PASSWORD_HASH))
    basic = _basic("glances", "hunter2")
    token = client.post("/api/5/token", headers=basic).json()["access_token"]
    assert client.get("/api/5/pluginslist", headers=basic).status_code == 200
    monkeypatch.setattr(security, "_pending_checks", security._MAX_PENDING_CHECKS)
    assert client.get("/api/5/pluginslist", headers=basic).status_code == 200
    assert client.get("/api/5/pluginslist", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert client.get("/status").status_code == 200
