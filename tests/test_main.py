#!/usr/bin/env python
#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5 — unit tests for the CLI entrypoint (Phase 1.7).

Test stack: pytest + pytest-asyncio (auto mode). See architecture decisions §9.

Coverage:
- build_parser: defaults, individual flags, --version, --no-api-doc
- setup_logging: respects --debug
- discover_plugins: finds the 5 concrete plugins, empty registry tolerated
  (no error), broken module skipped with WARNING
- cli_set_password: round-trip success, mismatch rejected, empty rejected,
  KeyboardInterrupt handled
- assemble: CLI bind/port override config; CLI overrides default;
  scheduler+app share plugins; alerts wired into scheduler
- serve: scheduler stopped after uvicorn.Server.serve returns
- main: dispatches to set-password path
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import select
import signal
import socket
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from glances.config import GlancesConfig
from glances.main import (
    _STOP_LIMIT,
    _console_handlers,
    _interrupt,
    _load_server_webserver,
    _quit_on_stop_signals,
    apply_plugin_flags,
    assemble,
    build_parser,
    cli_set_password,
    discover_plugin_classes,
    discover_plugins,
    main,
    modules_list,
    serve,
    server_proxy_options,
    server_ssl_options,
    setup_logging,
    validate_args,
)
from glances.stats_store import StatsStore

# ----------------------------------------------------------- fixtures


@pytest.fixture
def config(tmp_path, monkeypatch) -> GlancesConfig:
    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "no-system.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("GLANCES_CONFIG_FILE", raising=False)
    for env_key in list(__import__("os").environ):
        if env_key.startswith("GLANCES_"):
            monkeypatch.delenv(env_key, raising=False)
    return GlancesConfig()


# ----------------------------------------------------------- argparse


def test_build_parser_defaults():
    parser = build_parser()
    args = parser.parse_args([])
    assert args.config_path is None
    assert args.bind is None
    assert args.port is None
    assert args.api_doc is None
    assert args.debug is False
    assert args.set_password is False


def test_build_parser_flags():
    parser = build_parser()
    args = parser.parse_args(["--bind", "0.0.0.0", "--port", "8080", "-d"])
    assert args.bind == "0.0.0.0"
    assert args.port == 8080
    assert args.debug is True


def test_build_parser_no_api_doc():
    parser = build_parser()
    args = parser.parse_args(["--no-api-doc"])
    assert args.api_doc is False


def test_meangpu_and_fahrenheit_flags_parse():
    parser = build_parser()
    args = parser.parse_args(["--meangpu", "--fahrenheit"])
    assert args.meangpu is True
    assert args.fahrenheit is True


def test_meangpu_fahrenheit_default_false():
    parser = build_parser()
    args = parser.parse_args([])
    assert getattr(args, "meangpu", False) is False
    assert getattr(args, "fahrenheit", False) is False


def _args_seen_by(entry: str, argv: list[str], conf_text: str, tmp_path, monkeypatch):
    """Run `main()` up to `entry` (`assemble`, `run_client`...) and return the args it got."""
    monkeypatch.delenv("GLANCES_GPU__MEAN", raising=False)
    conf = tmp_path / "glances.conf"
    conf.write_text(conf_text)
    with patch(f"glances.main.{entry}", side_effect=SystemExit) as mock, pytest.raises(SystemExit):
        main(["-C", str(conf), *argv])
    return mock.call_args.args[0]


@pytest.mark.parametrize(
    ("entry", "argv"),
    [("assemble", []), ("assemble", ["-s"]), ("run_client", ["-c", "localhost"]), ("run_browser", ["--browser"])],
)
def test_gpu_mean_config_key_is_meangpu_in_every_mode(entry, argv, tmp_path, monkeypatch):
    args = _args_seen_by(entry, argv, "[gpu]\nmean=True\n", tmp_path, monkeypatch)
    assert args.meangpu is True


@pytest.mark.parametrize(
    ("argv", "conf_text", "expected"),
    [
        ([], "[gpu]\n", False),
        ([], "[gpu]\nmean=False\n", False),
        (["--meangpu"], "[gpu]\nmean=False\n", True),
        ([], "[gpu]\nmean=maybe\n", False),
    ],
    ids=["absent", "false", "cli-wins", "invalid"],
)
def test_gpu_mean_config_key_default_and_precedence(argv, conf_text, expected, tmp_path, monkeypatch):
    args = _args_seen_by("assemble", argv, conf_text, tmp_path, monkeypatch)
    assert args.meangpu is expected


def test_disable_unicode_flag_parses():
    parser = build_parser()
    args = parser.parse_args(["--disable-unicode"])
    assert args.disable_unicode is True


def test_disable_unicode_default_false():
    parser = build_parser()
    args = parser.parse_args([])
    assert args.disable_unicode is False


def test_diskio_latency_flag_parses():
    assert build_parser().parse_args(["--diskio-latency"]).diskio_latency is True
    assert build_parser().parse_args([]).diskio_latency is False


def test_fs_free_space_flag_parses():
    parser = build_parser()
    args = parser.parse_args(["--fs-free-space"])
    assert args.fs_free_space is True


def test_fs_free_space_default_false():
    parser = build_parser()
    args = parser.parse_args([])
    assert args.fs_free_space is False


def test_disable_history_flag_parses():
    parser = build_parser()
    assert parser.parse_args([]).disable_history is False
    assert parser.parse_args(["--disable-history"]).disable_history is True


@pytest.mark.skipif(importlib.util.find_spec("shtab") is None, reason="shtab not installed")
def test_print_completion_prints_a_script_and_exits(capsys):
    """v4 parity (`main.py:188-189`): shtab prints the completion script."""
    with pytest.raises(SystemExit) as excinfo:
        build_parser().parse_args(["--print-completion", "bash"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "shtab" in out and "--config" in out


def test_print_completion_is_absent_without_shtab(monkeypatch):
    """shtab is not installed on Windows: the option is then simply absent."""
    import glances.main as main

    monkeypatch.setattr(main, "shtab", None)
    with pytest.raises(SystemExit):
        main.build_parser().parse_args(["--print-completion", "bash"])
    assert not hasattr(main.build_parser().parse_args([]), "print_completion")


def test_build_parser_version_exits(capsys):
    parser = build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["--version"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert "Glances version:" in captured.out


# ----------------------------------------------------------- logging


def test_setup_logging_debug_sets_debug_level():
    setup_logging(debug=True)
    assert logging.getLogger().level == logging.DEBUG


def test_setup_logging_normal_sets_info_level():
    setup_logging(debug=False)
    assert logging.getLogger().level == logging.INFO


@pytest.mark.parametrize("debug", [False, True])
def test_setup_logging_never_puts_anything_below_critical_on_the_tui_console(debug):
    """In TUI mode stderr IS the terminal curses paints: one WARNING scrolls
    the screen and desynchronises ncurses' model of it. v4 keeps the console
    at CRITICAL (`glances/logger.py`, handler `console`); v5 used to call
    `logging.basicConfig()`, whose default handler writes every INFO and
    WARNING straight there.

    `--debug` must not relax this: it makes the FILE verbose, not the TUI
    unusable.
    """
    setup_logging(debug=debug, server=False)
    consoles = _console_handlers()
    assert consoles, "a console handler must exist (v4 has one)"
    for handler in consoles:
        assert handler.level == logging.CRITICAL, f"{handler!r} would paint over the TUI"


@pytest.mark.parametrize(
    ("debug", "expected"),
    [(False, logging.INFO), (True, logging.DEBUG)],
)
def test_setup_logging_server_mode_puts_the_log_on_the_console(debug, expected):
    """`-s` starts no TUI (`assemble`), so there is no curses display to
    protect and a foreground server -- or `docker logs` -- must not be silent.

    Deliberate v4 divergence: v4 pins the console to CRITICAL in every mode.
    """
    setup_logging(debug=debug, server=True)
    consoles = _console_handlers()
    assert consoles
    for handler in consoles:
        assert handler.level == expected


def test_setup_logging_server_console_shows_the_severity():
    """v4's `console` handler carries the bare `%(message)s` format, which
    drops the level from a stream an operator now reads as a log. Server mode
    promotes it to v4's own `standard` format."""
    from glances.logger import LOGGING_CFG

    setup_logging(debug=False, server=True)
    fmt = _console_handlers()[0].formatter
    assert fmt is not None
    assert fmt._fmt == LOGGING_CFG["formatters"]["standard"]["format"]
    assert "levelname" in fmt._fmt


def test_setup_logging_tui_mode_does_not_inherit_a_previous_server_console():
    """The handler object is shared across calls, so a server run followed by
    a TUI run in the same process must not leave the console verbose --
    `glances_logger()` re-applies the config, which resets it."""
    setup_logging(debug=True, server=True)
    assert _console_handlers()[0].level == logging.DEBUG
    setup_logging(debug=False, server=False)
    assert _console_handlers()[0].level == logging.CRITICAL


def test_setup_logging_writes_to_a_rotating_file_like_v4():
    """The real log goes to a rotating file, v4's single source of truth for
    where (XDG-aware) and how big (1 MB x 3)."""
    from logging.handlers import RotatingFileHandler

    from glances.logger import LOG_FILENAME

    setup_logging(debug=False)
    files = [h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)]
    assert len(files) == 1, logging.getLogger().handlers
    assert files[0].baseFilename == str(LOG_FILENAME)
    assert files[0].level == logging.DEBUG


def test_setup_logging_is_idempotent():
    """Called twice it must not stack a second copy of each handler -- a
    doubled file handler writes every record twice."""
    setup_logging(debug=False)
    first = list(logging.getLogger().handlers)
    setup_logging(debug=False)
    second = list(logging.getLogger().handlers)
    assert len(second) == len(first)


def test_setup_logging_resets_a_handler_a_harness_attached():
    """What `force=True` used to buy: a root handler attached by pytest (or
    any embedding harness) after import is dropped, so records do not leak to
    that harness's stream."""
    intruder = logging.StreamHandler()
    logging.getLogger().addHandler(intruder)
    setup_logging(debug=False)
    assert intruder not in logging.getLogger().handlers


# ----------------------------------------------------------- discover_plugins


def test_discover_plugins_finds_concrete_plugins(config):
    store = StatsStore()
    plugins = discover_plugins(store, config)
    names = {p.plugin_name for p in plugins}
    # Phase 1.1..1.3 shipped these; the test must continue to pass when
    # new plugins are added.
    assert {
        "system",
        "cpu",
        "mem",
        "memswap",
        "load",
        "network",
        "diskio",
        "fs",
        "sensors",
        "processcount",
        "percpu",
    }.issubset(names)


def test_discover_plugins_empty_when_no_modules(config, monkeypatch):
    """Simulate an empty plugins package: empty result is a *valid* state."""

    class _FakePkg:
        __path__ = []

    store = StatsStore()
    monkeypatch.setattr("glances.main._plugins_pkg", _FakePkg)
    plugins = discover_plugins(store, config)
    assert plugins == []


# ------------------------------------------------- discover_plugins / disable


def _config_with(tmp_path, monkeypatch, body: str) -> GlancesConfig:
    xdg_conf = tmp_path / "xdg" / "glances" / "glances.conf"
    xdg_conf.parent.mkdir(parents=True, exist_ok=True)
    xdg_conf.write_text(body)
    monkeypatch.setattr(GlancesConfig, "SYSTEM_CONFIG_PATH", tmp_path / "no-system.conf")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return GlancesConfig()


def test_discover_plugins_skips_disabled_plugin(tmp_path, monkeypatch):
    """`[<plugin>] disable=True` must keep the plugin from being built at all.

    Not merely from collecting: `ports` builds its scan list and starts a
    background thread in `__init__`, so gating inside `_grab_stats()`
    would be too late.
    """
    cfg = _config_with(tmp_path, monkeypatch, "[folders]\ndisable=True\n[ports]\ndisable=True\n")
    names = {p.plugin_name for p in discover_plugins(StatsStore(), cfg)}
    assert "folders" not in names
    assert "ports" not in names
    # ...while the rest of the registry is untouched.
    assert "cpu" in names


def test_discover_plugins_keeps_enabled_plugin(tmp_path, monkeypatch):
    cfg = _config_with(tmp_path, monkeypatch, "[folders]\ndisable=False\n[ports]\ndisable=False\n")
    names = {p.plugin_name for p in discover_plugins(StatsStore(), cfg)}
    assert {"folders", "ports"}.issubset(names)


def test_shipped_defaults_resolve_as_expected(config):
    """No user config at all -> each plugin's own default applies."""
    names = {p.plugin_name for p in discover_plugins(StatsStore(), config)}
    # Ship disabled (v4 `[<plugin>] disable=True`).
    assert names.isdisjoint({"connections", "npu", "vms"})
    # Ship enabled.
    assert {"folders", "ports", "cpu"}.issubset(names)


def test_is_disabled_reads_the_config_key(tmp_path, monkeypatch):
    from glances.plugins.connections.model import PluginModel as Connections
    from glances.plugins.folders.model import PluginModel as Folders

    cfg = _config_with(tmp_path, monkeypatch, "[connections]\ndisable=False\n[folders]\ndisable=True\n")
    assert Connections.is_disabled(cfg) is False
    assert Folders.is_disabled(cfg) is True


def test_discover_plugin_classes_lists_disabled_plugins_too(config):
    """The class catalogue must stay complete: issue #3548 (runtime toggle)
    needs a way to instantiate a plugin that was disabled at startup."""
    catalogue = {cls.plugin_name for _, cls in discover_plugin_classes()}
    assert {"connections", "npu", "vms", "folders", "ports"}.issubset(catalogue)


def test_discover_plugins_skips_broken_module(config, monkeypatch, caplog):
    import types as _types

    class _FakeModuleInfo:
        def __init__(self, name):
            self.name = name
            self.ispkg = True

    class _FakePkg:
        __path__ = ["unused"]

    def fake_iter_modules(_paths):
        return [_FakeModuleInfo("brokenplug")]

    def fake_import_module(name):
        if name == "glances.plugins.brokenplug.model":
            raise RuntimeError("boom")
        return _types.ModuleType(name)

    monkeypatch.setattr("glances.main._plugins_pkg", _FakePkg)
    monkeypatch.setattr("glances.main.pkgutil.iter_modules", fake_iter_modules)
    monkeypatch.setattr("glances.main.importlib.import_module", fake_import_module)

    with caplog.at_level(logging.WARNING):
        plugins = discover_plugins(StatsStore(), config)
    assert plugins == []
    assert any("import of" in rec.message and "failed" in rec.message for rec in caplog.records)


# ----------------------------------------------------------- set-password


def test_cli_set_password_round_trip(monkeypatch, capsys):
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "hunter2")
    rc = cli_set_password()
    out = capsys.readouterr().out
    assert rc == 0
    assert "[outputs] password" in out
    # The printed line has the form salt$hex — verify_password accepts it.
    hash_line = next(line for line in out.splitlines() if "$" in line and " " not in line)
    from glances.security import verify_password

    assert verify_password("hunter2", hash_line) is True


def test_cli_set_password_mismatch(monkeypatch, capsys):
    inputs = iter(["abc", "xyz"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(inputs))
    rc = cli_set_password()
    err = capsys.readouterr().err
    assert rc == 1
    assert "do not match" in err


def test_cli_set_password_empty(monkeypatch, capsys):
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "")
    rc = cli_set_password()
    err = capsys.readouterr().err
    assert rc == 1
    assert "Empty" in err


def test_cli_set_password_keyboard_interrupt(monkeypatch, capsys):
    def _interrupt(prompt=""):
        raise KeyboardInterrupt

    monkeypatch.setattr("getpass.getpass", _interrupt)
    rc = cli_set_password()
    assert rc == 1
    assert "Aborted" in capsys.readouterr().err


# ----------------------------------------------------------- assemble


def test_disable_config_exec_defaults_to_false():
    assert build_parser().parse_args([]).disable_config_exec is False


def test_disable_config_exec_flag_parses():
    assert build_parser().parse_args(["--disable-config-exec"]).disable_config_exec is True


@pytest.mark.skipif(importlib.util.find_spec("chevron") is None, reason="chevron is not installed (optional)")
def test_disable_config_exec_flag_hardens_the_shell_action(config):
    """CVE-2026-68519: the flag must reach the on-alert action commands.

    Checked through `assemble()` (not the parser) because the flag travels via
    the config overlay — the same mechanism as `--api-doc` / `--enable-mcp`.
    """
    args = build_parser().parse_args(["-s", "--disable-config-exec"])
    _, scheduler, _, _, _tui = assemble(args, config)
    assert scheduler.alerts.actions["action"].allow_operators() is False


@pytest.mark.parametrize("mode", [["--issue"], ["--fetch"]])
@pytest.mark.parametrize("flag", [[], ["--disable-config-exec"]])
def test_disable_config_exec_holds_under_issue_and_fetch(mode, flag, tmp_path):
    """Audit M4 (CVE-2026-53925): `--issue` and `--fetch` build the AMPs too.

    The flag used to be applied by `assemble()` only, which neither mode
    reaches: an AMP's `>` redirect wrote its file anyway. Without the flag the
    redirect is honoured, which proves the AMP did run.
    """
    canary = tmp_path / "written"
    conf = tmp_path / "glances.conf"
    conf.write_text(f"[amps]\ndisable=False\n[amp_probe]\nenable=true\nrefresh=1\ncommand=echo x > {canary}\n")
    subprocess.run(
        [sys.executable, "-m", "glances.main", "-C", str(conf), *flag, *mode],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert canary.exists() is not bool(flag)


@pytest.mark.skipif(importlib.util.find_spec("chevron") is None, reason="chevron is not installed (optional)")
def test_shell_action_allows_operators_without_the_flag(config):
    args = build_parser().parse_args(["-s"])
    _, scheduler, _, _, _tui = assemble(args, config)
    assert scheduler.alerts.actions["action"].allow_operators() is True


def test_fs_free_space_flag_overlays_the_config(config):
    """`--fs-free-space` (v4 `main.py:832` config fallback, design §5.4) is
    merged into `[fs] free_space` via the same overlay mechanism as
    `--disable-config-exec` — the fs plugin only ever reads its own config
    section, never `args`."""
    args = build_parser().parse_args(["-s", "--fs-free-space"])
    assemble(args, config)
    assert config._merged.get("fs", {}).get("free_space") is True


def test_fs_free_space_config_untouched_without_the_flag(config):
    args = build_parser().parse_args(["-s"])
    assemble(args, config)
    assert config._merged.get("fs", {}).get("free_space") is None


def test_assemble_shares_one_history_store_across_plugins(config):
    """Design 2026-09-26 §5.2/§5.4: one store, sized by `[global] history_size`."""
    from glances.history import HistoryStore

    _app, scheduler, _host, _port, _tui = assemble(build_parser().parse_args(["--quiet"]), config)
    stores = {id(entry.plugin.history) for entry in scheduler._entries}
    assert len(stores) == 1
    history = scheduler._entries[0].plugin.history
    assert isinstance(history, HistoryStore) and history.size == 1200


def test_disable_history_attaches_no_store(config):
    _app, scheduler, _host, _port, _tui = assemble(build_parser().parse_args(["--quiet", "--disable-history"]), config)
    assert all(entry.plugin.history is None for entry in scheduler._entries)


def test_history_size_zero_attaches_no_store(config):
    config._merged.setdefault("global", {})["history_size"] = "0"
    _app, scheduler, _host, _port, _tui = assemble(build_parser().parse_args(["--quiet"]), config)
    assert all(entry.plugin.history is None for entry in scheduler._entries)


def test_assemble_resolves_bind_and_port_from_cli(config):
    args = build_parser().parse_args(["-s", "--bind", "0.0.0.0", "--port", "1234"])
    app, scheduler, host, port, _tui = assemble(args, config)
    assert host == "0.0.0.0"
    assert port == 1234
    # Scheduler picks up the plugins; app exposes them via registry.
    assert len(scheduler._entries) > 0
    assert app is not None and app.state.plugins  # at least one plugin registered


def test_assemble_resolves_bind_and_port_from_config(config, monkeypatch):
    monkeypatch.setenv("GLANCES_OUTPUTS__BIND_ADDRESS", "10.0.0.1")
    monkeypatch.setenv("GLANCES_OUTPUTS__PORT", "9999")
    cfg = GlancesConfig()
    args = build_parser().parse_args(["-s"])
    _, _, host, port, _tui = assemble(args, cfg)
    assert host == "10.0.0.1"
    assert port == 9999


def test_assemble_falls_back_to_defaults(config):
    args = build_parser().parse_args(["-s"])
    _, _, host, port, _tui = assemble(args, config)
    assert host == "127.0.0.1"
    assert port == 61208


def test_assemble_wires_alerts_into_scheduler(config):
    args = build_parser().parse_args(["-s"])
    _, scheduler, _, _, _tui = assemble(args, config)
    assert scheduler.alerts is not None


def test_assemble_api_doc_cli_override(config):
    args = build_parser().parse_args(["-s", "--no-api-doc"])
    app, _, _, _, _tui = assemble(args, config)
    # /docs disabled → no Swagger route on the app.
    assert app is not None
    routes = [getattr(r, "path", None) for r in app.routes]
    assert "/docs" not in routes


# ---------------------------------------------------------------- mode dispatch (G2)


def test_assemble_default_mode_builds_no_app(config):
    """Without -s, assemble() does not build a FastAPI app (TUI-only mode)."""
    args = build_parser().parse_args([])
    app, scheduler, _host, _port, tui = assemble(args, config)
    assert app is None
    assert tui is not None
    # Scheduler is still wired — the TUI needs it.
    assert scheduler is not None


def test_assemble_server_mode_skips_tui(config):
    """With -s, assemble() returns tui=None (headless per design alignment #1)."""
    args = build_parser().parse_args(["-s"])
    app, _scheduler, _host, _port, tui = assemble(args, config)
    assert app is not None
    assert tui is None


def test_assemble_server_mode_plus_no_tui_is_idempotent(config):
    """-s --quiet behaves like -s (TUI already off in server mode)."""
    args = build_parser().parse_args(["-s", "--quiet"])
    app, _scheduler, _host, _port, tui = assemble(args, config)
    assert app is not None
    assert tui is None


def test_assemble_default_mode_no_tui_disables_everything(config):
    """Default mode + --no-tui: no app AND no tui (scheduler-only, useful for test rigs)."""
    args = build_parser().parse_args(["--no-tui"])
    app, _scheduler, _host, _port, tui = assemble(args, config)
    assert app is None
    assert tui is None


# ---------------------------------------------------------------- MCP overlay (G3-MCP Task 3)


def _has_mcp_mount(app) -> bool:
    from starlette.routing import Mount

    return any(isinstance(r, Mount) and r.path == "/mcp" for r in app.routes)


def test_assemble_server_without_enable_mcp_does_not_mount(config):
    """``-s`` alone: REST API up, but no /mcp mount."""
    args = build_parser().parse_args(["-s"])
    app, _scheduler, _host, _port, _tui = assemble(args, config)
    assert app is not None
    assert not _has_mcp_mount(app)


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp is not installed (optional)")
def test_assemble_propagates_enable_mcp_overlay(config):
    """``-s --enable-mcp``: the CLI flag flips ``[outputs] enable_mcp`` and
    ``attach_mcp`` mounts /mcp."""
    args = build_parser().parse_args(["-s", "--enable-mcp"])
    app, _scheduler, _host, _port, _tui = assemble(args, config)
    assert app is not None
    # The CLI overlay must have set the config gate.
    assert config.get("outputs", "enable_mcp", False) is True
    # And attach_mcp must have honoured it.
    assert _has_mcp_mount(app)


# ----------------------------------------------------------- serve


def test_serve_stops_scheduler_after_uvicorn_returns(config):
    args = build_parser().parse_args(["-s"])
    app, scheduler, host, port, tui = assemble(args, config)

    with patch("uvicorn.Server") as MockServer:
        instance = MockServer.return_value
        instance.serve = AsyncMock(return_value=None)
        # Replace the loops so the test doesn't run real psutil-driven
        # plugin cycles. run_forever returns immediately; stop is a no-op
        # we observe to confirm cleanup is invoked.
        scheduler.run_forever = AsyncMock(return_value=None)  # type: ignore[method-assign]
        scheduler.stop = AsyncMock(return_value=None)  # type: ignore[method-assign]

        asyncio.run(serve(args, app, scheduler, host, port, tui))

        instance.serve.assert_awaited_once()
        scheduler.stop.assert_awaited()


# ----------------------------------------------------------- TLS (audit B-4)


def _outputs(config, **keys):
    config._merged.setdefault("outputs", {}).update(keys)
    return config


def test_no_ssl_file_means_plain_http(config):
    assert server_ssl_options(config) == {}


def test_both_ssl_files_are_handed_to_uvicorn(config, tmp_path):
    key, cert = tmp_path / "k.pem", tmp_path / "c.pem"
    key.write_text("k")
    cert.write_text("c")
    options = server_ssl_options(
        _outputs(config, ssl_keyfile=str(key), ssl_certfile=str(cert), ssl_keyfile_password="kfp")
    )
    assert options == {"ssl_keyfile": str(key), "ssl_certfile": str(cert), "ssl_keyfile_password": "kfp"}


@pytest.mark.parametrize("keys", [{"ssl_keyfile": "k.pem"}, {"ssl_certfile": "c.pem"}])
def test_one_ssl_file_without_the_other_stops_the_start(config, keys):
    """Never fall back to cleartext HTTP when the operator asked for TLS."""
    with pytest.raises(SystemExit) as exc:
        server_ssl_options(_outputs(config, **keys))
    assert exc.value.code == 2


def test_an_unreadable_ssl_file_stops_the_start(config, tmp_path):
    cert = tmp_path / "c.pem"
    cert.write_text("c")
    with pytest.raises(SystemExit) as exc:
        server_ssl_options(_outputs(config, ssl_keyfile=str(tmp_path / "missing.pem"), ssl_certfile=str(cert)))
    assert exc.value.code == 2


def test_serve_hands_the_ssl_options_to_uvicorn(config):
    args = build_parser().parse_args(["-s"])
    app, scheduler, host, port, tui = assemble(args, config)
    scheduler.run_forever = AsyncMock(return_value=None)  # type: ignore[method-assign]
    scheduler.stop = AsyncMock(return_value=None)  # type: ignore[method-assign]
    ssl = {"ssl_keyfile": "k.pem", "ssl_certfile": "c.pem"}
    with patch("uvicorn.Config") as MockConfig, patch("uvicorn.Server") as MockServer:
        MockServer.return_value.serve = AsyncMock(return_value=None)
        asyncio.run(serve(args, app, scheduler, host, port, tui, ssl))
    assert MockConfig.call_args.kwargs["ssl_keyfile"] == "k.pem"
    assert MockConfig.call_args.kwargs["ssl_certfile"] == "c.pem"


def test_proxy_headers_are_ignored_unless_the_proxies_are_named(config):
    """Audit 2026-10-17, A1: uvicorn trusted X-Forwarded-For from loopback by default."""
    assert server_proxy_options(config) == {"proxy_headers": False, "server_header": False}
    options = server_proxy_options(_outputs(config, forwarded_allow_ips="10.0.0.1, 10.0.0.2"))
    assert options == {"proxy_headers": True, "server_header": False, "forwarded_allow_ips": "10.0.0.1, 10.0.0.2"}


def test_serve_hands_the_proxy_options_to_uvicorn(config):
    args = build_parser().parse_args(["-s"])
    app, scheduler, host, port, tui = assemble(args, config)
    scheduler.run_forever = AsyncMock(return_value=None)  # type: ignore[method-assign]
    scheduler.stop = AsyncMock(return_value=None)  # type: ignore[method-assign]
    with patch("uvicorn.Config") as MockConfig, patch("uvicorn.Server") as MockServer:
        MockServer.return_value.serve = AsyncMock(return_value=None)
        asyncio.run(serve(args, app, scheduler, host, port, tui))
    assert MockConfig.call_args.kwargs["proxy_headers"] is False
    assert MockConfig.call_args.kwargs["server_header"] is False


def test_serve_tui_mode_does_not_instantiate_uvicorn(config):
    """Default mode (no -s): serve() must NOT build a uvicorn.Server."""
    args = build_parser().parse_args(["--no-tui"])
    app, scheduler, host, port, tui = assemble(args, config)
    # Sanity: assemble produced no FastAPI app.
    assert app is None

    scheduler.run_forever = AsyncMock(return_value=None)  # type: ignore[method-assign]
    scheduler.stop = AsyncMock(return_value=None)  # type: ignore[method-assign]

    with patch("uvicorn.Server") as MockServer:
        asyncio.run(serve(args, app, scheduler, host, port, tui))
        # The bind-no-socket contract: uvicorn.Server must never be
        # instantiated in TUI mode — otherwise it could open a port.
        MockServer.assert_not_called()

    scheduler.stop.assert_awaited()


def test_importing_main_does_not_pull_the_web_stack():
    """The web stack must stay behind a lazy import.

    `uvicorn` and `glances.webserver` are only reachable from the
    ``args.server`` branches. Importing them at module level cost the TUI
    ~10.8 MB of RSS and ~0.2s of startup CPU for code it never runs.
    Checked in a subprocess: another test in this session may already have
    imported FastAPI, which would mask the regression here.

    `anyio` and `jwt` come with the `[web]` extra only: importing them from
    `glances.security` at module level broke `glances` in a venv with no
    extra (5.0.0rc1, `ModuleNotFoundError: No module named 'anyio'`).
    """
    code = (
        "import glances.main, sys;"
        "print(sorted(m for m in ('anyio', 'fastapi', 'jwt', 'pydantic', 'starlette', 'uvicorn') if m in sys.modules))"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]"


def test_missing_server_dependencies_exit_with_install_hint(monkeypatch, caplog):
    def missing_webserver(module_name):
        raise ModuleNotFoundError("No module named 'fastapi'", name="fastapi")

    monkeypatch.setattr("glances.main.importlib.import_module", missing_webserver)
    with caplog.at_level(logging.CRITICAL), pytest.raises(SystemExit) as excinfo:
        _load_server_webserver()

    assert excinfo.value.code == 2
    assert "fastapi" in caplog.text
    assert "pip install 'glances[server]'" in caplog.text


# ----------------------------------------------------------- main


def test_the_browser_password_prompt_names_the_address_and_warns_of_clear_http(monkeypatch, capsys):
    """Audit A7: `Password for glances@prod-db:` reads the same for the
    configured server and for a Zeroconf announcement claiming its name."""
    from glances.main import _ask_browser_password
    from glances.servers_list import ServerEntry

    prompts = []
    monkeypatch.setattr("getpass.getpass", lambda prompt="": prompts.append(prompt) or "pw")

    discovered = ServerEntry(name="192.168.1.66", port=61208, alias="prod-db", source="zeroconf")
    assert _ask_browser_password(discovered, "glances") == "pw"
    assert prompts[-1] == "Password for glances@prod-db (192.168.1.66:61208, http): "
    assert capsys.readouterr().err == "Warning: the password is sent over clear HTTP to 192.168.1.66:61208\n"

    static_https = ServerEntry(name="https://glances.example.com", port=61208)
    _ask_browser_password(static_https, "glances")
    assert prompts[-1] == "Password for glances@https://glances.example.com (glances.example.com:61208, https): "
    assert capsys.readouterr().err == ""

    monkeypatch.setattr("getpass.getpass", lambda prompt="": "")
    assert _ask_browser_password(static_https, "glances") is None, "an empty answer is no password"


def test_main_dispatches_to_set_password(monkeypatch):
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "")  # empty → exit 1
    rc = main(["--set-password"])
    assert rc == 1


def test_main_exits_2_on_unloadable_config(tmp_path, monkeypatch, caplog):
    """An unparsable config file stops Glances before anything is assembled —
    starting without it would drop `[outputs] password` and expose the API."""
    bad = tmp_path / "bad.conf"
    bad.write_text("[outputs]\npassword = secret\n[outputs]\n")
    # setup_logging() re-applies the root config, detaching caplog's handler.
    monkeypatch.setattr("glances.main.setup_logging", lambda debug, server=False: None)
    with patch("glances.main.assemble") as assemble_mock, caplog.at_level(logging.CRITICAL):
        with pytest.raises(SystemExit) as excinfo:
            main(["-C", str(bad), "-s"])
    assert excinfo.value.code == 2
    assemble_mock.assert_not_called()
    assert any(rec.levelno == logging.CRITICAL and "bad.conf" in rec.getMessage() for rec in caplog.records)


# ---------------------------------------------------------------- TUI wiring


def test_parser_accepts_no_tui_flag():
    args = build_parser().parse_args(["--no-tui"])
    assert args.no_tui is True


def test_parser_tui_defaults_to_enabled():
    args = build_parser().parse_args([])
    assert args.no_tui is False


def test_parser_percpu_defaults_to_false():
    args = build_parser().parse_args([])
    assert args.percpu is False


def test_parser_percpu_can_be_enabled():
    args = build_parser().parse_args(["--percpu"])
    assert args.percpu is True


def test_parser_full_quicklook_defaults_to_false():
    args = build_parser().parse_args([])
    assert args.full_quicklook is False


def test_parser_full_quicklook_can_be_enabled():
    args = build_parser().parse_args(["--full-quicklook"])
    assert args.full_quicklook is True


def test_assemble_builds_tui_when_enabled(config):
    """assemble() returns a Tui instance when --no-tui is not set."""
    args = build_parser().parse_args([])
    app, scheduler, host, port, tui = assemble(args, config)
    assert tui is not None


def test_assemble_skips_tui_when_no_tui(config):
    """assemble() returns None for the tui slot when --no-tui is set."""
    args = build_parser().parse_args(["--no-tui"])
    app, scheduler, host, port, tui = assemble(args, config)
    assert tui is None


def _tui_args(**overrides):
    """Build an args namespace for assemble(), seeded from the real parser.

    ``--disable-unicode`` is not a v5 parser flag (it lives on v4's parser,
    glances/main.py:658, and reaches v5 via getattr) so it cannot be set
    through parse_args — it is set directly as an attribute override.
    """
    args = build_parser().parse_args([])
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def test_assemble_forwards_disable_unicode_to_the_tui(config, monkeypatch):
    """`--disable-unicode` reaches the TUI, otherwise the alert glyphs ignore it.

    ``_Tui`` is a *local* import inside ``assemble()`` (curses is only
    needed for the TUI branch), so the patch target is the real class in
    ``glances_curses`` — patching a ``glances.main._Tui`` module
    attribute would not reach the local binding.
    """
    captured = {}

    class _FakeTui:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("glances.outputs.glances_curses.Tui", _FakeTui)
    args = _tui_args(disable_unicode=True)
    assemble(args, config)
    assert captured["disable_unicode"] is True


def test_assemble_forwards_programs_to_the_tui(config, monkeypatch):
    """`--programs` reaches the TUI constructor, otherwise the terminal would
    start in the threads view while the browser (reading `/api/5/args`)
    starts in the programs view — same defect class as the sort key, other
    surface. See ``test_tui_cli_flag_seeds_programs_view`` in
    test_curses.py for the ``ViewState`` seeding this kwarg feeds."""
    captured = {}

    class _FakeTui:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("glances.outputs.glances_curses.Tui", _FakeTui)
    args = build_parser().parse_args(["--programs"])
    assemble(args, config)
    assert captured["programs"] is True


def test_assemble_forwards_programs_default_false_to_the_tui(config, monkeypatch):
    captured = {}

    class _FakeTui:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("glances.outputs.glances_curses.Tui", _FakeTui)
    args = build_parser().parse_args([])
    assemble(args, config)
    assert captured["programs"] is False


@pytest.mark.parametrize("programs_flag", [[], ["--programs"]])
def test_tui_programs_kwarg_matches_the_rest_args_endpoint(config, monkeypatch, programs_flag):
    """`--programs` is pinned on each side separately: the TUI's ``ViewState``
    seeding (this kwarg) and the WebUI's exclusivity logic (`serverArgs.programs`,
    read from `/api/5/args`). Nothing fails if one side is wired and the other
    is not -- exactly the defect that had to be caught by hand during G9-9B.
    Two `assemble()` calls (server mode has no TUI; TUI mode has no `app`,
    see its docstring) built from CLI args that agree on everything but
    `-s`, so both sides trace back to the same `--programs` flag."""
    from glances.routes import _redact_args

    captured = {}

    class _FakeTui:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("glances.outputs.glances_curses.Tui", _FakeTui)
    tui_args = build_parser().parse_args(programs_flag)
    assemble(tui_args, config)

    server_args = build_parser().parse_args(["-s", *programs_flag])
    app, _scheduler, _host, _port, _tui = assemble(server_args, config)
    published = _redact_args(app.state.args)["programs"]

    assert captured["programs"] == published, f"TUI kwarg {captured['programs']!r} != /api/5/args {published!r}"


def test_assemble_registry_excludes_non_display_plugins(config, monkeypatch):
    """The TUI registry skips plugins with DISPLAY_IN_TUI=False; REST keeps all."""
    from glances.plugins.plugin.base import GlancesPluginBase

    class _Shown(GlancesPluginBase):
        plugin_name = "shown_probe"
        IS_COLLECTION = False
        DISPLAY_IN_TUI = True

        async def _grab_stats(self):
            return {}

    class _Hidden(GlancesPluginBase):
        plugin_name = "hidden_probe"
        IS_COLLECTION = False
        DISPLAY_IN_TUI = False

        async def _grab_stats(self):
            return {}

    store = StatsStore()
    fakes = [_Shown(store, config), _Hidden(store, config)]
    monkeypatch.setattr("glances.main.discover_plugins", lambda *a, **k: fakes)

    args = build_parser().parse_args([])  # TUI mode (no -s)
    _app, _scheduler, _host, _port, tui = assemble(args, config)

    registry_names = [name for name, _is_coll in tui.registry]
    assert "shown_probe" in registry_names
    assert "hidden_probe" not in registry_names


def test_assemble_tui_registry_shows_displayables_hides_rest_only(config):
    """End-to-end: the real discovered plugins route correctly.

    Displayed trivials (uptime/system/now) appear in the TUI registry;
    REST-only trivials (core/version/psutilversion) do not. All six are
    still discovered (served via REST)."""
    from glances.main import discover_plugins

    store = StatsStore()
    all_names = {p.plugin_name for p in discover_plugins(store, config)}
    for name in ("uptime", "system", "now", "core", "version", "psutilversion"):
        assert name in all_names, f"{name} not discovered"

    args = build_parser().parse_args([])  # TUI mode
    _app, _scheduler, _host, _port, tui = assemble(args, config)
    registry_names = {name for name, _ in tui.registry}
    for name in ("uptime", "system", "now"):
        assert name in registry_names
    for name in ("core", "version", "psutilversion"):
        assert name not in registry_names


# ------------------------------------------------------ apply_plugin_flags


def test_apply_plugin_flags_disable_sets_overlay(config):
    args = build_parser().parse_args(["--disable-plugin", "cpu,mem"])
    apply_plugin_flags(args, config)
    assert config._merged["cpu"]["disable"] is True
    assert config._merged["mem"]["disable"] is True
    # exactly those two — nothing else got a 'disable' key written.
    for section, opts in config._merged.items():
        if section not in ("cpu", "mem"):
            assert "disable" not in opts


def test_apply_plugin_flags_enable_flips_disabled_by_default(config):
    args = build_parser().parse_args(["--enable-plugin", "npu"])
    apply_plugin_flags(args, config)
    assert config._merged["npu"]["disable"] is False


def test_apply_plugin_flags_enable_wins_on_conflict(config):
    args = build_parser().parse_args(["--disable-plugin", "cpu", "--enable-plugin", "cpu"])
    apply_plugin_flags(args, config)
    assert config._merged["cpu"]["disable"] is False


def test_apply_plugin_flags_disable_all_enable_cpu_leaves_only_cpu(config):
    args = build_parser().parse_args(["--disable-plugin", "all", "--enable-plugin", "cpu"])
    apply_plugin_flags(args, config)
    names = {p.plugin_name for p in discover_plugins(StatsStore(), config)}
    assert names == {"cpu"}


def test_apply_plugin_flags_disable_all_without_enable_exits_2(config):
    args = build_parser().parse_args(["--disable-plugin", "all"])
    with pytest.raises(SystemExit) as excinfo:
        apply_plugin_flags(args, config)
    assert excinfo.value.code == 2


def test_apply_plugin_flags_unknown_disable_name_exits_2_untouched(config):
    args = build_parser().parse_args(["--disable-plugin", "cpu,bogusplugin"])
    with pytest.raises(SystemExit) as excinfo:
        apply_plugin_flags(args, config)
    assert excinfo.value.code == 2
    # Nothing applied before the exit — validation happens for both lists first.
    assert config._merged.get("cpu", {}).get("disable") is None


def test_apply_plugin_flags_unknown_enable_name_exits_2(config):
    args = build_parser().parse_args(["--enable-plugin", "cpuu"])
    with pytest.raises(SystemExit) as excinfo:
        apply_plugin_flags(args, config)
    assert excinfo.value.code == 2


def test_apply_plugin_flags_disabling_processcount_disables_processlist(config):
    args = build_parser().parse_args(["--disable-plugin", "processcount"])
    apply_plugin_flags(args, config)
    assert config._merged["processcount"]["disable"] is True
    assert config._merged["processlist"]["disable"] is True


def test_apply_plugin_flags_enabling_processlist_forces_processcount_enabled(config):
    args = build_parser().parse_args(["--enable-plugin", "processlist"])
    apply_plugin_flags(args, config)
    assert config._merged["processlist"]["disable"] is False
    assert config._merged["processcount"]["disable"] is False


def test_apply_plugin_flags_absent_flags_leave_overlay_untouched(config):
    args = build_parser().parse_args([])
    apply_plugin_flags(args, config)
    for opts in config._merged.values():
        assert "disable" not in opts


# --------------------------------------------- apply_plugin_flags: 'all' coupling (FIX 3)


def test_apply_plugin_flags_disable_all_enable_processlist(config):
    """'all' + --enable-plugin processlist must actually enable processlist.

    Regression: the coupling branch used to key off processcount's
    'all'-expanded disable=True and re-disable processlist AFTER the enable
    pass, no matter what the user asked for.
    """
    args = build_parser().parse_args(["--disable-plugin", "all", "--enable-plugin", "processlist"])
    apply_plugin_flags(args, config)
    assert config._merged["processcount"]["disable"] is False
    assert config._merged["processlist"]["disable"] is False
    # programlist was not explicitly enabled — stays disabled from the 'all' expansion.
    assert config._merged["programlist"]["disable"] is True


def test_apply_plugin_flags_disable_all_enable_programlist(config):
    args = build_parser().parse_args(["--disable-plugin", "all", "--enable-plugin", "programlist"])
    apply_plugin_flags(args, config)
    assert config._merged["processcount"]["disable"] is False
    assert config._merged["programlist"]["disable"] is False
    assert config._merged["processlist"]["disable"] is True


def test_apply_plugin_flags_explicit_processcount_disable_still_cascades(config):
    """An explicit (non-'all') --disable-plugin processcount still cascades to processlist.

    Same scenario as ``test_apply_plugin_flags_disabling_processcount_disables_processlist``
    above — kept here too as one of the four FIX 3 cases the task asks to cover explicitly.
    """
    args = build_parser().parse_args(["--disable-plugin", "processcount"])
    apply_plugin_flags(args, config)
    assert config._merged["processcount"]["disable"] is True
    assert config._merged["processlist"]["disable"] is True


# ------------------------------------- `-f` / `--process-filter` (2.X-b4)


@pytest.fixture
def clean_filter(monkeypatch):
    from glances.filter import GlancesFilter
    from glances.processes import glances_processes

    monkeypatch.setattr(glances_processes, "_filter", GlancesFilter(), raising=False)
    return glances_processes


@pytest.mark.parametrize("flag", ["-f", "--process-filter"])
def test_the_process_filter_flag_parses_under_both_spellings(flag):
    """v4's own spelling (`main.py:513-519`)."""
    assert build_parser().parse_args([flag, ".*python.*"]).process_filter == ".*python.*"


def test_the_process_filter_reaches_the_engine_in_tui_mode(clean_filter, config):
    """The same property the `ENTER` hotkey writes — one filter, two ways to
    set it."""
    args = build_parser().parse_args(["-f", ".*python.*"])
    assemble(args, config)
    assert clean_filter.process_filter == ".*python.*"


def test_no_flag_leaves_the_engine_unfiltered(clean_filter, config):
    assemble(build_parser().parse_args([]), config)
    assert clean_filter.process_filter is None


def test_the_process_filter_is_not_applied_in_server_mode(clean_filter, config):
    """`glances_processes.process_filter` is global to the process, so a
    server-wide filter would silently narrow what EVERY REST client sees. v4
    refuses it outside standalone for the same reason
    (`main.py:150-152`)."""
    args = build_parser().parse_args(["-s", "-f", ".*python.*"])
    assemble(args, config)
    assert clean_filter.process_filter is None


def test_an_invalid_pattern_from_the_command_line_is_logged(clean_filter, config, caplog):
    """`GlancesFilter` swallows the compile error and sets the filter to None
    (`glances/filter.py:141-145`); on the command line there is no popup to
    show, so the log is the only place left to say it."""
    args = build_parser().parse_args(["-f", "[unterminated"])
    with caplog.at_level(logging.ERROR):
        assemble(args, config)

    assert clean_filter.process_filter is None
    assert any("process-filter" in record.message for record in caplog.records)


# ------------------------------------------------ --process-focus (v4 main.py:521-527)


@pytest.fixture
def clean_focus(monkeypatch):
    from glances.filter import GlancesFilterList
    from glances.processes import glances_processes

    monkeypatch.setattr(glances_processes, "_filter_focus", GlancesFilterList(), raising=False)
    return glances_processes


def _focus(engine) -> list[str]:
    return [f.filter for f in engine.process_focus]


def test_the_process_focus_reaches_the_engine_in_tui_mode(clean_focus, config):
    assemble(build_parser().parse_args(["--process-focus", ".*python.*,firefox"]), config)
    assert _focus(clean_focus) == [".*python.*", "firefox"]


def test_the_config_focus_applies_without_the_flag(clean_focus, tmp_path, monkeypatch):
    """`[processlist] focus` (v4 `processlist/__init__.py:253-256`)."""
    config = _config_with(tmp_path, monkeypatch, "[processlist]\nfocus=.*firefox.*,.*python.*\n")
    assemble(build_parser().parse_args([]), config)
    assert _focus(clean_focus) == [".*firefox.*", ".*python.*"]


def test_the_flag_replaces_the_config_focus_rather_than_widening_it(clean_focus, tmp_path, monkeypatch):
    """`GlancesFilterList.filter`'s setter replaces the list (filter.py:39-48)."""
    config = _config_with(tmp_path, monkeypatch, "[processlist]\nfocus=.*firefox.*\n")
    assemble(build_parser().parse_args(["--process-focus", "sshd"]), config)
    assert _focus(clean_focus) == ["sshd"]


def test_the_process_focus_is_not_applied_in_server_mode(clean_focus, config):
    """Process-global, like `-f`: a server-wide focus would narrow every client."""
    assemble(build_parser().parse_args(["-s", "--process-focus", "sshd"]), config)
    assert _focus(clean_focus) == []


# ------------------------------------------------ v4 short aliases and simple flags


@pytest.mark.parametrize(
    ("argv", "dest", "value"),
    [
        (["-B", "0.0.0.0"], "bind", "0.0.0.0"),
        (["-p", "8080"], "port", 8080),
        (["-w"], "server", True),
        (["--webserver"], "server", True),
        (["-q"], "no_tui", True),
        (["-1"], "percpu", True),
        (["--per-cpu"], "percpu", True),
        (["-4"], "full_quicklook", True),
        (["-6"], "meangpu", True),
        (["-t", "5"], "time", 5.0),
        (["--time", "0.5"], "time", 0.5),
        (["--strftime", "%H:%M"], "strftime_format", "%H:%M"),
        (["--diskio-iops"], "diskio_iops", True),
        (["--process-long-name"], "process_short_name", False),
        (["--process-short-name"], "process_short_name", True),
        ([], "process_short_name", True),
    ],
)
def test_v4_spellings_parse_onto_the_same_destination(argv, dest, value):
    assert getattr(build_parser().parse_args(argv), dest) == value


def test_short_version_flag_prints_the_version(capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["-V"])
    assert "Glances" in capsys.readouterr().out


def test_time_flag_overlays_the_global_refresh(config):
    """`-t` is v4's refresh rate; v5 keeps that in `[global] refresh`, which
    the scheduler and the TUI cadence both resolve first."""
    assemble(build_parser().parse_args(["-s", "-t", "7"]), config)
    assert config._merged["global"]["refresh"] == 7.0


def test_a_non_positive_time_is_ignored(config, caplog):
    with caplog.at_level(logging.WARNING):
        assemble(build_parser().parse_args(["-s", "-t", "0"]), config)
    assert "refresh" not in config._merged.get("global", {})
    assert any("-t/--time" in r.message for r in caplog.records)


def test_strftime_flag_overlays_the_config_and_reaches_the_now_plugin(config):
    _app, scheduler, *_ = assemble(build_parser().parse_args(["-s", "--strftime", "%H:%M"]), config)
    assert config._merged["global"]["strftime_format"] == "%H:%M"
    now = next(e.plugin for e in scheduler._entries if e.plugin.plugin_name == "now")
    assert now._strftime == "%H:%M"


# ------------------------------------------------ startup flags seeding existing toggles


@pytest.mark.parametrize(
    ("argv", "dest"),
    [
        (["-2"], "disable_left_sidebar"),
        (["--disable-left-sidebar"], "disable_left_sidebar"),
        (["-3"], "disable_quicklook"),
        (["-5"], "disable_top"),
        (["--disable-process"], "disable_process"),
        (["--light"], "enable_light"),
        (["--enable-light"], "enable_light"),
        (["--enable-irq"], "enable_irq"),
        (["-0"], "load_irix"),
        (["--disable-irix"], "load_irix"),
        (["--hide-kernel-threads"], "no_kernel_threads"),
        (["--diskio-show-ramfs"], "diskio_show_ramfs"),
        (["--disable-bold"], "disable_bold"),
        (["--disable-bg"], "disable_bg"),
        (["--disable-separator"], "disable_separator"),
    ],
)
def test_v4_startup_flags_parse(argv, dest):
    assert getattr(build_parser().parse_args(argv), dest) is True
    assert getattr(build_parser().parse_args([]), dest) is False


def test_enable_irq_is_enable_plugin_irq(config):
    args = build_parser().parse_args(["-s", "--enable-irq"])
    apply_plugin_flags(args, config)
    assert config._merged["irq"]["disable"] is False


def test_enable_irq_composes_with_enable_plugin(config):
    args = build_parser().parse_args(["-s", "--enable-irq", "--enable-plugin", "sensors"])
    apply_plugin_flags(args, config)
    assert config._merged["irq"]["disable"] is False
    assert config._merged["sensors"]["disable"] is False


def test_diskio_show_ramfs_overlays_the_config(config):
    assemble(build_parser().parse_args(["-s", "--diskio-show-ramfs"]), config)
    assert config._merged["diskio"]["show_ramfs"] is True


@pytest.mark.skipif(sys.platform.startswith("win"), reason="kernel threads are a POSIX notion")
def test_hide_kernel_threads_reaches_the_engine(config, monkeypatch):
    from glances.processes import glances_processes

    monkeypatch.setattr(glances_processes, "no_kernel_threads", False)
    assemble(build_parser().parse_args(["-s", "--hide-kernel-threads"]), config)
    assert glances_processes.no_kernel_threads is True


# ------------------------------------------------ stdout outputs, --stop-after, --modules-list


def test_stdout_mode_replaces_the_tui_with_the_printer(config):
    from glances.outputs.stdout import Stdout

    *_, tui = assemble(build_parser().parse_args(["--stdout", "cpu.total", "--stop-after", "2"]), config)
    assert isinstance(tui, Stdout)
    assert tui._stop_after == 2


@pytest.mark.parametrize(
    "argv",
    [
        ["-s", "--stdout", "cpu"],
        ["--stdout", "cpu", "--stdout-json", "mem"],
        ["--stop-after", "0"],
    ],
)
def test_stdout_combinations_that_cannot_work_are_refused(argv):
    with pytest.raises(SystemExit):
        validate_args(build_parser().parse_args(argv))


def test_stdout_mode_quits_cleanly():
    """A real process: on Windows, `os.kill(SIGINT)` terminated it with the exit code 2."""
    result = subprocess.run(
        [sys.executable, "-m", "glances", "--stdout", "cpu.total", "--stop-after", "2"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("cpu.total: ") == 2


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell behaviour")
def test_stdout_mode_quits_in_the_background_of_a_script():
    """`glances --stop-after 2 &` in a shell script: the shell starts it with SIGINT ignored."""
    result = subprocess.run(
        [sys.executable, "-m", "glances", "--stdout", "cpu.total", "--stop-after", "2"],
        capture_output=True,
        text=True,
        timeout=60,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("cpu.total: ") == 2


# Windows has no SIGHUP: the tests which send it are skipped there.
_SIGHUP = getattr(signal, "SIGHUP", None)


def _reset_signals(sigint=signal.default_int_handler):
    """Start a command as a terminal does, even if `nohup` or a script started pytest."""
    signal.signal(signal.SIGINT, sigint)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)


# A real Glances whose CSV exporter says when it is closed: `serve()` closes
# the exporters last, so the line shows that the whole cleanup ran.
_GLANCES_WITH_A_TALKING_EXPORTER = """
import os
import sys
from glances.exports.glances_csv.export import Export
from glances.main import main

close = Export.exit

def exit(self):
    close(self)
    os.write(int(os.environ.get("TALK_TO", "1")), b"exporter closed\\n")

Export.exit = exit
sys.exit(main(sys.argv[1:]))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot send these signals to one process")
@pytest.mark.parametrize(
    ("sig", "mode", "sigint"),
    [
        (signal.SIGTERM, "server", signal.default_int_handler),
        (signal.SIGTERM, "quiet", signal.default_int_handler),
        # A shell script starts `glances &` with SIGINT ignored.
        (signal.SIGTERM, "server", signal.SIG_IGN),
        (signal.SIGTERM, "quiet", signal.SIG_IGN),
        (signal.SIGINT, "server", signal.default_int_handler),
        (_SIGHUP, "server", signal.default_int_handler),
        (_SIGHUP, "quiet", signal.default_int_handler),
    ],
    ids=[
        "term-server",
        "term-quiet",
        "term-server-background",
        "term-quiet-background",
        "int-server",
        "hup-server",
        "hup-quiet",
    ],
)
def test_a_signal_stops_glances_after_its_cleanup(sig, mode, sigint, tmp_path):
    """`systemctl stop`, `docker stop`, Ctrl-C and a closed terminal: the exporters are closed first."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    options = ["-s", "--disable-autodiscover", "--port", str(port)] if mode == "server" else ["--quiet"]
    csv_file = tmp_path / "glances.csv"
    process = subprocess.Popen(  # nosec B603
        [sys.executable, "-c", _GLANCES_WITH_A_TALKING_EXPORTER, *options]
        + ["--export", "csv", "--export-csv-file", str(csv_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        preexec_fn=lambda: _reset_signals(sigint),
    )
    try:
        deadline = time.monotonic() + 30
        while not (csv_file.exists() and csv_file.stat().st_size):
            assert process.poll() is None, "Glances stopped before its first export"
            assert time.monotonic() < deadline, "Glances exported nothing in 30 s"
            time.sleep(0.1)
        process.send_signal(sig)
        stdout, _ = process.communicate(timeout=30)
    finally:
        process.kill()
    assert stdout == "exporter closed\n"
    assert process.returncode == 0


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX terminal")
def test_closing_the_terminal_stops_the_tui_after_its_cleanup(tmp_path):
    """The terminal is gone during the cleanup: nothing may fail on it."""
    import fcntl
    import pty
    import termios

    csv_file = tmp_path / "glances.csv"
    master, slave = pty.openpty()
    reader, writer = os.pipe()
    process = subprocess.Popen(  # nosec B603
        [sys.executable, "-c", _GLANCES_WITH_A_TALKING_EXPORTER, "--export", "csv", "--export-csv-file", str(csv_file)],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        pass_fds=[writer],
        env={**os.environ, "TERM": "xterm", "TALK_TO": str(writer)},
        start_new_session=True,
        # Its controlling terminal: closing it sends the SIGHUP.
        preexec_fn=lambda: (_reset_signals(), fcntl.ioctl(0, termios.TIOCSCTTY, 0)),
    )
    os.close(slave)
    os.close(writer)
    try:
        deadline = time.monotonic() + 30
        while not (csv_file.exists() and csv_file.stat().st_size):
            assert process.poll() is None, "Glances stopped before its first export"
            assert time.monotonic() < deadline, "Glances exported nothing in 30 s"
            if select.select([master], [], [], 0.1)[0]:
                os.read(master, 65536)  # or the TUI waits for ever on a full terminal
        os.close(master)
        process.wait(timeout=30)
    finally:
        process.kill()
    with open(reader) as talk:
        assert talk.read() == "exporter closed\n"
    assert process.returncode == 0


# The output thread is stopped first in the cleanup: SIGHUP comes in the middle.
_SIGHUP_DURING_THE_CLEANUP = """
import os
import signal
from glances.outputs.stdout import Stdout

stop = Stdout.stop

def stop_then_sighup(self):
    stop(self)
    os.kill(os.getpid(), signal.SIGHUP)

Stdout.stop = stop_then_sighup
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGHUP")
def test_closing_the_terminal_after_ctrl_c_does_not_abort_the_cleanup(tmp_path):
    """Ctrl-C or `q`, then the terminal is closed while Glances still writes its last points."""
    result = subprocess.run(  # nosec B603
        [sys.executable, "-c", _SIGHUP_DURING_THE_CLEANUP + _GLANCES_WITH_A_TALKING_EXPORTER]
        + ["--stdout", "cpu.total", "--stop-after", "1"]
        + ["--export", "csv", "--export-csv-file", str(tmp_path / "glances.csv")],
        capture_output=True,
        text=True,
        timeout=60,
        preexec_fn=_reset_signals,
    )
    assert result.stdout.endswith("exporter closed\n")
    assert result.returncode == 0


# A real Glances which cannot stop by itself: its exporter never closes (maybe
# with a full stderr, which nobody reads), or its main thread is stuck where
# Python runs no signal handler. The CSV file says when it is ready.
_GLANCES_THAT_HANGS = """
import asyncio
import contextlib
import os
import signal
import sys
import time
import glances.main
from glances.exports.glances_csv.export import Export
from glances.scheduler import AsyncScheduler

hang = sys.argv.pop(1)

def close(self):
    if hang == "stderr":
        _, full = os.pipe()
        os.set_blocking(full, False)
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(full, b"x")
        os.set_blocking(full, True)
        os.dup2(full, 2)
    time.sleep(600)

async def run_forever(self, **_kwargs):
    handler = signal.getsignal(signal.SIGTERM)
    while "-s" in sys.argv and signal.getsignal(signal.SIGTERM) is handler:
        await asyncio.sleep(0.01)  # uvicorn has not set its own handler yet
    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGTERM])
    with open(sys.argv[-1], "w") as csv_file:
        csv_file.write("ready")
    time.sleep(600)

if hang == "main thread":
    AsyncScheduler.run_forever = run_forever
else:
    Export.exit = close
glances.main._STOP_LIMIT = 2
sys.exit(glances.main.main(sys.argv[1:]))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot send SIGTERM to a process")
@pytest.mark.parametrize(
    ("sig", "mode", "hang"),
    [(signal.SIGTERM, mode, hang) for mode in ("server", "quiet") for hang in ("exporter", "stderr", "main thread")]
    + [(_SIGHUP, "quiet", "exporter")],
)
def test_a_signal_ends_a_glances_that_hangs(sig, mode, hang, tmp_path):
    """`systemctl stop`, `docker stop`: the cleanup has a time limit, whatever hangs."""
    assert _STOP_LIMIT < 60
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    options = ["-s", "--disable-autodiscover", "--port", str(port)] if mode == "server" else ["--quiet"]
    csv_file = tmp_path / "glances.csv"
    process = subprocess.Popen(  # nosec B603
        [sys.executable, "-c", _GLANCES_THAT_HANGS, hang, *options]
        + ["--export", "csv", "--export-csv-file", str(csv_file)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        preexec_fn=_reset_signals,
    )
    try:
        deadline = time.monotonic() + 30
        while not (csv_file.exists() and csv_file.stat().st_size):
            assert process.poll() is None, "Glances stopped before its first export"
            assert time.monotonic() < deadline, "Glances exported nothing in 30 s"
            time.sleep(0.1)
        process.send_signal(sig)
        _, stderr = process.communicate(timeout=15)
    finally:
        process.kill()
    assert process.returncode == 1
    if hang != "stderr":
        # The stacks name what hung.
        assert ("in close" if hang == "exporter" else "in run_forever") in stderr


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="`exit_after` only forks on Linux")
def test_a_sigterm_to_a_forked_child_does_not_end_glances():
    """`exit_after` stops its child with SIGTERM: the time limit of the parent must not start."""
    script = """
import time
import glances.main
from glances.globals import exit_after

glances.main._STOP_LIMIT = 1
glances.main._quit_on_stop_signals()
exit_after(0.5)(time.sleep)(60)
time.sleep(2)
print("alive")
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)  # nosec B603
    assert (result.returncode, result.stdout) == (0, "alive\n")


@pytest.fixture
def signal_handlers():
    """Put the signal handlers back after the test, which runs with the default one for SIGINT."""
    before = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM, _SIGHUP) if sig is not None}
    signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    for sig, handler in before.items():
        signal.signal(sig, handler)


def test_a_second_sigterm_ends_glances_at_once(signal_handlers, monkeypatch):
    """The cleanup may wait for a thread that hangs (a dead mount, a lost server)."""
    monkeypatch.setattr(signal, "raise_signal", MagicMock())
    monkeypatch.setattr("glances.main._limit_the_stop", MagicMock())
    _quit_on_stop_signals()
    signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
    signal.raise_signal.assert_called_once_with(signal.SIGINT)
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGHUP")
def test_only_the_first_signal_interrupts_the_cleanup(signal_handlers, monkeypatch):
    """A closing terminal sends SIGHUP more than once, `systemctl stop` maybe SIGTERM and SIGHUP.

    A second SIGINT would make asyncio give up the cleanup.
    """
    monkeypatch.setattr(signal, "raise_signal", MagicMock())
    monkeypatch.setattr("glances.main._limit_the_stop", MagicMock())
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    _quit_on_stop_signals()
    handler = signal.getsignal(signal.SIGTERM)
    for sig in (signal.SIGHUP, signal.SIGHUP, signal.SIGTERM, signal.SIGHUP):
        assert signal.getsignal(sig) is handler
        handler(sig, None)
    signal.raise_signal.assert_called_once_with(signal.SIGINT)
    # Nor does the last print of `--stop-after`, or `q`.
    monkeypatch.setattr(os, "kill", MagicMock())
    _interrupt()
    os.kill.assert_not_called()
    # A second SIGTERM still ends Glances at once.
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


# A client with two exporters. `first` is the signal which stops it; the
# terminal is closed while the first exporter writes its last points.
_CLIENT_WITH_TWO_EXPORTERS = """
import asyncio
import contextlib
import os
import signal
import sys
import threading
import time
import glances.main
from glances.main import _client_exports, _quit_on_stop_signals, _serve_client

first = getattr(signal, sys.argv[1])

class Source:
    connected = True
    async def run_forever(self, _refresh):
        await asyncio.sleep(0.2)
        os.kill(os.getpid(), first)
        await asyncio.sleep(600)
    def unpin_on_exit(self):
        pass

class First:
    def exit(self):
        os.kill(os.getpid(), signal.SIGHUP)
        time.sleep(0.5)

class Second:
    def exit(self):
        print("second exporter closed", flush=True)

class Screen:
    def __init__(self):
        self.stopped = threading.Event()
    def start(self):
        pass
    def stop(self):
        self.stopped.set()
    def join(self, timeout=None):
        if timeout and "twice" in sys.argv:
            os.kill(os.getpid(), signal.SIGINT)
            time.sleep(0.3)
        self.stopped.wait(timeout)

def build_plugins():
    raise ValueError("the exports end, the screen stays")

source, exporters = Source(), [First(), Second()]
if "ignored" in sys.argv:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
failed = "failed" in sys.argv
exports = _client_exports(source, exporters, build_plugins, 0.01 if failed else 600)
screen = Screen() if failed or "twice" in sys.argv else None
glances.main._STOP_LIMIT = 5
_quit_on_stop_signals()
with contextlib.suppress(KeyboardInterrupt):
    asyncio.run(_serve_client(source, screen, 1, exports, exporters))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGHUP")
@pytest.mark.parametrize(
    "case",
    [["SIGINT"], ["SIGHUP"], ["SIGHUP", "ignored"], ["SIGTERM", "failed"], ["SIGINT", "twice"], ["SIGHUP", "twice"]],
    ids=["ctrl-c", "hup", "hup-background", "failed-exports", "ctrl-c-twice", "hup-ctrl-c"],
)
def test_a_client_closes_all_its_exporters(case):
    result = subprocess.run(  # nosec B603
        [sys.executable, "-c", _CLIENT_WITH_TWO_EXPORTERS, *case],
        capture_output=True,
        text=True,
        timeout=60,
        preexec_fn=_reset_signals,
    )
    assert (result.returncode, result.stdout) == (0, "second exporter closed\n"), result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGHUP")
def test_nohup_keeps_glances_alive(signal_handlers, monkeypatch):
    """`nohup glances -s &` starts it with SIGHUP ignored, to outlive the terminal."""
    monkeypatch.setattr("glances.main._limit_the_stop", MagicMock())
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    _quit_on_stop_signals()
    assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN


def test_sigterm_is_left_alone_outside_the_main_thread():
    """Only the main thread may set a signal handler: elsewhere `main()` runs without it."""
    before = signal.getsignal(signal.SIGTERM)
    with ThreadPoolExecutor(1) as pool:
        pool.submit(_quit_on_stop_signals).result()
    assert signal.getsignal(signal.SIGTERM) is before


def test_stop_after_reaches_the_tui(config, monkeypatch):
    captured = {}

    class _FakeTui:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("glances.outputs.glances_curses.Tui", _FakeTui)
    assemble(build_parser().parse_args(["--stop-after", "5"]), config)
    assert captured["stop_after"] == 5


def test_modules_list_names_every_plugin_and_exporter():
    """v4 `standalone.py:122-125`. An exporter whose client library is not
    installed is still listed: the file exists, nothing is imported."""
    text = modules_list()
    plugins, exporters = text.splitlines()
    assert plugins.startswith("Plugins list: ") and "cpu" in plugins and "processlist" in plugins
    assert exporters.startswith("Exporters list: ") and "csv" in exporters and "prometheus" in exporters


def test_modules_list_finds_exporters_that_are_not_files_on_disk(tmp_path, monkeypatch):
    """In a zip or a frozen binary (PyInstaller), a module has no file of its own.
    A package without an `export` module is still not an exporter."""
    archive = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("exports/glances_foo/__init__.py", "")
        z.writestr("exports/glances_foo/export.py", "")
        z.writestr("exports/glances_bar/__init__.py", "")
    monkeypatch.setattr("glances.exports.__path__", [str(archive / "exports")])
    assert modules_list().splitlines()[1] == "Exporters list: foo"


def test_modules_list_flag_prints_and_exits(capsys, monkeypatch):
    assert main(["--modules-list"]) == 0
    assert "Plugins list:" in capsys.readouterr().out


# ------------------------------------------------ --open-web-browser (v4 issue #946)


@pytest.mark.parametrize(
    ("host", "url"),
    [
        ("127.0.0.1", "http://127.0.0.1:61208/"),
        ("0.0.0.0", "http://localhost:61208/"),
        ("::", "http://localhost:61208/"),
        ("::1", "http://[::1]:61208/"),
    ],
)
def test_open_web_ui_targets_a_reachable_url(host, url, monkeypatch):
    import webbrowser

    from glances.main import open_web_ui

    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda u, **_: opened.append(u))
    open_web_ui(host, 61208)
    assert opened == [url]


@pytest.mark.parametrize("argv", [["--open-web-browser"], ["-s", "--disable-webui", "--open-web-browser"]])
def test_open_web_browser_needs_a_served_web_ui(argv):
    with pytest.raises(SystemExit):
        validate_args(build_parser().parse_args(argv))


@pytest.mark.parametrize("mounted", [True, False])
def test_browser_url_logged_only_when_the_page_is_served(mounted, caplog):
    from fastapi import FastAPI

    from glances.main import log_browser_url

    app = FastAPI()
    if mounted:
        app.get("/browser")(lambda: None)
    with caplog.at_level(logging.INFO, logger="glances.main"):
        log_browser_url(app, "127.0.0.1", 61208)
    assert ("http://127.0.0.1:61208/browser" in caplog.text) is mounted


def test_browser_url_logged_with_the_url_prefix(caplog):
    from fastapi import FastAPI

    from glances.main import log_browser_url

    app = FastAPI()
    app.get("/browser")(lambda: None)
    app.state.url_prefix = "/glances"
    with caplog.at_level(logging.INFO, logger="glances.main"):
        log_browser_url(app, "127.0.0.1", 61208)
    assert "http://127.0.0.1:61208/glances/browser" in caplog.text


def test_mcp_url_logged_with_the_url_prefix(caplog):
    app = _mcp_app()
    app.state.url_prefix = "/glances"
    assert "MCP server available at http://localhost:61208/glances/mcp (Streamable HTTP)" in _log_mcp(
        app, "0.0.0.0", caplog=caplog
    )


def _mcp_app(mcp_path="/mcp", allowed_hosts=("localhost", "127.0.0.1"), auth=False):
    from types import SimpleNamespace

    from fastapi import FastAPI

    app = FastAPI()
    if mcp_path is not None:
        app.state.mcp_path = mcp_path
        app.state.mcp_server = SimpleNamespace(mcp_allowed_hosts=list(allowed_hosts))
    if auth:
        app.state.jwt_handler = object()
    return app


def _log_mcp(app, host, port=61208, scheme="http", caplog=None):
    from glances.main import log_mcp_url

    with caplog.at_level(logging.DEBUG, logger="glances.main"):
        log_mcp_url(app, host, port, scheme)
    return caplog.text


def test_mcp_url_not_logged_when_mcp_is_off(caplog):
    assert "MCP" not in _log_mcp(_mcp_app(mcp_path=None), "127.0.0.1", caplog=caplog)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", ""])
def test_mcp_url_shows_a_wildcard_bind_as_localhost(host, caplog):
    text = _log_mcp(_mcp_app(), host, caplog=caplog)
    assert "MCP server available at http://localhost:61208/mcp (Streamable HTTP)" in text
    assert "http://localhost:61208/mcp/sse (SSE)" in text
    assert "opencode mcp add glances --url http://localhost:61208/mcp\n" in text
    assert "mcp_allowed_hosts" not in text


def test_mcp_url_follows_the_custom_path_and_scheme(caplog):
    text = _log_mcp(_mcp_app(mcp_path="/ai/mcp"), "127.0.0.1", port=443, scheme="https", caplog=caplog)
    assert "https://127.0.0.1:443/ai/mcp (Streamable HTTP)" in text
    assert "https://127.0.0.1:443/ai/mcp/sse (SSE)" in text


def test_mcp_example_carries_the_auth_header_only_when_auth_is_on(caplog):
    assert "Authorization" not in _log_mcp(_mcp_app(), "127.0.0.1", caplog=caplog)
    caplog.clear()
    assert "--header 'Authorization=Basic <base64 of user:password>'" in _log_mcp(
        _mcp_app(auth=True), "127.0.0.1", caplog=caplog
    )


def test_mcp_url_warns_when_its_host_would_be_refused(caplog):
    # The DNS-rebinding guard only accepts loopback names by default: an URL on
    # the bound LAN address would be answered "Invalid Host header".
    text = _log_mcp(_mcp_app(), "192.168.1.44", caplog=caplog)
    assert "http://192.168.1.44:61208/mcp " in text
    assert "WARNING" in text and "mcp_allowed_hosts" in text
    caplog.clear()
    assert "mcp_allowed_hosts" not in _log_mcp(_mcp_app(allowed_hosts=["*"]), "192.168.1.44", caplog=caplog)
    caplog.clear()
    assert "mcp_allowed_hosts" not in _log_mcp(_mcp_app(allowed_hosts=["192.168.1.44"]), "192.168.1.44", caplog=caplog)


def test_mcp_url_brackets_an_ipv6_host(caplog):
    assert "http://[::1]:61208/mcp " in _log_mcp(_mcp_app(allowed_hosts=["*"]), "::1", caplog=caplog)


# ----------------------------------------------------------- --memory-leak


def test_memory_leak_flag_parses():
    assert build_parser().parse_args([]).memory_leak is False
    assert build_parser().parse_args(["--memory-leak"]).memory_leak is True


@pytest.mark.parametrize("extra", [["-s"], ["--stdout", "cpu"]])
def test_memory_leak_runs_on_its_own(extra):
    from glances.main import validate_args

    with pytest.raises(SystemExit):
        validate_args(build_parser().parse_args(["--memory-leak", *extra]))


def test_memory_leak_flags_follow_v4(config):
    """v4 `main.py:882-887`: no TUI, 1 s refresh, no history, 60 cycles by default."""
    from glances.main import apply_memory_leak_flags

    args = build_parser().parse_args(["--memory-leak"])
    assert apply_memory_leak_flags(args, config) == 60
    assert args.no_tui is True and args.disable_history is True
    assert config._merged["global"]["refresh"] == 1.0
    assert apply_memory_leak_flags(build_parser().parse_args(["--memory-leak", "--stop-after", "5"]), config) == 5


class _LeakScheduler:
    """`run_cycle()` keeps `kept_per_cycle[n]` bytes per cycle, after holding
    `in_flight` bytes across an await, the way a plugin update does."""

    def __init__(self, kept_per_cycle, in_flight=0):
        self.kept_per_cycle = kept_per_cycle
        self.in_flight = in_flight
        self.kept: list[bytes] = []
        self.cycles = 0
        self.stopped = False

    async def run_cycle(self):
        transient = bytes(self.in_flight)  # noqa: F841 -- alive across the await
        await asyncio.sleep(0)
        self.kept.append(bytes(self.kept_per_cycle[self.cycles]))
        self.cycles += 1

    async def stop(self):
        self.stopped = True


async def _measure(scheduler, cycles):
    import tracemalloc

    from glances.main import measure_memory_leak

    tracemalloc.start()
    try:
        diff = await measure_memory_leak(scheduler, cycles, 0)
    finally:
        tracemalloc.stop()
    return sum(stat.size_diff for stat in diff)


async def test_measure_memory_leak_diffs_the_second_window_only():
    """Allocations of the warm-up window are not counted; those of the second are."""
    scheduler = _LeakScheduler([100_000, 100_000, 25_000, 25_000])
    growth = await _measure(scheduler, 2)
    assert 50_000 <= growth < 100_000
    assert scheduler.cycles == 4
    assert scheduler.stopped


async def test_measure_memory_leak_ignores_memory_of_an_update_in_flight():
    """Snapshots fall between two cycles: an update's working set is gone by then.

    The previous design snapshotted the running scheduler, so the figure was
    whatever plugins held at that instant (-144 KB to +197 KB per cycle).
    """
    growth = await _measure(_LeakScheduler([0] * 4, in_flight=1_000_000), 2)
    assert abs(growth) < 10_000


# ----------------------------------------------------------- --mcp-path


def test_mcp_path_requires_server():
    from glances.main import validate_args

    with pytest.raises(SystemExit):
        validate_args(build_parser().parse_args(["--mcp-path", "/glances/mcp"]))


def test_mcp_path_flag_overlays_the_config(config):
    """CLI wins over `[outputs] mcp_path`, as in v4."""
    from glances.main import apply_mcp_flags

    config._merged.setdefault("outputs", {})["mcp_path"] = "/from-conf"
    apply_mcp_flags(build_parser().parse_args(["-s", "--mcp-path", "/glances/mcp"]), config)
    assert config._merged["outputs"]["mcp_path"] == "/glances/mcp"


def test_no_mcp_path_flag_leaves_the_config_alone(config):
    from glances.main import apply_mcp_flags

    config._merged.setdefault("outputs", {})["mcp_path"] = "/from-conf"
    apply_mcp_flags(build_parser().parse_args(["-s"]), config)
    assert config._merged["outputs"]["mcp_path"] == "/from-conf"


@pytest.mark.parametrize("enabled", [False, True])
def test_assemble_hands_the_llm_reporter_request_to_the_tui(config, monkeypatch, enabled):
    """`H` asks the llm_reporter plugin of THIS scheduler for a report; None while it is disabled."""
    captured = {}

    class _FakeTui:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("glances.outputs.glances_curses.Tui", _FakeTui)
    if enabled:
        config._merged.setdefault("llm_reporter", {})["disable"] = "False"
    _, scheduler, _, _, _ = assemble(_tui_args(), config)
    request = captured["request_llm_report"]
    reporter = next((e.plugin for e in scheduler._entries if e.plugin.plugin_name == "llm_reporter"), None)
    if enabled:
        assert request.__self__ is reporter
        assert request.__func__ is type(reporter).request_report
    else:
        assert reporter is None and request is None


def test_run_client_hands_the_servers_llm_report_request_to_the_tui(config, monkeypatch):
    """In client mode, `H` asks the SERVER, which holds the API key (`RemoteSource.request_llm_report`)."""
    import glances.main as main_mod
    from glances.client import RemoteError, RemoteSource

    captured = {}

    class _FakeTui:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    def unreachable(self):
        raise RemoteError("unreachable")

    monkeypatch.setattr("glances.outputs.glances_curses.Tui", _FakeTui)
    monkeypatch.setattr(RemoteSource, "connect", unreachable)
    monkeypatch.setattr(main_mod, "_serve_client", lambda *args: asyncio.sleep(0))
    main_mod.run_client(build_parser().parse_args(["-c", "srv"]), config)
    assert captured["request_llm_report"].__func__ is RemoteSource.request_llm_report
    assert captured["request_llm_report"].__self__ is captured["remote"]


@pytest.mark.parametrize(
    ("frozen", "original", "expected"),
    [
        (True, None, None),  # not set by the user: removed
        (True, "/opt/lib", "/opt/lib"),  # set by the user: restored
        (False, None, "/bundle/_internal"),  # regular install: never touched
    ],
)
def test_library_path_of_the_bundle_is_not_inherited_by_commands(monkeypatch, frozen, original, expected):
    """PyInstaller sets LD_LIBRARY_PATH to the folder of the bundled libraries."""
    monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle/_internal")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    if original is not None:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    if frozen:
        monkeypatch.setattr(sys, "_MEIPASS", "/bundle/_internal", raising=False)
    assert main(["--modules-list"]) == 0
    assert os.environ.get("LD_LIBRARY_PATH") == expected
