#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — Cloud plugin (scalar).

Identifies the cloud instance the host runs on by querying the link-local
metadata service. Migrated from `glances/plugins/cloud/__init__.py`.

**One shot, then cached.** v4 spawns two daemon threads whose `run()`
docstring claims an infinite loop; the body has none — each walks its
metadata keys once and returns. Cloud metadata is static, so that is the
correct behaviour with a misleading implementation. Here the probe runs on
the first cycle and the result (success *or* failure) is cached for the
process lifetime.

**Blocking client, off the loop.** `requests` is the HTTP client already used
by every other v5 plugin that speaks HTTP (`ports`, `containers`, the `nginx`
AMP), so no new dependency is introduced. It blocks, and each provider requires
a few 3-second timeouts at most (one per request), so the cost is bounded
per provider; EC2 is only probed if OpenStack is silent. The probe runs inside `asyncio.to_thread` — the same
pattern as `ports`, `npu`, `mpp` and `irq`. Cost is paid once at startup,
never per cycle. See the design spec §4.1b for why `httpx` was rejected here.

**Security.** The endpoints are hard-coded link-local addresses and must
never become configurable: a config-controlled URL here is an SSRF
primitive. See the design spec §4.3.

**Default-disabled**: v4 ships `[cloud] disable=True`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, ClassVar, NamedTuple

from glances.plugins.plugin.base import GlancesPluginBase

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 3


class _Provider(NamedTuple):
    """One metadata service: its platform label, base URL and key map.

    `metadata` maps the published field name to the path appended to `url`;
    the response body becomes the field value.

    With `json_document`, `url` is one JSON document and `metadata` maps the
    published field name to its key there (`meta/role`: key `role` of `meta`).
    `fallback_urls` gives, for a key the document lacks, the URL to read instead.
    """

    platform: str
    url: str
    metadata: dict[str, str]
    # IMDSv2 session token endpoint (EC2 only).
    imdsv2_url: str | None = None
    json_document: bool = False
    fallback_urls: dict[str, str] = {}


# Order matters: vanilla OpenStack is probed first, EC2 only if it is silent
# (v4 `update()`: `stats = OPENSTACK.stats; if not stats: stats = EC2.stats`):
# OpenStack serves an EC2 compatible API too, so EC2 first would match both.
PROVIDERS: tuple[_Provider, ...] = (
    _Provider(
        platform="OpenStack",
        url="http://169.254.169.254/openstack/latest/meta_data.json",
        metadata={
            "id": "project_id",
            "name": "name",
            "type": "meta/role",
            "region": "availability_zone",
        },
        json_document=True,
        # `role` is set by the user, if at all. The name of the flavor is only
        # in the EC2 compatible API of OpenStack.
        fallback_urls={"type": "http://169.254.169.254/latest/meta-data/instance-type"},
    ),
    _Provider(
        platform="Amazon EC2",
        url="http://169.254.169.254/latest/meta-data",
        metadata={
            "id": "ami-id",
            "name": "instance-id",
            "type": "instance-type",
            "region": "placement/availability-zone",
        },
        imdsv2_url="http://169.254.169.254/latest/api/token",
    ),
)


class PluginModel(GlancesPluginBase[dict]):
    """Cloud instance identification (scalar)."""

    plugin_name: ClassVar[str] = "cloud"
    IS_COLLECTION: ClassVar[bool] = False
    EMITS_ALERTS: ClassVar[bool] = False
    # Mirrors v4 `[cloud] disable=True`.
    DISABLED_BY_DEFAULT: ClassVar[bool] = True
    # Cloud metadata API calls are slow. The probe is one-shot and cached
    # anyway, so this only bounds the retry after a failed first attempt.
    DEFAULT_REFRESH_TIME: ClassVar[float | None] = 120.0

    fields_description: ClassVar[dict[str, dict[str, Any]]] = {
        "platform": {"description": "Cloud platform name (e.g. OpenStack).", "unit": "string"},
        "id": {"description": "Cloud instance identifier.", "unit": "string"},
        "name": {"description": "Cloud instance name.", "unit": "string"},
        "type": {"description": "Cloud instance type / flavour.", "unit": "string"},
        "region": {"description": "Cloud availability zone or region.", "unit": "string"},
    }

    def __init__(self, store: Any, config: Any) -> None:
        super().__init__(store, config)
        self._fetched = False
        self._cached: dict[str, Any] = {}

    def _token_headers(self, provider: _Provider) -> dict[str, str]:
        """Return the IMDSv2 session token header, or {} if none is served.

        EC2 instances which require IMDSv2 answer 401 to a request without it.
        """
        if provider.imdsv2_url is None:
            return {}
        try:
            response = requests.put(
                provider.imdsv2_url,
                headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"},
                timeout=_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 — fall back to IMDSv1
            logger.debug("cloud: %s token request failed: %s", provider.platform, exc)
            return {}
        return {"X-aws-ec2-metadata-token": response.text} if response.ok else {}

    def _probe_provider(self, provider: _Provider) -> dict[str, Any]:
        """Resolve every key of one provider, or return {}.

        All-or-nothing: any non-ok response (404, timeout, etc.) on any key
        discards the entire provider and returns {}. v5 is stricter than v4,
        which only broke on exception; this ensures no partial dict reaches
        the API. Exceptions are caught here, not propagated, so they don't
        prevent other providers from being tried.
        """
        try:
            if provider.json_document:
                return self._read_json_document(provider)
            out: dict[str, Any] = {}
            headers = self._token_headers(provider)
            for field, path in provider.metadata.items():
                response = requests.get(f"{provider.url}/{path}", headers=headers, timeout=_TIMEOUT_SECONDS)
                if not response.ok:
                    return {}
                out[field] = response.text.strip()
            out["platform"] = provider.platform
            return out
        except Exception as exc:  # noqa: BLE001 — treat like non-ok response
            logger.debug("cloud: %s probe failed: %s", provider.platform, exc)
            return {}

    def _read_json_document(self, provider: _Provider) -> dict[str, Any]:
        """Resolve every key of a provider which serves one JSON document, or return {}."""
        response = requests.get(provider.url, timeout=_TIMEOUT_SECONDS)
        if not response.ok:
            return {}
        document = response.json()
        out: dict[str, Any] = {}
        for field, path in provider.metadata.items():
            value = document
            for key in path.split("/"):
                value = (value or {}).get(key)
            if not value and field in provider.fallback_urls:
                response = requests.get(provider.fallback_urls[field], timeout=_TIMEOUT_SECONDS)
                value = response.text.strip() if response.ok else None
            if not value:
                return {}
            out[field] = value
        out["platform"] = provider.platform
        return out

    def _probe_sync(self) -> dict[str, Any]:
        """Blocking probe of every provider in order. Runs in a worker thread.

        Tries each provider in turn; the first one that returns a complete
        dict is returned. If all providers return {}, returns {}.
        """
        for provider in PROVIDERS:
            found = self._probe_provider(provider)
            if found:
                return found
        return {}

    async def _grab_stats(self) -> dict:
        if self._fetched:
            return self._cached
        # Set before awaiting: a failed probe must not be retried on every
        # cycle, matching v4 where a dead thread never retries.
        self._fetched = True

        if requests is None:
            logger.debug("cloud: requests is not installed, plugin stays empty")
            return self._cached

        # requests blocks (cost bounded per provider, see module docstring);
        # keep it off the event loop.
        self._cached = await asyncio.to_thread(self._probe_sync)
        return self._cached
