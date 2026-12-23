#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 security helpers — password hashing + JWT.

Two primitives, both kept algorithmically equivalent to v4 (CVE-2026-32596
"Carry forward"):

- ``hash_password(plain)`` / ``verify_password(plain, stored)`` — PBKDF2-SHA256,
  stored as ``pbkdf2_sha256$<iterations>$<salt>$<hex>`` (600 000 iterations,
  ``dklen=32``). The format of v5, ``<salt>$<hex>`` (100 000 iterations,
  ``dklen=128``), is still read: with ``dklen`` four times SHA-256's output
  the server did four times the work of an attacker checking one candidate
  (security audit 2026-10-17, B-3). Salt is a UUID4 hex (matching v4
  ``glances/password.py``).
- ``JWTHandler`` — HS256 JWT minting and verification, with ``sub`` / ``exp``
  / ``iat`` / ``iss`` claims. Same algorithm and claim shape as v4
  ``glances/jwt_utils.py``.
- ``KnownCredentials`` — the ``Authorization`` values already proven good,
  which the rate limiter lets through and the auth middleware does not
  re-check with PBKDF2.
- ``decode_basic(header)`` / ``check_basic(...)`` — the one Basic decoder
  (UTF-8) and the one credential check. The check always runs PBKDF2, so the
  answer takes as long for a wrong user name as for a wrong password
  (security audit 2026-10-17, B-1 / W-3).
- ``check_login(header, ...)`` — both of them behind ``KnownCredentials``,
  shared by the auth middleware and ``/api/5/token``. Raises ``LoginBusy``
  when too many checks are already pending.

The v4 modules are intentionally not imported — v5 keeps a clean boundary.
Stored password hashes are *not* byte-compatible across v4 ↔ v5 because v4
applied an extra ``pbkdf2(..., salt='')`` pre-hash. v5 drops that pre-hash;
migrating users must regenerate the stored hash via the v5 CLI (Phase 1.7).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import anyio

# `anyio` and `jwt` are imported where they are used: both come with the
# `[web]` extra only, and `glances.main` imports this module for
# `hash_password` in every mode, standalone TUI included.

logger = logging.getLogger(__name__)

# ----------------------------------------------------- password hashing

_PBKDF2_HASH = "sha256"
_PBKDF2_PREFIX = "pbkdf2_sha256"
_PBKDF2_ITERATIONS = 600_000
_PBKDF2_DKLEN = 32
# The format of 5.0.0b1, `<salt>$<hex>`: still read, no longer written.
_LEGACY_ITERATIONS = 100_000
_LEGACY_DKLEN = 128


def hash_password(plaintext: str, *, salt: str | None = None) -> str:
    """Return ``pbkdf2_sha256$<iterations>$<salt>$<hex>`` for ``plaintext``.

    The salt is a UUID4 hex string when not supplied. Use this function once
    to produce the value placed into ``[outputs] password=`` in
    ``glances.conf``. The plaintext itself is never stored.
    """
    if salt is None:
        salt = uuid.uuid4().hex
    digest = hashlib.pbkdf2_hmac(
        _PBKDF2_HASH,
        plaintext.encode("utf-8"),
        salt.encode("utf-8"),
        _PBKDF2_ITERATIONS,
        dklen=_PBKDF2_DKLEN,
    ).hex()
    return f"{_PBKDF2_PREFIX}${_PBKDF2_ITERATIONS}${salt}${digest}"


def _parse_stored(stored: str) -> tuple[str, int, int, bytes] | None:
    """``(salt, iterations, dklen, digest)`` of a stored hash, ``None`` when malformed.

    Both formats: ``pbkdf2_sha256$<iterations>$<salt>$<hex>`` and the ``<salt>$<hex>``.
    """
    fields = stored.split("$") if stored else []
    if len(fields) == 2:
        salt, expected = fields
        iterations, dklen = _LEGACY_ITERATIONS, _LEGACY_DKLEN
    elif len(fields) == 4 and fields[0] == _PBKDF2_PREFIX and fields[1].isdecimal() and int(fields[1]) > 0:
        _, iterations, salt, expected = fields
        iterations, dklen = int(iterations), _PBKDF2_DKLEN
    else:
        return None
    if not salt or not expected:
        return None
    try:
        return salt, iterations, dklen, bytes.fromhex(expected)
    except ValueError:  # not hex (a non-ASCII value included): never compared
        return None


def is_password_hash(stored: str) -> bool:
    """Whether ``stored`` is a hash `verify_password` can check at all."""
    return _parse_stored(stored) is not None


def verify_password(plaintext: str, stored: str) -> bool:
    """Constant-time comparison of ``plaintext`` against a stored hash (both formats).

    Returns ``False`` on any structural problem (missing separator, invalid
    salt, a digest that is not hex) rather than raising — callers should not
    branch on the failure mode, only on the boolean result (security audit
    2026-10-17, I-4: a non-ASCII stored value used to raise in
    ``compare_digest``, a 500 on every login).
    """
    parsed = _parse_stored(stored)
    if parsed is None:
        return False
    salt, iterations, dklen, expected = parsed
    candidate = hashlib.pbkdf2_hmac(
        _PBKDF2_HASH, plaintext.encode("utf-8"), salt.encode("utf-8"), iterations, dklen=dklen
    )
    return hmac.compare_digest(candidate, expected)


# PBKDF2 is ~50-250 ms of CPU per check. Two at a time, process-wide: a flood
# of unseen Basic headers (one per address, past the failed-login limiter)
# can no longer fill the thread pool and the host's cores (security audit
# 2026-10-17, A1 / W-2). Good credentials are checked once, then remembered
# (`KnownCredentials`), so this never queues the users already logged in.
# Created on first use, then shared by every caller: the cap stays process-wide.
_VERIFY_LIMITER: anyio.CapacityLimiter | None = None

# Checks accepted at once, the two running included. The failed-login limiter
# counts per address, so guesses from many addresses would otherwise wait here
# without bound: each one held its request in memory, even after its client had
# gone, and a new login waited behind all of them. Ten is what one address may
# have in flight by default (`auth_fail_per_minute`), and keeps the wait under
# the 3 s timeout of a `glances -c` client while a check takes less than 0.6 s.
_MAX_PENDING_CHECKS = 10
_pending_checks = 0


class LoginBusy(Exception):
    """Too many password checks are pending: this one was not run, try again later."""


async def verify_password_in_thread(plaintext: str, stored: str) -> bool:
    """`verify_password` off the event loop, at most two checks at a time.

    Raises `LoginBusy` when `_MAX_PENDING_CHECKS` are already running or waiting.
    """
    import anyio

    global _VERIFY_LIMITER, _pending_checks
    # Counted here, with no await before the increment: the limiter's own
    # `tasks_waiting` misses the tasks that have not reached it yet.
    if _pending_checks >= _MAX_PENDING_CHECKS:
        raise LoginBusy
    _pending_checks += 1
    try:
        if _VERIFY_LIMITER is None:
            _VERIFY_LIMITER = anyio.CapacityLimiter(2)
        return await anyio.to_thread.run_sync(verify_password, plaintext, stored, limiter=_VERIFY_LIMITER)
    finally:
        _pending_checks -= 1


# ----------------------------------------------------- HTTP Basic


def decode_basic(header_value: str) -> tuple[str, str] | None:
    """``(user, password)`` of a ``Basic <base64>`` Authorization value, else ``None``.

    Decoded as UTF-8: FastAPI's ``HTTPBasic`` decodes ASCII only, so a
    non-ASCII password that the WebUI accepted was refused by
    ``/api/5/token``, hence by ``glances -c`` (security audit 2026-10-17, W-3).
    """
    if not header_value.startswith("Basic "):
        return None
    try:
        raw = base64.b64decode(header_value[len("Basic ") :].strip(), validate=True).decode("utf-8", errors="strict")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    if ":" not in raw:
        return None
    user, _, password = raw.partition(":")
    return user, password


async def check_basic(user: str, password: str, username: str, password_hash: str) -> bool:
    """Whether ``user`` / ``password`` are the configured credentials.

    PBKDF2 runs whatever the user name is, and the two results are combined
    without a short-circuit: a wrong user name used to answer in a
    millisecond and a wrong password in a quarter of a second, which told an
    attacker which half was right (security audit 2026-10-17, B-1).
    """
    # Bytes: compare_digest raises TypeError on a non-ASCII str.
    ok_user = hmac.compare_digest(user.encode(), username.encode())
    ok_password = await verify_password_in_thread(password, password_hash)
    return ok_user & ok_password


# ----------------------------------------------------- JWT bearer tokens

_JWT_ALG = "HS256"
_JWT_ISSUER = "glances"
_DEFAULT_EXPIRE_MINUTES = 60
# A configured key shorter than this, or the example shipped in glances.conf,
# is refused: anyone could mint a token (security audit 2026-10-17, A2).
_MIN_SECRET_BYTES = 32
_EXAMPLE_SECRET = "your-secure-secret-key-here"
_MAX_EXPIRE_MINUTES = 24 * 60


class JWTHandler:
    """Mint and verify HS256 JWTs for the Glances REST API.

    Mirrors v4 ``glances/jwt_utils.py``: same algorithm, same claim shape, so
    a JWT minted by a v4 server is decodable by a v5 server sharing the
    secret (and vice versa).

    A missing ``secret_key`` triggers generation of a per-process random key.
    Tokens minted against an ephemeral secret survive only until restart —
    a startup INFO is logged so operators know to set ``[outputs]
    jwt_secret_key`` in long-running deployments.
    """

    def __init__(
        self,
        secret_key: str | None = None,
        expire_minutes: int = _DEFAULT_EXPIRE_MINUTES,
        username: str | None = None,
    ) -> None:
        if secret_key and (secret_key == _EXAMPLE_SECRET or len(secret_key.encode()) < _MIN_SECRET_BYTES):
            logger.warning(
                "[outputs] jwt_secret_key is the example value or shorter than %d bytes: ignored, "
                "using an ephemeral key (tokens become invalid on every restart)",
                _MIN_SECRET_BYTES,
            )
            secret_key = None
        self._secret_was_generated = not secret_key
        self._secret_key = secret_key or secrets.token_urlsafe(32)
        expire_minutes = int(expire_minutes)
        if expire_minutes > _MAX_EXPIRE_MINUTES:
            logger.warning("[outputs] jwt_expire_minutes=%d capped to %d", expire_minutes, _MAX_EXPIRE_MINUTES)
            expire_minutes = _MAX_EXPIRE_MINUTES
        self._expire_minutes = expire_minutes
        # When set, a token is only valid for this user (the one who can mint them).
        self._username = username

    @property
    def expire_minutes(self) -> int:
        return self._expire_minutes

    @property
    def secret_was_generated(self) -> bool:
        return self._secret_was_generated

    def create_access_token(self, username: str) -> str:
        import jwt

        now = datetime.now(UTC)
        payload = {
            "sub": username,
            "exp": now + timedelta(minutes=self._expire_minutes),
            "iat": now,
            "iss": _JWT_ISSUER,
        }
        return jwt.encode(payload, self._secret_key, algorithm=_JWT_ALG)

    def verify_token(self, token: str) -> str | None:
        """Return the ``sub`` claim if ``token`` is valid, else ``None``."""
        import jwt

        if not token:
            return None
        try:
            payload = jwt.decode(
                token,
                self._secret_key,
                algorithms=[_JWT_ALG],
                issuer=_JWT_ISSUER,
                options={"require": ["exp", "iat"]},
            )
        except jwt.PyJWTError:
            return None
        sub = payload.get("sub")
        if not isinstance(sub, str):
            return None
        if self._username is not None and not hmac.compare_digest(sub.encode(), self._username.encode()):
            return None
        return sub


# ----------------------------------------------------- known credentials

# Basic headers remembered at most. One password gives one good header per
# username spelling, so a handful is plenty; the bound only caps memory.
_MAX_KNOWN_BASIC = 64


class KnownCredentials:
    """The ``Authorization`` values already proven good (security audit 2026-10-04, M3).

    The failed-login limiter runs before authentication, so on its own it
    refuses the right password too while an address is locked out, and every
    client behind one proxy or NAT shares that address. With this, a request
    whose credentials are known good spends no try and is never refused:

    - a Bearer token is known good when it verifies (an HMAC, no PBKDF2);
    - a Basic header is known good once it has passed PBKDF2. Only an HMAC of
      it, under a key drawn per process, is kept, so the plain password never
      stays in memory; the set is lost on restart, as is the config it was
      checked against.

    A request with credentials never seen before still spends a try.
    """

    def __init__(self, jwt_handler: JWTHandler) -> None:
        self._jwt_handler = jwt_handler
        self._key = secrets.token_bytes(32)
        self._basic: dict[bytes, None] = {}

    def is_known(self, authorization: str) -> bool:
        if authorization.startswith("Bearer "):
            return self._jwt_handler.verify_token(authorization[len("Bearer ") :].strip()) is not None
        return self._digest(authorization) in self._basic

    def remember(self, authorization: str) -> None:
        """Record a Basic header that has just passed the password check."""
        self._basic[self._digest(authorization)] = None
        if len(self._basic) > _MAX_KNOWN_BASIC:
            del self._basic[next(iter(self._basic))]

    def _digest(self, authorization: str) -> bytes:
        return hmac.new(self._key, authorization.encode(), hashlib.sha256).digest()


async def check_login(authorization: str, known: KnownCredentials, username: str, password_hash: str) -> bool:
    """Whether a ``Basic`` header holds the configured credentials.

    One proven good before needs no second PBKDF2, so a client that renews
    its token never waits behind the guesses of others. Any other scheme is
    refused, a valid Bearer token included: it must not buy a new token.

    Raises `LoginBusy` when too many checks are pending.
    """
    credentials = decode_basic(authorization)
    if credentials is None:
        return False
    if known.is_known(authorization):
        return True
    if not await check_basic(*credentials, username, password_hash):
        return False
    known.remember(authorization)
    return True
