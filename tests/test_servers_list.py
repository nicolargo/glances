#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — the browser's server list, its poller and `/api/5/serverslist` (P3-4)."""

from __future__ import annotations

import io
import json
import logging
from typing import Any

import pytest
import requests

from glances import servers_list as sl
from glances.servers_list import Column, ServerEntry, parse_columns


class _Config:
    def __init__(self, **sections: dict[str, Any]) -> None:
        self._sections = sections

    def get(self, section, key, default=None):
        return self._sections.get(section, {}).get(key, default)

    def get_value(self, section, key):
        return self._sections.get(section, {}).get(key)


class _Raw:
    def __init__(self, data: bytes) -> None:
        self._buffer = io.BytesIO(data)

    def read(self, amt: int | None = None, decode_content: bool | None = None) -> bytes:
        return self._buffer.read(amt)


class _Response:
    def __init__(self, status: int, body: Any = None) -> None:
        self.status_code = status
        self.ok = 200 <= status < 300
        self.raw = _Raw(json.dumps(body).encode())

    def close(self) -> None:
        pass


class _Server:
    """What one fake server answers, by path."""

    def __init__(self, routes=None, password=None, down=False):
        self.routes = routes or {}
        self.password = password
        self.down = down


class _Network:
    """Every fake server, by base URL; stands in for each connection's `requests.Session`."""

    def __init__(self, servers: dict[str, _Server]) -> None:
        self.servers = servers
        self.sent: list[tuple[str, Any]] = []
        self.verify: list[bool | str] = []

    def session(self, base_url: str):
        network = self

        class _Session:
            verify = True

            def post(self, url, auth=None, headers=None, timeout=None, stream=False, allow_redirects=True):
                network.sent.append((url, auth))
                server = network.servers[base_url]
                if server.password is None:
                    return _Response(404)
                return (
                    _Response(200, {"access_token": "tok"})
                    if auth and auth[1] == server.password.encode()
                    else _Response(401)
                )

            def get(self, url, headers=None, timeout=None, stream=False, allow_redirects=True):
                network.sent.append((url, headers))
                server = network.servers[base_url]
                if server.down:
                    raise requests.ConnectionError("refused")
                path = url[len(base_url) :]
                if server.password and path != "/status" and (headers or {}).get("Authorization") != "Bearer tok":
                    return _Response(401)
                return _Response(200, server.routes[path]) if path in server.routes else _Response(404)

        return _Session()


@pytest.fixture
def network(monkeypatch):
    net = _Network({})
    real = sl.RemoteConnection

    def connection(base_url, **kwargs):
        conn = real(base_url, **kwargs)
        net.verify.append(conn._session.verify)
        conn._session = net.session(base_url)
        return conn

    monkeypatch.setattr(sl, "RemoteConnection", connection)
    return net


_API5_SERVER = {
    "/status": {"version": "5"},
    "/api/5/cpu": {"total": 12.5, "_levels": {"total": {"level": "careful"}}},
    "/api/5/sensors": {
        "data": [{"label": "Ambient", "value": 41}],
        "_key": "label",
        "_levels": {"Ambient": {"value": {"level": "warning"}}},
    },
}
_COLUMNS = [Column("cpu", "total"), Column("sensors", "value", "ambient"), Column("gpu", "proc")]


# ------------------------------------------------------------- the list


def test_the_static_list_reads_v4s_layout(caplog):
    config = _Config(
        serverlist={
            "server_1_name": "alpha",
            "server_1_alias": "Alpha box",
            "server_2_name": "beta",
            "server_2_port": "61237",
            "server_2_protocol": "rpc",
            "server_4_name": "https://gamma.example/glances",
            "server_5_name": "delta",
            "server_5_port": "not-a-port",
        }
    )
    with caplog.at_level(logging.WARNING, logger="glances.servers_list"):
        servers = sl.load_static_servers(config)
    assert [(s.name, s.port, s.alias) for s in servers] == [
        ("alpha", 61208, "Alpha box"),
        ("beta", 61237, None),
        ("https://gamma.example/glances", 61208, None),
    ]
    assert [s.target for s in servers] == ["alpha:61208", "beta:61237", "https://gamma.example/glances"]
    assert all(s.status == sl.UNKNOWN for s in servers), "nothing is known before the first round"
    assert "server_2_protocol is ignored" in caplog.text
    assert "server_5 skipped" in caplog.text


def test_columns_parse_v4s_syntax(caplog):
    with caplog.at_level(logging.WARNING, logger="glances.servers_list"):
        columns = parse_columns("system:hr_name, sensors:value:Ambient,oops,cpu:")
    assert columns == [Column("system", "hr_name"), Column("sensors", "value", "Ambient")]
    assert columns[1].label == "sensors:value:Ambient"
    assert caplog.text.count("skipped") == 2


def test_a_column_key_may_contain_a_colon(caplog):
    """A Windows drive or a Linux interface alias is a key like any other."""
    with caplog.at_level(logging.WARNING, logger="glances.servers_list"):
        columns = parse_columns("fs:percent:C:\\, network:bytes_recv:eth0:1")
    assert columns == [Column("fs", "percent", "C:\\"), Column("network", "bytes_recv", "eth0:1")]
    assert "skipped" not in caplog.text


# ----------------------------------------------------------- the poller


def _poll(network, server: _Server, config=None, name="alpha") -> ServerEntry:
    network.servers[f"http://{name}:61208"] = server
    entry = ServerEntry(name=name, port=61208)
    sl.ServersPoller([entry], config or _Config(), _COLUMNS).poll_round()
    return entry


def test_an_online_server_gets_its_columns_and_their_levels(network):
    entry = _poll(network, _Server(dict(_API5_SERVER)))
    assert entry.status == sl.ONLINE
    assert entry.columns == {
        "cpu:total": {"value": 12.5, "level": "careful"},
        # The key matches case-insensitively, as in v4.
        "sensors:value:ambient": {"value": 41, "level": "warning"},
    }, "gpu is not served (404): its column stays empty, the server stays online"


def test_a_column_whose_key_has_a_colon_is_filled(network):
    network.servers["http://alpha:61208"] = _Server(
        {
            "/status": {"version": "5"},
            "/api/5/fs": {
                "data": [{"mnt_point": "C:\\", "percent": 81.5}, {"mnt_point": "D:\\", "percent": 12.0}],
                "_key": "mnt_point",
                "_levels": {"C:\\": {"percent": {"level": "warning"}}},
            },
        }
    )
    entry = ServerEntry(name="alpha", port=61208)
    sl.ServersPoller([entry], _Config(), parse_columns("fs:percent:C:\\")).poll_round()
    assert entry.columns == {"fs:percent:C:\\": {"value": 81.5, "level": "warning"}}


@pytest.mark.parametrize(
    ("server", "status"),
    [
        (_Server(down=True), sl.OFFLINE),
        (_Server({"/status": {"version": "4"}}), sl.UNSUPPORTED),
        (_Server({}), sl.UNSUPPORTED),  # a v4 server has no /status
        (_Server(dict(_API5_SERVER), password="secret"), sl.PROTECTED),
    ],
)
def test_the_status_of_a_server(network, server, status):
    assert _poll(network, server).status == status


@pytest.mark.parametrize("levels", [[1], "x", {"total": "x"}])
def test_one_servers_hostile_levels_do_not_end_the_round(network, levels, caplog):
    """Audit B-18: `_levels: [1]` raised out of `poll_server`, the round died
    there, and the healthy server after it stayed UNKNOWN."""
    network.servers["http://hostile:61208"] = _Server(
        {"/status": {"version": "5"}, "/api/5/cpu": {"total": 12.5, "_levels": levels}}
    )
    network.servers["http://sane:61208"] = _Server(dict(_API5_SERVER))
    servers = [ServerEntry(name="hostile", port=61208), ServerEntry(name="sane", port=61208)]
    poller = sl.ServersPoller(servers, _Config(), [Column("cpu", "total")])
    with caplog.at_level(logging.WARNING, logger="glances.servers_list"):
        poller.poll_round()
    assert [s.status for s in servers] == [sl.UNKNOWN, sl.ONLINE]
    assert servers[1].columns["cpu:total"]["value"] == 12.5
    assert "hostile:61208 answered something unexpected" in caplog.text


def test_a_configured_password_opens_a_protected_server(network):
    config = _Config(passwords={"alpha": "secret"})
    assert _poll(network, _Server(dict(_API5_SERVER), password="secret"), config).status == sl.ONLINE
    config = _Config(passwords={"default": "secret"})
    assert _poll(network, _Server(dict(_API5_SERVER), password="secret"), config, name="beta").status == sl.ONLINE
    # No -u: the token request names v4's default user.
    assert {auth for url, auth in network.sent if url.endswith("/api/5/token")} == {(b"glances", b"secret")}


def test_a_typed_password_is_used_from_the_next_round(network):
    network.servers["http://alpha:61208"] = _Server(dict(_API5_SERVER), password="secret")
    entry = ServerEntry(name="alpha", port=61208)
    poller = sl.ServersPoller([entry], _Config(), _COLUMNS)
    poller.poll_round()
    assert entry.status == sl.PROTECTED
    poller.set_password(entry, "secret")
    assert poller.password_for(entry) == "secret"
    poller.poll_round()
    assert entry.status == sl.ONLINE


def test_a_non_static_server_gets_no_configured_password():
    """The rule P3-5 relies on (CVE-2026-32634): only static entries read [passwords]."""
    poller = sl.ServersPoller([], _Config(passwords={"alpha": "secret", "default": "x"}), [])
    assert poller.password_for(ServerEntry(name="alpha", port=61208)) == "secret"
    assert poller.password_for(ServerEntry(name="alpha", port=61208, source="zeroconf")) is None


def test_without_a_default_password_an_unlisted_host_gets_none():
    poller = sl.ServersPoller([], _Config(passwords={"alpha": "x"}), [])
    assert poller.password_for(ServerEntry(name="beta", port=61208)) is None


# ------------------------------------------------ /api/5/serverslist


def _app(config, store, poller=None):
    from glances.webserver import build_app

    app = build_app(config=config, store=store)
    if poller is not None:
        app.state.servers_poller = poller
    return app


def test_serverslist_never_carries_a_credential(network, tmp_path, monkeypatch):
    """CVE-2026-32633: v4 served each server's `uri`, which carried the password hash."""
    from fastapi.testclient import TestClient

    from glances.config import GlancesConfig
    from glances.stats_store import StatsStore

    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "none.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    network.servers["http://alpha:61208"] = _Server(dict(_API5_SERVER), password="s3cr3t-pw")
    config = _Config(serverlist={"server_1_name": "alpha", "server_1_alias": "A"}, passwords={"alpha": "s3cr3t-pw"})
    poller = sl.build_poller(config)
    poller.columns = _COLUMNS
    poller.poll_round()

    with TestClient(_app(GlancesConfig(), StatsStore(), poller)) as client:
        response = client.get("/api/5/serverslist")
    assert response.status_code == 200
    [item] = response.json()
    assert set(item) == {"name", "alias", "port", "status", "source", "columns"}
    assert item["status"] == sl.ONLINE and item["columns"]["cpu:total"]["value"] == 12.5
    text = json.dumps(response.json())
    for leak in ("s3cr3t-pw", "password", "uri", "username", "Bearer", "tok"):
        assert leak not in text, leak


def test_serverslist_stays_stable_and_clean_over_rounds(network, tmp_path, monkeypatch):
    """v4 `TestServersListStability`: the count does not drift round after
    round, and a password typed after the first round never shows either."""
    from fastapi.testclient import TestClient

    from glances.config import GlancesConfig
    from glances.stats_store import StatsStore

    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "none.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    network.servers["http://alpha:61208"] = _Server(dict(_API5_SERVER), password="s3cr3t-pw")
    network.servers["http://beta:61208"] = _Server(dict(_API5_SERVER), password="typed-pw")
    config = _Config(serverlist={"server_1_name": "alpha", "server_2_name": "beta"}, passwords={"alpha": "s3cr3t-pw"})
    poller = sl.build_poller(config)
    poller.columns = _COLUMNS

    with TestClient(_app(GlancesConfig(), StatsStore(), poller)) as client:
        poller.poll_round()
        poller.set_password(poller.servers[1], "typed-pw")
        for _ in range(3):
            poller.poll_round()
            items = client.get("/api/5/serverslist").json()
            assert len(items) == 2
            assert [i["status"] for i in items] == [sl.ONLINE, sl.ONLINE]
            text = json.dumps(items)
            for leak in ("s3cr3t-pw", "typed-pw", "password", "Bearer", "tok"):
                assert leak not in text, leak


def test_serverslist_is_404_without_browser_mode(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from glances.config import GlancesConfig
    from glances.stats_store import StatsStore

    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "none.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    with TestClient(_app(GlancesConfig(), StatsStore())) as client:
        response = client.get("/api/5/serverslist")
    assert response.status_code == 404
    assert "--browser" in response.json()["detail"]


# ------------------------------------------------------------------ CLI


@pytest.mark.parametrize("extra", [["-c", "srv"], ["--stdout", "cpu"], ["--fetch"], ["--issue"]])
def test_browser_runs_on_its_own_or_with_server(extra):
    from glances.main import build_parser, validate_args

    with pytest.raises(SystemExit):
        validate_args(build_parser().parse_args(["--browser", *extra]))
    validate_args(build_parser().parse_args(["--browser"]))
    validate_args(build_parser().parse_args(["-s", "--browser"]))


def test_username_goes_with_client_or_browser_and_password_with_client_only():
    from glances.main import build_parser, validate_args

    validate_args(build_parser().parse_args(["--browser", "-u", "admin"]))
    with pytest.raises(SystemExit):
        validate_args(build_parser().parse_args(["--browser", "--password"]))


# ---------------------------------------------------------- the screen


def _entries():
    return [
        ServerEntry(
            name="alpha",
            port=61208,
            alias="Alpha box",
            status=sl.ONLINE,
            columns={"cpu:total": {"value": 92.25, "level": "critical"}},
        ),
        ServerEntry(name="beta", port=61208, status=sl.OFFLINE),
        ServerEntry(name="gamma", port=61208, status=sl.PROTECTED),
    ]


def test_the_screen_is_v4s_layout_in_the_tuis_colours():
    from glances.outputs.browser_curses import build_lines
    from glances.outputs.curses_renderer import ColorRole

    lines = build_lines(_entries(), [Column("cpu", "total"), Column("sensors", "value", "Ambient")], cursor=1)
    text = ["".join(c.text for c in line).rstrip() for line in lines]
    assert text[0] == "3 Glances servers available"
    assert text[1] == "ONLINE: 1  OFFLINE: 1  PROTECTED: 1"
    assert text[2].split() == ["CPU", "SENSORS"]
    assert text[3].split() == ["NAME", "STATUS", "TOTAL", "VALUE", "AMBIENT"]
    assert text[4].split() == ["Alpha", "box", "ONLINE", "92.2", "?"], "the alias, else the name"
    assert text[5].startswith("> beta"), "the cursor"
    cells = {c.text.strip(): c.color for c in lines[4]}
    assert cells["ONLINE"] == ColorRole.OK and cells["92.2"] == ColorRole.CRITICAL
    assert {c.text.strip(): c.color for c in lines[5]}["OFFLINE"] == ColorRole.CRITICAL
    assert {c.text.strip(): c.color for c in lines[6]}["PROTECTED"] == ColorRole.WARNING


def test_an_empty_list_and_a_message():
    from glances.outputs.browser_curses import build_lines

    lines = build_lines([], [], cursor=0, message="alpha: refused")
    assert [c.text for c in lines[0]] == ["No Glances server available"]
    assert lines[1][-1].text == "alpha: refused"


def test_the_browser_keys():
    import curses

    from glances.outputs.browser_curses import BrowserTui, order_servers

    servers = _entries()
    tui = BrowserTui(poller=None)
    assert tui.handle_key(curses.KEY_UP, servers) is None and tui.cursor == 0
    for _ in range(5):
        tui.handle_key(curses.KEY_DOWN, servers)
    assert tui.cursor == 2
    assert tui.handle_key(10, servers) == "open"
    assert tui.handle_key(ord("q"), servers) == "quit"
    assert tui.handle_key(27, servers) == "quit"
    assert tui.handle_key(10, []) is None, "nothing to open"
    tui.handle_key(ord("2"), servers)
    assert (tui.order, tui.cursor) == ("status", 0)
    assert [s.status for s in order_servers(servers, "status")] == [sl.OFFLINE, sl.PROTECTED, sl.ONLINE]
    assert [s.status for s in order_servers(servers, "status-reversed")] == [sl.ONLINE, sl.PROTECTED, sl.OFFLINE]
    assert order_servers(servers, "list") == servers


@pytest.mark.parametrize(
    ("source", "status", "reached"), [("zeroconf", sl.UNSUPPORTED, False), ("static", sl.ONLINE, True)]
)
def test_only_a_static_server_may_redirect_the_poller(redirecting_server, source, status, reached):
    """GHSA-jrpw-qg6j-vqv3: a Zeroconf announcer answers `/status` itself, then
    redirects each column request to an internal service. It must reach nothing."""
    port, hits = redirecting_server
    entry = ServerEntry(name="127.0.0.1", port=port, source=source)
    sl.ServersPoller([entry], _Config(), [Column("cpu", "total")]).poll_round()
    assert entry.status == status
    assert bool(hits) is reached
    assert ("cpu:total" in entry.columns) is reached


def test_run_browser_lets_only_a_static_server_redirect_the_client(monkeypatch):
    """Opening a discovered server from the browser: its `RemoteConnection` refuses redirects too."""
    import glances.main as main
    from glances.outputs import browser_curses

    static = ServerEntry(name="alpha", port=61208, status=sl.ONLINE)
    found = ServerEntry(name="10.0.0.9", port=61208, status=sl.ONLINE, source="zeroconf")
    poller = sl.ServersPoller([static, found], _Config(), [])
    monkeypatch.setattr(sl, "build_poller", lambda *_: poller)
    monkeypatch.setattr(poller, "start", lambda interval: None)
    picks = iter([static, found, None])
    monkeypatch.setattr(browser_curses.BrowserTui, "select", lambda self, message=None: next(picks))
    opened = []

    def open_client(args, config, target, username, password, follow_redirects=True):
        opened.append((target, follow_redirects))

    monkeypatch.setattr(main, "open_client", open_client)
    args = main.build_parser().parse_args(["--browser", "--disable-autodiscover"])
    assert main.run_browser(args, _Config()) == 0
    assert opened == [("alpha:61208", True), ("10.0.0.9:61208", False)]


def test_run_browser_polls_with_the_username_and_the_tls_check_of_the_client(network, monkeypatch):
    """`-u` and `[client] ssl_verify`: without them, a server that ENTER opens is PROTECTED or OFFLINE in the list."""
    from glances import main
    from glances.outputs import browser_curses

    network.servers["http://alpha:61208"] = _Server(dict(_API5_SERVER), password="secret")
    monkeypatch.setattr(sl.ServersPoller, "start", lambda self, interval: self.poll_round())
    monkeypatch.setattr(browser_curses.BrowserTui, "select", lambda self, message=None: None)
    config = _Config(
        serverlist={"server_1_name": "alpha"},
        passwords={"alpha": "secret"},
        client={"ssl_verify": "/etc/ssl/my-ca.pem"},
    )
    args = main.build_parser().parse_args(["--browser", "--disable-autodiscover", "-u", "admin"])
    assert main.run_browser(args, config) == 0
    assert {auth for url, auth in network.sent if url.endswith("/api/5/token")} == {(b"admin", b"secret")}
    assert network.verify == ["/etc/ssl/my-ca.pem"]


def test_run_browser_opens_servers_and_comes_back_to_the_list(monkeypatch):
    from glances import main
    from glances.outputs import browser_curses

    entries = _entries()
    alpha, gamma = entries[0], entries[2]
    poller = sl.ServersPoller(entries, _Config(passwords={"alpha": "pw-alpha"}), [])
    monkeypatch.setattr(sl, "build_poller", lambda *_: poller)
    monkeypatch.setattr(poller, "start", lambda interval: None)
    picks = iter([alpha, gamma, gamma, None])
    messages = []

    def select(self, message=None):
        messages.append(message)
        return next(picks)

    monkeypatch.setattr(browser_curses.BrowserTui, "select", select)
    typed = iter(["wrong", "right"])
    monkeypatch.setattr(main.getpass, "getpass", lambda prompt: next(typed))
    opened = []

    def open_client(args, config, target, username, password, follow_redirects=True):
        opened.append((target, username, password))
        return "refused the username or password" if password == "wrong" else None

    monkeypatch.setattr(main, "open_client", open_client)
    args = main.build_parser().parse_args(["--browser"])
    assert main.run_browser(args, _Config()) == 0
    assert opened == [
        ("alpha:61208", "glances", "pw-alpha"),  # [passwords], no prompt
        ("gamma:61208", "glances", "wrong"),  # PROTECTED, nothing configured: asked
        ("gamma:61208", "glances", "right"),
    ]
    assert messages == [None, None, "gamma: refused the username or password", None]
    assert poller.password_for(gamma) == "right", "kept for the session, in the poller"
    assert poller._stop.is_set()


def test_an_arrow_key_sent_as_a_bare_escape_does_not_quit():
    """ncurses may not translate `\\x1b[B`: the browser reads it as the TUI does."""
    import curses

    from glances.outputs.browser_curses import BrowserTui

    class _Window:
        def __init__(self, keys):
            self.keys = list(keys)

        def getch(self):
            return self.keys.pop(0) if self.keys else -1

        def nodelay(self, flag):
            pass

    assert BrowserTui(poller=None)._read_key(_Window([27, ord("["), ord("B")])) == curses.KEY_DOWN
    assert BrowserTui(poller=None)._read_key(_Window([27])) == 27


def test_a_real_config_file_with_passwords_and_protocols(tmp_path, monkeypatch, caplog):
    """`GlancesConfig.get(..., None)` raises on a value that IS set: read raw values with `get_value`."""
    from glances.config import GlancesConfig

    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "none.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    conf = tmp_path / "glances.conf"
    conf.write_text("[serverlist]\nserver_1_name=alpha\nserver_1_protocol=rest\n[passwords]\nalpha=pw\ndefault=dflt\n")
    config = GlancesConfig(str(conf))
    with caplog.at_level(logging.WARNING, logger="glances.servers_list"):
        poller = sl.build_poller(config)
    assert "protocol is ignored" in caplog.text
    assert poller.password_for(poller.servers[0]) == "pw"
    assert poller.password_for(ServerEntry(name="beta", port=61208)) == "dflt"


def test_url_server_uses_its_port_option():
    config = _Config(
        serverlist={
            "server_1_name": "https://gamma.example/glances",
            "server_1_port": "8443",
            "server_2_name": "https://delta.example:9000",
            "server_2_port": "8443",
        }
    )
    assert [s.target for s in sl.load_static_servers(config)] == [
        "https://gamma.example:8443/glances",
        "https://delta.example:9000",
    ]


@pytest.mark.parametrize("port", ["99999", "-5"])
def test_url_server_with_a_port_out_of_range_is_skipped(port):
    config = _Config(
        serverlist={
            "server_1_name": "https://127.0.0.1/g",
            "server_1_port": port,
            "server_2_name": "alpha",
        }
    )
    assert [s.name for s in sl.load_static_servers(config)] == ["alpha"]
