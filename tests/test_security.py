#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — unit tests for the security helpers (PBKDF2 + JWT).

Test stack: pytest + pytest-asyncio (auto mode). See architecture decisions §9.

Coverage:
- hash_password / verify_password round-trip
- distinct salts on every call (random salt by default)
- explicit salt override (deterministic for tests)
- malformed stored values rejected (empty, missing $, empty parts)
- timing-safe comparison uses hmac.compare_digest (smoke test)
- JWTHandler mint / verify round-trip
- JWTHandler with explicit secret vs generated
- JWTHandler verify rejects: malformed, wrong secret, wrong issuer, expired,
  missing `sub`, missing token
- JWTHandler.expire_minutes is honoured
"""

from __future__ import annotations

import asyncio
import time

import jwt
import pytest

from glances import security
from glances.security import JWTHandler, KnownCredentials, hash_password, verify_password

# -------------------------------------------------------- password


def test_hash_password_round_trip():
    stored = hash_password("hunter2")
    assert verify_password("hunter2", stored) is True
    assert verify_password("hunter3", stored) is False


def test_hash_password_random_salt_per_call():
    a = hash_password("hunter2")
    b = hash_password("hunter2")
    assert a != b
    # Both still verify against the same plaintext.
    assert verify_password("hunter2", a)
    assert verify_password("hunter2", b)


def test_hash_password_explicit_salt_is_deterministic():
    a = hash_password("hunter2", salt="deadbeef")
    b = hash_password("hunter2", salt="deadbeef")
    assert a == b
    assert a.startswith("pbkdf2_sha256$600000$deadbeef$")


def test_verify_password_rejects_malformed_stored():
    assert verify_password("x", "") is False
    assert verify_password("x", "no-dollar-here") is False
    assert verify_password("x", "$onlyhash") is False
    assert verify_password("x", "salt$") is False


def test_verify_password_empty_plaintext_does_not_crash():
    stored = hash_password("not-empty")
    assert verify_password("", stored) is False


def test_hash_password_format_names_the_algorithm_and_the_iterations():
    """B-3: `pbkdf2_sha256$<iterations>$<salt>$<hex>`, a 32-byte key (SHA-256's
    size: a longer one made the server do several PBKDF2 passes per check)."""
    stored = hash_password("any", salt="abc123")
    algorithm, iterations, salt, digest = stored.split("$")
    assert (algorithm, iterations, salt) == ("pbkdf2_sha256", "600000", "abc123")
    assert len(digest) == 64
    int(digest, 16)  # raises if not hex
    assert verify_password("any", stored) and not verify_password("other", stored)


def test_verify_password_still_reads_the_hash_format_of_5_0_0b1():
    """`<salt>$<hex>`, 100 000 iterations, dklen=128: what an operator pasted
    into glances.conf before the format changed."""
    import hashlib

    legacy = "abc123$" + hashlib.pbkdf2_hmac("sha256", b"hunter2", b"abc123", 100_000, dklen=128).hex()
    assert verify_password("hunter2", legacy) is True
    assert verify_password("hunter3", legacy) is False
    assert security.is_password_hash(legacy)


def test_verify_password_refuses_a_new_format_value_that_is_off():
    good = hash_password("hunter2", salt="abc123")
    digest = good.rsplit("$", 1)[1]
    for bad in (
        f"pbkdf2_sha512$600000$abc123${digest}",
        f"pbkdf2_sha256$0$abc123${digest}",
        f"pbkdf2_sha256$many$abc123${digest}",
        f"pbkdf2_sha256$600000$${digest}",
        "pbkdf2_sha256$600000$abc123$",
        f"pbkdf2_sha256$600000$abc123${digest}$extra",
    ):
        assert security.is_password_hash(bad) is False, bad
        assert verify_password("hunter2", bad) is False, bad


# -------------------------------------------------------- JWT


def test_jwt_round_trip():
    handler = JWTHandler(secret_key="test-secret")
    token = handler.create_access_token("alice")
    assert handler.verify_token(token) == "alice"


def test_jwt_rejects_wrong_secret():
    h1 = JWTHandler(secret_key="secret-a")
    h2 = JWTHandler(secret_key="secret-b")
    token = h1.create_access_token("alice")
    assert h2.verify_token(token) is None


def test_jwt_rejects_malformed_token():
    handler = JWTHandler(secret_key="x")
    assert handler.verify_token("not.a.token") is None
    assert handler.verify_token("") is None


def test_jwt_rejects_wrong_issuer():
    handler = JWTHandler(secret_key="x")
    # Mint a token outside the helper, with a foreign issuer.
    foreign = jwt.encode(
        {"sub": "alice", "iss": "not-glances", "exp": int(time.time()) + 60},
        "x",
        algorithm="HS256",
    )
    assert handler.verify_token(foreign) is None


def test_jwt_rejects_expired_token():
    handler = JWTHandler(secret_key="x", expire_minutes=60)
    # Bypass the helper to mint an already-expired token.
    expired = jwt.encode(
        {"sub": "alice", "iss": "glances", "exp": int(time.time()) - 1, "iat": int(time.time()) - 60},
        "x",
        algorithm="HS256",
    )
    assert handler.verify_token(expired) is None


def test_jwt_rejects_missing_sub():
    handler = JWTHandler(secret_key="x")
    no_sub = jwt.encode(
        {"iss": "glances", "exp": int(time.time()) + 60, "iat": int(time.time())},
        "x",
        algorithm="HS256",
    )
    assert handler.verify_token(no_sub) is None


def test_jwt_generated_secret_marker():
    h = JWTHandler()
    assert h.secret_was_generated is True
    # The handler is still functional with the generated secret.
    token = h.create_access_token("bob")
    assert h.verify_token(token) == "bob"


def test_jwt_explicit_secret_marker():
    h = JWTHandler(secret_key="explicit-secret-of-thirty-two-bytes!")
    assert h.secret_was_generated is False


def test_jwt_expire_minutes_honored():
    secret = "x" * 32
    h = JWTHandler(secret_key=secret, expire_minutes=42)
    assert h.expire_minutes == 42
    token = h.create_access_token("alice")
    payload = jwt.decode(token, secret, algorithms=["HS256"], issuer="glances")
    delta_seconds = payload["exp"] - payload["iat"]
    # 42 minutes = 2520 seconds, allow a small skew.
    assert 2510 <= delta_seconds <= 2530


# ----------------------------------------------------- known credentials


def test_known_credentials_remember_a_basic_header():
    known = KnownCredentials(JWTHandler(secret_key="s" * 32))
    assert not known.is_known("Basic Z2xhbmNlczpodW50ZXIy")
    known.remember("Basic Z2xhbmNlczpodW50ZXIy")
    assert known.is_known("Basic Z2xhbmNlczpodW50ZXIy")
    assert not known.is_known("Basic Z2xhbmNlczpndWVzcw==")


def test_known_credentials_keep_no_plain_header():
    known = KnownCredentials(JWTHandler(secret_key="s" * 32))
    known.remember("Basic Z2xhbmNlczpodW50ZXIy")
    assert "Z2xhbmNlczpodW50ZXIy" not in repr(known.__dict__)


def test_known_credentials_check_a_bearer_token_each_time():
    """A token is not remembered: it stops being known when it expires."""
    handler = JWTHandler(secret_key="s" * 32, expire_minutes=-1)
    known = KnownCredentials(handler)
    assert not known.is_known("Bearer " + handler.create_access_token("glances"))
    fresh = JWTHandler(secret_key="s" * 32).create_access_token("glances")
    assert known.is_known("Bearer " + fresh)


def test_known_credentials_stay_bounded(monkeypatch):
    monkeypatch.setattr(security, "_MAX_KNOWN_BASIC", 2)
    known = KnownCredentials(JWTHandler(secret_key="s" * 32))
    for i in range(5):
        known.remember(f"Basic {i}")
    assert len(known._basic) == 2
    assert known.is_known("Basic 4") and not known.is_known("Basic 0")


# ------------------------------------------------- security audit 2026-10-17


def test_jwt_refuses_the_example_key_and_short_keys(caplog):
    """A2: the example of glances.conf, once uncommented, let anyone mint tokens."""
    for bad in ("your-secure-secret-key-here", "short", "x" * 31):
        handler = JWTHandler(secret_key=bad)
        assert handler.secret_was_generated
        token = handler.create_access_token("glances")
        assert jwt.decode(token, bad, algorithms=["HS256"], options={"verify_signature": False})
        with pytest.raises(jwt.PyJWTError):
            jwt.decode(token, bad, algorithms=["HS256"], issuer="glances")
    assert "jwt_secret_key is the example value or shorter than 32 bytes" in caplog.text
    assert not JWTHandler(secret_key="x" * 32).secret_was_generated


def test_jwt_requires_exp_and_iat_and_the_configured_user():
    secret = "s" * 32
    handler = JWTHandler(secret_key=secret, username="glances")
    forged = jwt.encode({"sub": "glances", "iss": "glances"}, secret, algorithm="HS256")
    assert handler.verify_token(forged) is None, "no exp, no iat"
    other = JWTHandler(secret_key=secret, username="root").create_access_token("root")
    assert handler.verify_token(other) is None, "another user's token"
    assert handler.verify_token(handler.create_access_token("glances")) == "glances"


def test_jwt_expiry_is_capped_to_one_day(caplog):
    assert JWTHandler(secret_key="s" * 32, expire_minutes=100_000).expire_minutes == 1440
    assert "capped to 1440" in caplog.text


async def test_password_checks_run_at_most_two_at_a_time(monkeypatch):
    """A1 / W-2: PBKDF2 per unseen Basic header could fill the thread pool and the cores."""
    import threading

    running, peak, lock = [0], [0], threading.Lock()

    def slow(plaintext, stored):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return False

    monkeypatch.setattr(security, "verify_password", slow)
    results = await asyncio.gather(*[security.verify_password_in_thread("p", "h") for _ in range(6)])
    assert results == [False] * 6
    assert peak[0] == 2


async def test_password_checks_waiting_for_a_slot_are_bounded(monkeypatch):
    """GHSA-r8cv-8799-x5hw: two checks ran at a time, but any number could wait,
    each holding its request in memory and delaying the next login."""
    checked = []
    monkeypatch.setattr(security, "verify_password", lambda p, h: checked.append(p) or True)
    limit = security._MAX_PENDING_CHECKS
    results = await asyncio.gather(
        *[security.verify_password_in_thread(str(n), "h") for n in range(limit + 5)], return_exceptions=True
    )
    assert results[:limit] == [True] * limit
    assert [type(r) for r in results[limit:]] == [security.PasswordCheckBusy] * 5
    assert len(checked) == limit, "a refused check never reaches PBKDF2"
    assert await security.verify_password_in_thread("later", "h") is True, "the places are free again"


async def test_a_failed_or_cancelled_password_check_frees_its_place(monkeypatch):
    def broken(plaintext, stored):
        time.sleep(0.05)
        raise RuntimeError("boom")

    monkeypatch.setattr(security, "verify_password", broken)
    with pytest.raises(RuntimeError):
        await security.verify_password_in_thread("p", "h")
    tasks = [asyncio.create_task(security.verify_password_in_thread("p", "h")) for _ in range(6)]
    await asyncio.sleep(0.01)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert security._pending_checks == 0


def test_verify_password_refuses_a_stored_value_that_is_not_hex():
    """I-4: a non-ASCII (or non-hex) stored value raised in compare_digest, a 500 on every login."""
    assert verify_password("x", "abcd$café") is False
    assert verify_password("x", "abcd$nothex") is False
    assert security.is_password_hash("abcd$café") is False
    assert security.is_password_hash(hash_password("x"))


def test_decode_basic_is_utf8_and_refuses_garbage():
    import base64

    assert security.decode_basic("Basic " + base64.b64encode("glances:pässwörd".encode()).decode()) == (
        "glances",
        "pässwörd",
    )
    assert security.decode_basic("Basic " + base64.b64encode(b"a:b:c").decode()) == ("a", "b:c")
    assert security.decode_basic("Basic !!!notb64!!!") is None
    assert security.decode_basic("Basic " + base64.b64encode(b"nocolon").decode()) is None
    assert security.decode_basic("Basic " + base64.b64encode(b"\xff:x").decode()) is None, "not UTF-8"
    assert security.decode_basic("Bearer abc") is None
    assert security.decode_basic("") is None


async def test_check_basic_runs_pbkdf2_whatever_the_user_name(monkeypatch):
    """B-1: a wrong user name used to answer in a millisecond, a wrong password
    in a quarter of a second — the user name was an oracle. Structural check:
    both branches reach `verify_password` exactly once."""
    calls = []
    real = security.verify_password

    def counting(plaintext, stored):
        calls.append(plaintext)
        return real(plaintext, stored)

    monkeypatch.setattr(security, "verify_password", counting)
    stored = hash_password("hunter2")
    assert await security.check_basic("nobody", "hunter2", "glances", stored) is False
    assert await security.check_basic("glances", "guess", "glances", stored) is False
    assert await security.check_basic("glances", "hunter2", "glances", stored) is True
    assert calls == ["hunter2", "guess", "hunter2"]
    assert await security.check_basic("glancés", "hunter2", "glances", stored) is False, "non-ASCII user: no TypeError"
