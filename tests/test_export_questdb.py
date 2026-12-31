#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — unit tests for the QuestDB export module."""

from __future__ import annotations

import pytest

from glances.config import GlancesConfig
from glances.plugins.plugin.base import GlancesPluginBase
from glances.stats_store import StatsStore


class FakeResponse:
    def __init__(self, error: Exception | None = None, status_code: int = 204):
        """Answer with `status_code`, or raise `error` when the status is checked."""
        self.error = error
        self.status_code = status_code
        self.is_redirect = status_code in (301, 302, 303, 307, 308)

    def raise_for_status(self):
        if self.error is not None:
            raise self.error


class FakeSession:
    def __init__(self):
        """Accept every write until a test sets one of the failure attributes."""
        self.headers: dict[str, str] = {}
        self.auth = None
        self.verify = True
        self.posts: list[dict] = []
        self.closed = False
        self.fail_with: Exception | None = None  # no answer from the server
        self.refuse_with: Exception | None = None  # an HTTP error status
        self.status_code = 204

    def post(self, url, params=None, data=None, timeout=None, allow_redirects=True):
        if self.fail_with is not None:
            raise self.fail_with
        self.posts.append(
            {"url": url, "params": params, "data": data, "timeout": timeout, "redirects": allow_redirects}
        )
        return FakeResponse(self.refuse_with, self.status_code)

    def close(self):
        self.closed = True


@pytest.fixture
def sessions(monkeypatch):
    """Replace `requests.Session` and collect the sessions the exporter opens."""
    import requests

    created: list[FakeSession] = []

    def factory():
        session = FakeSession()
        created.append(session)
        return session

    monkeypatch.setattr(requests, "Session", factory)
    return created


class FakeCollectionPlugin(GlancesPluginBase[list]):
    plugin_name = "fakecollection"
    IS_COLLECTION = True
    fields_description = {
        "name": {"description": "n", "unit": "string", "primary_key": True},
        "rx": {"description": "r", "unit": "bytespers"},
    }

    async def _grab_stats(self) -> list:
        return [{"name": "eth0", "rx": 10}]


def make_config(sections: dict) -> GlancesConfig:
    config = GlancesConfig()
    config._merged = {s: dict(opts) for s, opts in sections.items()}
    return config


USER, PASSWORD, TOKEN = "admin", "s3cret", "abc"

SECTION = {"questdb": {"host": "localhost", "port": "9000"}}


def written_lines(session: FakeSession) -> list[str]:
    """The lines of every write, the empty connection check left out."""
    return [line for post in session.posts[1:] for line in post["data"].decode("utf-8").splitlines()]


def test_questdb_checks_the_server_with_an_empty_write(sessions):
    from glances.exports.glances_questdb.export import Export

    Export(make_config(SECTION), args=None)

    check = sessions[0].posts[0]
    assert check["url"] == "http://localhost:9000/write"
    assert check["params"] == {"precision": "s"}
    assert check["data"] == b""


def test_questdb_uses_https_when_the_protocol_says_so(sessions):
    from glances.exports.glances_questdb.export import Export

    sections = {"questdb": dict(SECTION["questdb"], protocol="https")}
    Export(make_config(sections), args=None)

    assert sessions[0].posts[0]["url"] == "https://localhost:9000/write"
    assert sessions[0].verify is True


def test_questdb_ssl_verify_false_disables_the_check(sessions):
    from glances.exports.glances_questdb.export import Export

    sections = {"questdb": dict(SECTION["questdb"], protocol="https", ssl_verify="false")}
    Export(make_config(sections), args=None)

    assert sessions[0].verify is False


def test_questdb_ssl_verify_path_is_passed_as_the_ca_bundle(sessions):
    from glances.exports.glances_questdb.export import Export

    sections = {"questdb": dict(SECTION["questdb"], protocol="https", ssl_verify="/etc/ssl/private-ca.pem")}
    Export(make_config(sections), args=None)

    assert sessions[0].verify == "/etc/ssl/private-ca.pem"


def test_questdb_an_empty_ssl_verify_means_the_default(sessions):
    from glances.exports.glances_questdb.export import Export

    sections = {"questdb": dict(SECTION["questdb"], protocol="https", ssl_verify="")}
    Export(make_config(sections), args=None)

    assert sessions[0].verify is True


def test_questdb_sends_basic_credentials(sessions):
    from glances.exports.glances_questdb.export import Export

    sections = {"questdb": dict(SECTION["questdb"], user=USER, password=PASSWORD)}
    Export(make_config(sections), args=None)

    assert sessions[0].auth == (USER, PASSWORD)
    assert "Authorization" not in sessions[0].headers


def test_questdb_token_is_sent_as_a_bearer_and_wins_over_the_password(sessions):
    from glances.exports.glances_questdb.export import Export

    sections = {"questdb": dict(SECTION["questdb"], user=USER, password=PASSWORD, token=TOKEN)}
    Export(make_config(sections), args=None)

    assert sessions[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert sessions[0].auth is None


@pytest.mark.parametrize("credentials", [{"user": USER, "password": PASSWORD}, {"token": TOKEN}])
def test_questdb_warns_when_credentials_go_over_plain_http(sessions, caplog, credentials):
    from glances.exports.glances_questdb.export import Export

    Export(make_config({"questdb": dict(SECTION["questdb"], **credentials)}), args=None)

    assert "QuestDB credentials are sent in clear text over HTTP" in caplog.text
    assert PASSWORD not in caplog.text
    assert TOKEN not in caplog.text


@pytest.mark.parametrize(
    "options",
    [{}, {"protocol": "https", "user": USER, "password": PASSWORD}, {"protocol": "HTTPS", "token": TOKEN}],
)
def test_questdb_does_not_warn_without_credentials_or_over_https(sessions, caplog, options):
    from glances.exports.glances_questdb.export import Export

    Export(make_config({"questdb": dict(SECTION["questdb"], **options)}), args=None)

    assert "clear text" not in caplog.text


def test_questdb_exits_when_the_section_is_missing(sessions):
    from glances.exports.glances_questdb.export import Export

    with pytest.raises(SystemExit) as excinfo:
        Export(make_config({}), args=None)
    assert excinfo.value.code == 2


def test_questdb_exits_when_a_mandatory_key_is_missing(sessions):
    from glances.exports.glances_questdb.export import Export

    with pytest.raises(SystemExit) as excinfo:
        Export(make_config({"questdb": {"host": "localhost"}}), args=None)
    assert excinfo.value.code == 2


def test_questdb_exits_when_the_server_is_unreachable(sessions, monkeypatch):
    import requests

    from glances.exports.glances_questdb.export import Export

    def factory():
        session = FakeSession()
        session.fail_with = ConnectionError("Failed to establish a new connection")
        return session

    monkeypatch.setattr(requests, "Session", factory)

    with pytest.raises(SystemExit) as excinfo:
        Export(make_config(SECTION), args=None)
    assert excinfo.value.code == 2


def test_questdb_exits_when_the_server_refuses_the_credentials(sessions, monkeypatch):
    import requests

    from glances.exports.glances_questdb.export import Export

    def factory():
        session = FakeSession()
        session.refuse_with = RuntimeError("401 Client Error: Unauthorized")
        return session

    monkeypatch.setattr(requests, "Session", factory)

    with pytest.raises(SystemExit) as excinfo:
        Export(make_config(SECTION), args=None)
    assert excinfo.value.code == 2


@pytest.mark.asyncio
async def test_questdb_writes_one_line_per_measurement(sessions, monkeypatch):
    from glances.exports.glances_questdb import export as questdb_export

    monkeypatch.setattr(questdb_export.time, "time", lambda: 1798100000.7)
    store = StatsStore()
    config = make_config(SECTION)
    plugin = FakeCollectionPlugin(store, config)
    await plugin.update()

    exporter = questdb_export.Export(config, args=None)
    exporter.hostname = "box"
    exporter.update([plugin])

    assert written_lines(sessions[0]) == [
        'fakecollection,hostname=box,name=eth0 rx=10.0,key="name",history_size=28800.0 1798100000'
    ]
    assert sessions[0].posts[1]["params"] == {"precision": "s"}


@pytest.mark.asyncio
async def test_questdb_applies_the_prefix_as_a_valid_table_name(sessions):
    from glances.exports.glances_questdb.export import Export

    store = StatsStore()
    sections = {"questdb": dict(SECTION["questdb"], prefix="myhost")}
    config = make_config(sections)
    plugin = FakeCollectionPlugin(store, config)
    await plugin.update()

    exporter = Export(config, args=None)
    exporter.update([plugin])

    # QuestDB refuses a dot in a table name.
    assert written_lines(sessions[0])[0].startswith("myhost_fakecollection,")


@pytest.mark.asyncio
async def test_questdb_logs_a_warning_when_the_write_fails(sessions, caplog):
    from glances.exports.glances_questdb.export import Export

    store = StatsStore()
    config = make_config(SECTION)
    plugin = FakeCollectionPlugin(store, config)
    await plugin.update()

    exporter = Export(config, args=None)
    sessions[0].fail_with = RuntimeError("server down")
    exporter.update([plugin])

    assert "Cannot export fakecollection stats to QuestDB" in caplog.text


@pytest.mark.asyncio
async def test_questdb_logs_a_refused_write_without_the_password(sessions, caplog):
    from glances.exports.glances_questdb.export import Export

    store = StatsStore()
    config = make_config({"questdb": dict(SECTION["questdb"], user=USER, password=PASSWORD)})
    plugin = FakeCollectionPlugin(store, config)
    await plugin.update()

    exporter = Export(config, args=None)
    sessions[0].refuse_with = RuntimeError(f"400 Client Error for url: http://{USER}:{PASSWORD}@localhost:9000/write")
    exporter.update([plugin])

    assert "Cannot export fakecollection stats to QuestDB (400 Client Error" in caplog.text
    assert PASSWORD not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", ["to\nken", "to\\nken"])
async def test_questdb_masks_the_token_in_the_log(sessions, caplog, shown):
    from glances.exports.glances_questdb.export import Export

    store = StatsStore()
    line_break = "to\nken"
    config = make_config({"questdb": dict(SECTION["questdb"], token=line_break)})
    plugin = FakeCollectionPlugin(store, config)
    await plugin.update()

    exporter = Export(config, args=None)
    sessions[0].fail_with = ValueError(f"Invalid header value: 'Bearer {shown}'")
    exporter.update([plugin])

    assert "Invalid header value: 'Bearer ***'" in caplog.text


@pytest.mark.asyncio
async def test_questdb_reports_a_redirect_as_a_failed_write(sessions, caplog):
    from glances.exports.glances_questdb.export import Export

    store = StatsStore()
    config = make_config(SECTION)
    plugin = FakeCollectionPlugin(store, config)
    await plugin.update()

    exporter = Export(config, args=None)
    sessions[0].status_code = 302
    exporter.update([plugin])

    assert sessions[0].posts[-1]["redirects"] is False
    assert "Cannot export fakecollection stats to QuestDB (unexpected redirect, HTTP status 302)" in caplog.text


def test_questdb_writes_a_name_which_is_not_valid_utf8(sessions):
    from glances.exports.glances_questdb.export import Export

    exporter = Export(make_config(SECTION), args=None)
    exporter.export("processlist", ["cpu_percent", "name"], [1.0, "ev\udcff"])

    assert ",name=ev? " in written_lines(sessions[0])[0]


def test_questdb_closes_the_session_on_exit(sessions):
    from glances.exports.glances_questdb.export import Export

    exporter = Export(make_config(SECTION), args=None)
    exporter.exit()

    assert sessions[0].closed is True


def test_questdb_names_are_reduced_to_what_questdb_accepts():
    from glances.exports.glances_questdb.export import normalize_name

    assert normalize_name("fs./mnt/my disk.used") == "fs__mnt_my_disk_used"
    assert normalize_name("cpu_user") == "cpu_user"


def test_questdb_line_escapes_tags_and_quotes_strings():
    from glances.exports.glances_questdb.export import to_line

    line = to_line(
        {
            "measurement": "fs",
            "tags": {"hostname": "box", "mnt_point": "/mnt/my disk,a=b", "empty": ""},
            "fields": {"used": 12.5, "device_name": 'sd"a\\1', "ok": True},
        },
        1798100000,
    )

    assert line == (
        'fs,hostname=box,mnt_point=/mnt/my\\ disk\\,a\\=b used=12.5,device_name="sd\\"a\\\\1",ok=true 1798100000'
    )


def test_questdb_line_escapes_a_backslash_in_a_tag():
    from glances.exports.glances_questdb.export import to_line

    line = to_line({"measurement": "fs", "tags": {"mnt_point": "C:\\"}, "fields": {"used": 1.0}}, 1798100000)

    # A lone backslash would escape the space which ends the tags.
    assert line == "fs,mnt_point=C:\\\\ used=1.0 1798100000"


def test_questdb_a_line_break_cannot_start_a_second_line():
    from glances.exports.glances_questdb.export import to_line

    line = to_line(
        {
            "measurement": "processlist",
            "tags": {"name": "evil\nother,hostname=x v=1"},
            "fields": {"status": "R\nother v=1", "cpu_percent": 1.0},
        },
        1798100000,
    )

    assert "\n" not in line
    assert line.count(" 1798100000") == 1


def test_questdb_skips_values_the_line_protocol_cannot_carry():
    from glances.exports.glances_questdb.export import to_line

    measurement = {"measurement": "sensors", "tags": {}, "fields": {"value": float("nan"), "max": float("inf")}}
    assert to_line(measurement, 1798100000) is None

    measurement["fields"]["label"] = "cpu"
    assert to_line(measurement, 1798100000) == 'sensors label="cpu" 1798100000'
