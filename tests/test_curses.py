"""Glances v5 — smoke tests for the curses TUI thread.

The thread is fully exercised under a mocked `curses` module so the suite
runs headless. The visual layer (color attributes, addstr placement) is
checked through assertions on the mock; logic is tested via the pure
renderer in test_curses_renderer.
"""

from __future__ import annotations

import curses
import time
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------- fixtures


@pytest.fixture
def fake_store():
    store = MagicMock()
    store.as_dict.return_value = {
        "mem": {
            "total": 16_000_000_000,
            "available": 8_000_000_000,
            "percent": 72.0,
            "_levels": {"percent": {"level": "warning", "prominent": True}},
        },
    }
    return store


@pytest.fixture
def fake_alerts():
    alerts = MagicMock()
    alerts.get_history.return_value = []
    alerts.get_ongoing.return_value = {}
    alerts.get_ongoing_since.return_value = {}
    return alerts


@pytest.fixture
def fake_config():
    cfg = MagicMock()
    cfg.get.side_effect = lambda section, key, default=None: default
    return cfg


# ---------------------------------------------------------------- lifecycle


def test_tui_can_start_and_stop_without_curses(monkeypatch, fake_store, fake_alerts, fake_config):
    """The thread enters its loop and exits cleanly when stop() is called."""
    from glances.outputs import glances_curses as tui_mod

    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (24, 80)
    fake_stdscr.getch.return_value = -1
    monkeypatch.setattr(tui_mod, "_safe_curses_wrapper", lambda fn: fn(fake_stdscr))

    fake_registry = [("mem", False)]
    fake_fields = {"mem": {"percent": {"unit": "percent", "label": "MEM", "watched": True, "prominent": True}}}

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=fake_registry,
        fields_by_plugin=fake_fields,
        refresh_interval=0.01,
    )

    tui.start()
    time.sleep(0.05)
    tui.stop()
    tui.join(timeout=1.0)
    assert not tui.is_alive()


def test_tui_calls_addstr_for_rendered_cells(monkeypatch, fake_store, fake_alerts, fake_config):
    """The thread paints something onto stdscr each cycle."""
    from glances.outputs import glances_curses as tui_mod

    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (24, 80)
    fake_stdscr.getch.return_value = -1

    def record_wrapper(fn):
        fn(fake_stdscr)

    monkeypatch.setattr(tui_mod, "_safe_curses_wrapper", record_wrapper)

    registry = [("mem", False)]
    fields = {"mem": {"percent": {"unit": "percent", "label": "MEM", "watched": True, "prominent": True}}}

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=registry,
        fields_by_plugin=fields,
        refresh_interval=0.01,
    )
    tui.start()
    time.sleep(0.05)
    tui.stop()
    tui.join(timeout=1.0)

    addstr_calls = list(fake_stdscr.addstr.call_args_list)
    assert addstr_calls, "addstr was never called"
    flat = " ".join(str(args) for args in addstr_calls)
    assert "MEM" in flat


def test_paint_sidebar_advances_y_by_block_height_plus_one_blank_line(fake_store, fake_alerts, fake_config):
    """Regression: ``_paint_sidebar`` used to pass the return of
    ``_paint_block`` (the WIDTH painted, ~34 chars) as a height, leaving a
    huge gap between sidebar blocks (network → fs would skip ~35 lines).
    The fix advances ``y`` by ``block.height + 1`` instead — one blank
    line between blocks, matching v4 sidebar layout.
    """
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, PluginBlock, Row

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )

    # Two blocks of distinct, known heights.
    block_a = PluginBlock(
        name="network",
        rows=[Row(cells=[Cell(text="NETWORK")]), Row(cells=[Cell(text="eth0")])],
    )  # height = 2
    block_b = PluginBlock(
        name="fs",
        rows=[Row(cells=[Cell(text="FILE SYS")]), Row(cells=[Cell(text="/")])],
    )  # height = 2

    fake_stdscr = MagicMock()
    tui._paint_sidebar(fake_stdscr, [block_a, block_b], y0=5, x0=0, width=34, height=20)

    # Collect every (y, text) addstr call.
    rows_painted = [(call.args[0], call.args[2]) for call in fake_stdscr.addstr.call_args_list]
    # Block A rendered at y=5, y=6. Block B at y=5+2+1=8, y=9. y=7 must be empty.
    ys = sorted({y for y, _ in rows_painted})
    assert ys == [5, 6, 8, 9], f"unexpected y-coordinates: {ys}"
    # And there's no row painted at y=7 (the blank separator line).
    assert all(y != 7 for y, _ in rows_painted)


def test_paint_sidebar_skips_zero_row_block(fake_store, fake_alerts, fake_config):
    """Regression: a zero-row block (e.g. ``amps`` when every ``[amp_*]``
    section is disabled — every shipped default) used to still cost one
    blank line via the unconditional ``y += min(block.height, max_h) + 1``.
    That left a stray blank line between ``processcount`` and
    ``processlist`` on every default install. A block with no rows must be
    skipped entirely: it neither paints nor advances ``y``.
    """
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, PluginBlock, Row

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )

    block_a = PluginBlock(
        name="processcount",
        rows=[Row(cells=[Cell(text="PROCESSCOUNT")])],
    )  # height = 1
    block_empty = PluginBlock(name="amps", rows=[])  # height = 0 — must be skipped
    block_b = PluginBlock(
        name="processlist",
        rows=[Row(cells=[Cell(text="PROCESSLIST")])],
    )  # height = 1

    fake_stdscr = MagicMock()
    tui._paint_sidebar(fake_stdscr, [block_a, block_empty, block_b], y0=5, x0=0, width=34, height=20)

    rows_painted = [(call.args[0], call.args[2]) for call in fake_stdscr.addstr.call_args_list]
    ys = sorted({y for y, _ in rows_painted})
    # Block A at y=5. No line reserved for the empty block: block B follows
    # directly at y=5+1+1=7 (one blank separator line), not y=8 or beyond.
    assert ys == [5, 7], f"unexpected y-coordinates: {ys}"


def test_tui_quit_on_q_key(monkeypatch, fake_store, fake_alerts, fake_config):
    """Pressing 'q' triggers stop()."""
    from glances.outputs import glances_curses as tui_mod

    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (24, 80)
    fake_stdscr.getch.side_effect = [ord("q"), -1, -1]

    monkeypatch.setattr(tui_mod, "_safe_curses_wrapper", lambda fn: fn(fake_stdscr))

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
    )
    tui.start()
    tui.join(timeout=1.0)
    assert not tui.is_alive()
    assert tui._stop_event.is_set()


def test_attr_for_prominent_ok_uses_reverse():
    """A prominent cell with OK level renders with background highlight."""
    import curses

    from glances.outputs.curses_renderer import Cell, ColorRole
    from glances.outputs.glances_curses import _attr_for

    cell = Cell(text="50%", color=ColorRole.OK, prominent=True)
    attr = _attr_for(cell)
    assert attr & curses.A_REVERSE


def test_attr_for_prominent_warning_uses_reverse():
    import curses

    from glances.outputs.curses_renderer import Cell, ColorRole
    from glances.outputs.glances_curses import _attr_for

    cell = Cell(text="80%", color=ColorRole.WARNING, prominent=True)
    attr = _attr_for(cell)
    assert attr & curses.A_REVERSE


def test_attr_for_non_prominent_warning_does_not_use_reverse():
    """Non-prominent cells never get A_REVERSE, even at WARNING/CRITICAL."""
    import curses

    from glances.outputs.curses_renderer import Cell, ColorRole
    from glances.outputs.glances_curses import _attr_for

    cell = Cell(text="80%", color=ColorRole.WARNING, prominent=False)
    attr = _attr_for(cell)
    assert not (attr & curses.A_REVERSE)


def test_attr_for_prominent_default_color_stays_plain():
    """`prominent` only matters when an alert level is set."""
    import curses

    from glances.outputs.curses_renderer import Cell, ColorRole
    from glances.outputs.glances_curses import _attr_for

    cell = Cell(text="—", color=ColorRole.DEFAULT, prominent=True)
    attr = _attr_for(cell)
    assert not (attr & curses.A_REVERSE)


def test_attr_for_explicit_bold_flag_applies_a_bold():
    """A non-HEADER cell with `bold=True` still gets A_BOLD (used for
    alert-coloured plugin titles)."""
    import curses

    from glances.outputs.curses_renderer import Cell, ColorRole
    from glances.outputs.glances_curses import _attr_for

    cell = Cell(text="MEM", color=ColorRole.CRITICAL, bold=True)
    attr = _attr_for(cell)
    assert attr & curses.A_BOLD


def test_attr_for_header_is_bold_without_explicit_flag():
    """Backwards compat: HEADER role implies bold even without `bold=True`."""
    import curses

    from glances.outputs.curses_renderer import Cell, ColorRole
    from glances.outputs.glances_curses import _attr_for

    cell = Cell(text="MEM", color=ColorRole.HEADER)
    attr = _attr_for(cell)
    assert attr & curses.A_BOLD


def test_attr_for_prominent_uses_dedicated_reverse_pair_when_available(monkeypatch):
    """When `_init_colors` has populated `_COLOR_PAIRS_REVERSE`, prominent
    cells use the dedicated white-on-colour pair instead of A_REVERSE on
    the foreground pair — matching v4 readability for *_LOG decorations."""
    from glances.outputs.curses_renderer import Cell, ColorRole
    from glances.outputs.glances_curses import _attr_for

    # Inject sentinel attr values into the module-level dicts so we can
    # observe which path `_attr_for` took.
    monkeypatch.setattr("glances.outputs.glances_curses._COLOR_PAIRS", {ColorRole.WARNING: 0xCAFE})
    monkeypatch.setattr(
        "glances.outputs.glances_curses._COLOR_PAIRS_REVERSE",
        {ColorRole.WARNING: 0xBEEF},
    )

    cell = Cell(text="80%", color=ColorRole.WARNING, prominent=True)
    attr = _attr_for(cell)
    # The reverse-pair sentinel is in the attr.
    assert attr & 0xBEEF == 0xBEEF
    # The foreground-pair sentinel is NOT used.
    assert not (attr & 0xCAFE == 0xCAFE)


def test_top_row_gaps_evenly_distributes_remaining_space(fake_store, fake_alerts, fake_config):
    """3 blocks of widths [10, 15, 12] in a 60-col terminal:
    total=37, available=23, 2 gaps → 12 + 11 (extra char to the leftmost).
    First block flush-left; last block's right edge at column 59."""
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    gaps = tui._top_row_gaps([10, 15, 12], max_x=60)
    assert sum(gaps) + 10 + 15 + 12 == 60
    assert gaps == [12, 11]


def test_top_row_gaps_handles_single_block(fake_store, fake_alerts, fake_config):
    """One block alone has no gaps (and is flush-left)."""
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    assert tui._top_row_gaps([20], max_x=80) == []


def test_top_row_gaps_handles_empty_input(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    assert tui._top_row_gaps([], max_x=80) == []


def test_top_row_gaps_falls_back_to_min_gap_when_no_room(fake_store, fake_alerts, fake_config):
    """When the terminal is narrower than the natural content + min gaps,
    every gap collapses to the minimum so curses can clip the overflow
    rather than overlap blocks."""
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    # 3 blocks of widths [30, 30, 30] in 50 cols — way too narrow.
    gaps = tui._top_row_gaps([30, 30, 30], max_x=50)
    assert gaps == [tui_mod.Tui._TOP_GAP_MIN, tui_mod.Tui._TOP_GAP_MIN]


def test_top_row_gaps_distributes_evenly_when_remainder_is_zero(fake_store, fake_alerts, fake_config):
    """If available % n_gaps == 0, every gap is identical."""
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    # 4 blocks [10, 10, 10, 10] = 40; 80 - 40 = 40 / 3 gaps = 13 r1 (one extra)
    # Pick an exact divisor: 3 gaps and available=30 → 10/10/10
    gaps = tui._top_row_gaps([10, 10, 10, 10], max_x=70)
    assert gaps == [10, 10, 10]


def test_attr_for_prominent_falls_back_to_reverse_when_pair_unallocated(monkeypatch):
    """If the white-on-colour pair couldn't be allocated (limited
    palette), `_attr_for` falls back to A_REVERSE on the foreground
    pair so the cell is still visibly highlighted."""
    import curses

    from glances.outputs.curses_renderer import Cell, ColorRole
    from glances.outputs.glances_curses import _attr_for

    monkeypatch.setattr("glances.outputs.glances_curses._COLOR_PAIRS_REVERSE", {})

    cell = Cell(text="80%", color=ColorRole.WARNING, prominent=True)
    attr = _attr_for(cell)
    assert attr & curses.A_REVERSE


def test_tui_default_top_shows_cpu_not_percpu(monkeypatch, fake_store, fake_alerts, fake_config):
    """At startup, cpu is in the top slot and percpu is hidden (v4 default)."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.as_dict.return_value = {
        "cpu": {"total": 5.0, "_levels": {}},
        "percpu": {"data": [{"cpu_number": 0, "total": 5.0}], "_levels": {}},
    }
    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("cpu", False), ("percpu", True)],
        fields_by_plugin={
            "cpu": {"total": {"unit": "percent", "watched": True, "label": "CPU"}},
            "percpu": {"cpu_number": {"unit": "number", "primary_key": True}},
        },
        refresh_interval=0.01,
    )
    frame = tui._build_frame()
    top_names = [b.name for b in frame.top]
    assert "cpu" in top_names
    assert "percpu" not in top_names


def test_tui_toggle_swaps_cpu_for_percpu(monkeypatch, fake_store, fake_alerts, fake_config):
    """Once `_view.show_percpu` flips True, the top slot exposes percpu instead of cpu."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.as_dict.return_value = {
        "cpu": {"total": 5.0, "_levels": {}},
        "percpu": {"data": [{"cpu_number": 0, "total": 5.0}], "_levels": {}},
    }
    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("cpu", False), ("percpu", True)],
        fields_by_plugin={
            "cpu": {"total": {"unit": "percent", "watched": True, "label": "CPU"}},
            "percpu": {"cpu_number": {"unit": "number", "primary_key": True}},
        },
        refresh_interval=0.01,
    )
    tui._view.show_percpu = True
    frame = tui._build_frame()
    top_names = [b.name for b in frame.top]
    assert "percpu" in top_names
    assert "cpu" not in top_names


def test_tui_hotkey_1_toggles_percpu(monkeypatch, fake_store, fake_alerts, fake_config):
    """Pressing '1' flips `_view.show_percpu`."""
    from glances.outputs import glances_curses as tui_mod

    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (24, 80)
    # Sequence: one '1' keypress to toggle, then a 'q' to exit.
    fake_stdscr.getch.side_effect = [ord("1"), ord("q"), -1, -1]
    monkeypatch.setattr(tui_mod, "_safe_curses_wrapper", lambda fn: fn(fake_stdscr))

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
    )
    assert tui._view.show_percpu is False
    tui.start()
    tui.join(timeout=1.0)
    # After one '1' press, the flag was flipped — the thread exits on 'q'
    # but the flag retains the toggled value.
    assert tui._view.show_percpu is True


class _FakeEngine:
    """Minimal ``glances_processes`` stand-in recording sort-key changes."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []
        self.sort_key = "cpu_percent"
        self.auto_sort = False

    def set_sort_key(self, key, auto) -> None:
        self.calls.append((key, auto))
        self.sort_key = "cpu_percent" if key == "auto" else key
        self.auto_sort = (key == "auto") or auto


def _make_tui(tui_mod, fake_store, fake_alerts, fake_config, **kw):
    """Build a Tui with test defaults.

    Every keyword other than the two defaulted below is forwarded to the
    constructor. It used to read only those two out of `**kw` and drop the
    rest silently, so a test passing e.g. `byte=True` got a TUI that ignored
    it — and would have passed vacuously against a weak assertion.
    """
    return tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=kw.pop("registry", [("mem", False)]),
        fields_by_plugin=kw.pop("fields_by_plugin", {"mem": {}}),
        refresh_interval=0.01,
        **kw,
    )


def test_tui_handle_key_quit(fake_store, fake_alerts, fake_config):
    """`q` and ESC request shutdown; any other key does not."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._handle_key(ord("q")) == "quit"
    assert tui._handle_key(27) == "quit"
    # `y` is bound by neither v4 nor v5 — a key that stays unmapped as the
    # remaining 2.X groups land. (`z` sat here until it became SHOW/HIDE
    # processes.)
    assert tui._handle_key(ord("y")) == "ignored"


def test_tui_key_4_toggles_full_quicklook(fake_store, fake_alerts, fake_config):
    """Pressing '4' flips `_full_quicklook` (off → on → off), v4 parity."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._full_quicklook is False
    assert tui._handle_key(ord("4")) == "changed"
    assert tui._full_quicklook is True
    assert tui._handle_key(ord("4")) == "changed"
    assert tui._full_quicklook is False


def test_tui_cli_flags_seed_quicklook_state(fake_store, fake_alerts, fake_config):
    """`--full-quicklook` / `--percpu` reach the TUI via the constructor params
    (wired in main.assemble) instead of being parsed-but-dropped dead code."""
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
        full_quicklook=True,
        percpu=True,
    )
    assert tui._full_quicklook is True
    assert tui._percpu is True

    # Default construction (no flags) keeps both off (v4 defaults).
    default_tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
    )
    assert default_tui._full_quicklook is False
    assert default_tui._percpu is False


def test_tui_cli_flag_seeds_programs_view(fake_store, fake_alerts, fake_config):
    """`--programs` reaches the TUI's ``ViewState`` via the constructor param
    (wired in main.assemble) instead of being parsed-but-dropped dead code
    — same pattern as full_quicklook/percpu above. The `j` hotkey still flips
    it live from whatever it started at."""
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
        programs=True,
    )
    assert tui._view.programs is True


def test_tui_default_programs_view_is_false(fake_store, fake_alerts, fake_config):
    """No `--programs` on the CLI keeps the default v4-parity view (threads,
    not per-program aggregation)."""
    from glances.outputs import glances_curses as tui_mod

    default_tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
    )
    assert default_tui._view.programs is False


def test_tui_build_view_carries_quicklook_flags(fake_store, fake_alerts, fake_config):
    """The assembled view dict carries `full_quicklook`, `percpu`, and an int
    `quicklook_width` for the renderer / build_frame to consume."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._full_quicklook = True
    tui._percpu = True
    view = tui._build_view(max_x=120)
    assert view["full_quicklook"] is True
    assert view["percpu"] is True
    assert isinstance(view["quicklook_width"], int)
    # Full mode widens the bars to (almost) the whole terminal.
    assert view["quicklook_width"] == max(20, 120 - 8)
    # Compact mode falls back to a single-column width.
    tui._full_quicklook = False
    assert tui._build_view(max_x=120)["quicklook_width"] == tui_mod.Tui._QUICKLOOK_COMPACT_WIDTH


def test_build_view_seeds_meangpu_and_fahrenheit(fake_store, fake_alerts, fake_config):
    """`--meangpu` / `--fahrenheit` reach the view dict via the constructor
    params (wired in main.assemble), consumed by the gpu renderer."""
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
        meangpu=True,
        fahrenheit=True,
    )
    assert tui._view.meangpu is True
    assert tui._fahrenheit is True
    view = tui._build_view(max_x=200)
    assert view["meangpu"] is True
    assert view["fahrenheit"] is True


def test_build_view_meangpu_fahrenheit_default_false(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._view.meangpu is False
    assert tui._fahrenheit is False
    view = tui._build_view(max_x=200)
    assert view["meangpu"] is False
    assert view["fahrenheit"] is False


def test_build_view_carries_byte_flag(fake_store, fake_alerts, fake_config):
    """`--byte` reaches the view dict via the constructor param (wired in
    main.assemble), consumed by the containers renderer."""
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
        byte=True,
    )
    assert tui._view.byte is True
    view = tui._build_view(max_x=200)
    assert view["byte"] is True


def test_build_view_byte_defaults_false(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._view.byte is False
    view = tui._build_view(max_x=200)
    assert view["byte"] is False


def test_build_view_allows_unicode_by_default(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._build_view(max_x=100)["unicode"] is True


def test_build_view_forbids_unicode_when_disable_unicode_is_set(fake_store, fake_alerts, fake_config):
    """--disable-unicode must reach the renderers, v4 parity."""
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
        disable_unicode=True,
    )
    assert tui._build_view(max_x=100)["unicode"] is False


def test_tui_full_quicklook_hides_siblings_end_to_end(fake_store, fake_alerts, fake_config):
    """End-to-end: with `_full_quicklook` on, `_build_frame(max_x)` drives the
    real chain (_build_view → build_frame) and EVERY TOP sibling vanishes,
    quicklook included nowhere else. Proves the flag flows all the way
    through, not just the literal-view shortcut."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.as_dict.return_value = {
        "quicklook": {"cpu": 12.0, "_levels": {}},
        "cpu": {"total": 5.0, "_levels": {}},
        "mem": {"percent": 72.0, "_levels": {}},
        "load": {"min1": 0.5, "_levels": {}},
    }
    tui = _make_tui(
        tui_mod,
        fake_store,
        fake_alerts,
        fake_config,
        registry=[
            ("quicklook", False),
            ("cpu", False),
            ("mem", False),
            ("load", False),
        ],
        fields_by_plugin={
            "quicklook": {"cpu": {"unit": "percent", "label": "CPU", "watched": True}},
            "cpu": {"total": {"unit": "percent", "label": "CPU", "watched": True}},
            "mem": {"percent": {"unit": "percent", "label": "MEM", "watched": True}},
            "load": {"min1": {"unit": "number", "label": "1 min", "watched": True}},
        },
    )

    tui._full_quicklook = True
    frame = tui._build_frame(max_x=120)
    assert [b.name for b in frame.top] == ["quicklook"]


def test_tui_sort_hotkeys_drive_engine(monkeypatch, fake_store, fake_alerts, fake_config):
    """Manual sort keys set the engine key with auto=False; 'a' enables auto."""
    from glances.outputs import glances_curses as tui_mod

    engine = _FakeEngine()
    monkeypatch.setattr(tui_mod, "glances_processes", engine)
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)

    for ch, expected in [
        ("c", "cpu_percent"),
        ("m", "memory_percent"),
        ("i", "io_counters"),
        ("t", "cpu_times"),
        ("p", "name"),
        ("u", "username"),
        ("o", "cpu_num"),
    ]:
        assert tui._handle_key(ord(ch)) == "changed"
        assert engine.calls[-1] == (expected, False)

    assert tui._handle_key(ord("a")) == "changed"
    assert engine.calls[-1] == ("auto", True)
    assert engine.auto_sort is True


def test_tui_switch_hotkeys_toggle_view(fake_store, fake_alerts, fake_config):
    """`/` toggles short-name, `j` toggles the programs view."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._view.process_short_name is True
    assert tui._handle_key(ord("/")) == "changed"
    assert tui._view.process_short_name is False

    assert tui._view.programs is False
    assert tui._handle_key(ord("j")) == "changed"
    assert tui._view.programs is True


def test_tui_unknown_key_is_noop(fake_store, fake_alerts, fake_config):
    """An unmapped key leaves view state untouched and does not quit."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    before = (tui._view.show_percpu, tui._view.process_short_name, tui._view.programs)
    assert tui._handle_key(ord("Z")) == "ignored"
    after = (tui._view.show_percpu, tui._view.process_short_name, tui._view.programs)
    assert before == after


def test_key_resize_forces_immediate_repaint(fake_store, fake_alerts, fake_config):
    """A terminal resize (curses.KEY_RESIZE) routes through the immediate
    repaint path so the layout reflows to the new dimensions at once."""
    import curses

    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._handle_key(curses.KEY_RESIZE) == "repaint"


def test_key_resize_repaints_with_help_open_without_closing_it(fake_store, fake_alerts, fake_config):
    """A resize while the help overlay is open repaints immediately but must
    NOT close the overlay (resize is handled before the help check)."""
    import curses

    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.show_help = True
    assert tui._handle_key(curses.KEY_RESIZE) == "repaint"
    assert tui._view.show_help is True  # resize must NOT close the help overlay


def test_tui_programs_toggle_hides_one_list(fake_store, fake_alerts, fake_config):
    """`j` shows exactly one of processlist / programlist in the right slot."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.as_dict.return_value = {
        "processlist": {"data": [{"pid": 1}], "_levels": {}},
        "programlist": {"data": [{"pid": 2}], "_levels": {}},
    }
    tui = _make_tui(
        tui_mod,
        fake_store,
        fake_alerts,
        fake_config,
        registry=[("processlist", True), ("programlist", True)],
        fields_by_plugin={"processlist": {}, "programlist": {}},
    )
    # Default (threads view): programlist hidden, processlist shown.
    names = [b.name for b in tui._build_frame().right]
    assert "processlist" in names
    assert "programlist" not in names
    # Programs view: the reverse.
    tui._view.programs = True
    names = [b.name for b in tui._build_frame().right]
    assert "programlist" in names
    assert "processlist" not in names


def test_tui_render_view_snapshots_engine_sort(monkeypatch, fake_store, fake_alerts, fake_config):
    """`_render_view` exposes engine sort key + view switches to renderers."""
    from glances.outputs import glances_curses as tui_mod

    engine = _FakeEngine()
    engine.sort_key = "memory_percent"
    engine.auto_sort = True
    monkeypatch.setattr(tui_mod, "glances_processes", engine)
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.process_short_name = False
    tui._view.programs = True

    view = tui._render_view()
    assert view["sort_key"] == "memory_percent"
    assert view["auto_sort"] is True
    assert view["process_short_name"] is False
    assert view["programs"] is True


def test_tui_repaint_decision_guard_rail(fake_store, fake_alerts, fake_config):
    """A pending key change repaints at most once per `_MIN_KEY_REPAINT_INTERVAL`
    (the guard-rail), measured from the last key-driven repaint."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    interval = tui._MIN_KEY_REPAINT_INTERVAL

    # A change 0.5 s after the last key repaint → throttled (not yet due).
    _, change_due = tui._repaint_decision(
        now=100.0, last_paint=100.0, last_change_paint=100.0 - 0.5 * interval, dirty=True
    )
    assert change_due is False

    # A change a full interval later → due.
    _, change_due = tui._repaint_decision(now=100.0, last_paint=100.0, last_change_paint=100.0 - interval, dirty=True)
    assert change_due is True

    # No pending change → never change-due regardless of elapsed time.
    _, change_due = tui._repaint_decision(now=100.0, last_paint=100.0, last_change_paint=0.0, dirty=False)
    assert change_due is False


def test_tui_repaint_decision_honours_a_shorter_interval(fake_store, fake_alerts, fake_config):
    """The command scroll is repainted on its own, much shorter interval: at
    the 1 s guard-rail a held arrow advanced ~30 characters per visible jump."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    scroll = tui._MIN_SCROLL_REPAINT_INTERVAL
    assert scroll < tui._MIN_KEY_REPAINT_INTERVAL

    _, change_due = tui._repaint_decision(
        now=100.0, last_paint=100.0, last_change_paint=100.0 - scroll, dirty=True, interval=scroll
    )
    assert change_due is True
    _, change_due = tui._repaint_decision(
        now=100.0, last_paint=100.0, last_change_paint=100.0 - 0.5 * scroll, dirty=True, interval=scroll
    )
    assert change_due is False


def test_tui_repaint_decision_regular_cadence(fake_store, fake_alerts, fake_config):
    """Regular cadence is independent of key changes."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    # last paint older than refresh_interval → regular due.
    regular_due, _ = tui._repaint_decision(
        now=100.0, last_paint=100.0 - tui.refresh_interval, last_change_paint=100.0, dirty=False
    )
    assert regular_due is True
    # last paint just now → not due.
    regular_due, _ = tui._repaint_decision(now=100.0, last_paint=100.0, last_change_paint=0.0, dirty=False)
    assert regular_due is False


# ------------------------------------------------------- startup catch-up


class _CatchupStore:
    """Minimal stand-in exposing exactly what the TUI consumes from the store:
    `revision`, `keys()` and `as_dict()`. Starts empty, like the real store
    does while the scheduler has not run a single plugin update yet."""

    _PAYLOAD = {
        "total": 16_000_000_000,
        "available": 8_000_000_000,
        "percent": 72.0,
    }

    def __init__(self) -> None:
        self._published: dict[str, dict] = {}
        self._revision = 0

    @property
    def revision(self) -> int:
        return self._revision

    def keys(self) -> list[str]:
        return list(self._published)

    def as_dict(self) -> dict:
        return dict(self._published)

    def publish(self, name: str) -> None:
        self._published[name] = dict(self._PAYLOAD)
        self._revision += 1


class _FakeScreen:
    """`getch` never returns a key; it drives the loop and fires callbacks at
    chosen iterations so a test can make data land at a precise moment."""

    def __init__(self, stop_event, at_iteration: dict, max_polls: int = 30) -> None:
        self._stop = stop_event
        self._at = at_iteration
        self._max = max_polls
        self.calls = 0
        self.blocks: list[float] = []

    def timeout(self, ms: int) -> None:
        self.blocks.append(ms / 1000.0)

    def getch(self) -> int:
        self.calls += 1
        time.sleep(0.01)
        cb = self._at.get(self.calls)
        if cb is not None:
            cb()
        if self.calls >= self._max:
            self._stop.set()
        return -1

    def getmaxyx(self) -> tuple[int, int]:
        return (50, 200)

    def refresh(self) -> None:
        pass


def _make_catchup_tui(tui_mod, store, fake_alerts, fake_config, registry, refresh_interval=30.0):
    return tui_mod.Tui(
        store=store,
        alerts=fake_alerts,
        config=fake_config,
        registry=registry,
        fields_by_plugin={name: {} for name, _ in registry},
        refresh_interval=refresh_interval,
    )


def test_tui_startup_catchup_over_when_every_registry_plugin_published(fake_alerts, fake_config):
    """The catch-up window closes as soon as every displayed plugin published."""
    from glances.outputs import glances_curses as tui_mod

    store = _CatchupStore()
    tui = _make_catchup_tui(tui_mod, store, fake_alerts, fake_config, [("mem", False), ("cpu", False)])

    assert tui._startup_catchup_over(now=0.0, deadline=100.0) is False
    store.publish("mem")
    assert tui._startup_catchup_over(now=0.0, deadline=100.0) is False
    store.publish("cpu")
    assert tui._startup_catchup_over(now=0.0, deadline=100.0) is True


def test_tui_startup_catchup_over_on_deadline(fake_alerts, fake_config):
    """A plugin that never publishes (permanently failing `update()`) must not
    keep the fast startup polling alive forever."""
    from glances.outputs import glances_curses as tui_mod

    store = _CatchupStore()
    tui = _make_catchup_tui(tui_mod, store, fake_alerts, fake_config, [("mem", False)])

    assert tui._startup_catchup_over(now=99.0, deadline=100.0) is False
    assert tui._startup_catchup_over(now=100.0, deadline=100.0) is True


def test_tui_repaints_as_soon_as_plugins_publish_at_startup(monkeypatch, fake_alerts, fake_config):
    """Regression: the first frame is painted before the scheduler has run, so
    it carries no stats. Without the catch-up window the TUI held that empty
    frame for a full `refresh_interval` — first stats landed ~2 s late."""
    from glances.outputs import glances_curses as tui_mod

    monkeypatch.setattr(tui_mod, "_init_colors", lambda theme: None)
    store = _CatchupStore()
    tui = _make_catchup_tui(tui_mod, store, fake_alerts, fake_config, [("mem", False)])

    paints: list[float] = []
    monkeypatch.setattr(tui, "_repaint", lambda scr: paints.append(time.monotonic()))

    screen = _FakeScreen(tui._stop_event, at_iteration={1: lambda: store.publish("mem")})
    tui._loop(screen)

    # Initial (empty) frame + one triggered by the publication.
    assert len(paints) == 2
    # Repainted promptly, nowhere near the 30 s regular cadence.
    assert paints[1] - paints[0] < 1.0


def test_tui_no_extra_repaint_once_startup_catchup_closed(monkeypatch, fake_alerts, fake_config):
    """Steady state is untouched: after the window closes, a new publication
    does NOT force a repaint — the regular cadence stays in charge."""
    from glances.outputs import glances_curses as tui_mod

    monkeypatch.setattr(tui_mod, "_init_colors", lambda theme: None)
    store = _CatchupStore()
    tui = _make_catchup_tui(tui_mod, store, fake_alerts, fake_config, [("mem", False)])

    paints: list[float] = []
    monkeypatch.setattr(tui, "_repaint", lambda scr: paints.append(time.monotonic()))

    screen = _FakeScreen(
        tui._stop_event,
        at_iteration={
            1: lambda: store.publish("mem"),  # closes the window
            5: lambda: store.publish("mem"),  # republication, window already closed
            9: lambda: store.publish("mem"),
        },
    )
    tui._loop(screen)

    assert len(paints) == 2  # initial + the single catch-up repaint


def test_tui_startup_polling_stops_after_catchup(monkeypatch, fake_alerts, fake_config):
    """The fast startup poll must not survive the window — once closed, the
    `getch` block returns to the normal `_MAX_GETCH_BLOCK` ceiling."""
    from glances.outputs import glances_curses as tui_mod

    monkeypatch.setattr(tui_mod, "_init_colors", lambda theme: None)
    store = _CatchupStore()
    tui = _make_catchup_tui(tui_mod, store, fake_alerts, fake_config, [("mem", False)])
    monkeypatch.setattr(tui, "_repaint", lambda scr: None)

    screen = _FakeScreen(tui._stop_event, at_iteration={1: lambda: store.publish("mem")}, max_polls=6)
    tui._loop(screen)

    assert screen.blocks[0] == pytest.approx(tui._STARTUP_POLL_INTERVAL)
    assert screen.blocks[-1] == pytest.approx(tui._MAX_GETCH_BLOCK)


class _KeyRepeatScreen:
    """A held key at the terminal's auto-repeat rate, on a fake clock.

    `getch` honours the `timeout` like curses does: it returns the next
    press if one arrives within the window (advancing the clock to it),
    otherwise -1 once the window is spent. Deterministic -- no sleep."""

    def __init__(self, stop_event, clock: list[float], key: int, presses: int, period: float, max_polls: int) -> None:
        self._stop = stop_event
        self._clock = clock
        self._key = key
        self._max = max_polls
        self._due = [clock[0] + period * (i + 1) for i in range(presses)]
        self._block = 0.0
        self.calls = 0

    def timeout(self, ms: int) -> None:
        self._block = ms / 1000.0

    def nodelay(self, flag: bool) -> None:
        pass

    def getch(self) -> int:
        self.calls += 1
        if self.calls >= self._max:
            self._stop.set()
        if self._due and self._due[0] <= self._clock[0] + self._block:
            self._clock[0] = max(self._clock[0], self._due.pop(0))
            return self._key
        # A real call is never free: without this a 0 ms timeout would
        # freeze the clock and spin the loop.
        self._clock[0] += max(self._block, 0.001)
        return -1

    def getmaxyx(self) -> tuple[int, int]:
        return (50, 200)

    def refresh(self) -> None:
        pass


def _paints_while_holding(monkeypatch, fake_alerts, fake_config, key: int) -> int:
    """Key-driven repaints while `key` is held for ~0.6 s at 30 Hz."""
    from glances.outputs import glances_curses as tui_mod

    clock = [1000.0]
    monkeypatch.setattr(tui_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(tui_mod, "_init_colors", lambda theme: None)
    store = _CatchupStore()
    store.publish("mem")  # no startup catch-up: steady state from the start
    tui = _make_catchup_tui(tui_mod, store, fake_alerts, fake_config, [("mem", False)])
    paints: list[float] = []
    monkeypatch.setattr(tui, "_repaint", lambda scr: paints.append(clock[0]))

    start = clock[0]
    tui._loop(_KeyRepeatScreen(tui._stop_event, clock, key, presses=20, period=0.03, max_polls=200))
    # Only what the user sees while the key is down: not the initial paint,
    # not the trailing coalesced one, not the regular cadence.
    return sum(1 for t in paints if start < t <= start + 20 * 0.03)


def test_a_held_scroll_arrow_repaints_smoothly(monkeypatch, fake_alerts, fake_config):
    """At the 1 s key guard-rail, a held RIGHT showed one jump of ~30
    characters per second. The command scroll has its own short interval."""
    assert _paints_while_holding(monkeypatch, fake_alerts, fake_config, curses.KEY_RIGHT) >= 8


def test_a_held_hotkey_keeps_the_one_second_guard_rail(monkeypatch, fake_alerts, fake_config):
    """Non-regression: every other key still coalesces at the guard-rail."""
    assert _paints_while_holding(monkeypatch, fake_alerts, fake_config, ord("m")) == 1


def test_tui_live_sort_reorders_by_engine_key(monkeypatch, fake_store, fake_alerts, fake_config):
    """`_apply_live_sort` reorders process data by the engine's current key so
    a sort hotkey is reflected on the next repaint (not the next engine tick)."""
    from glances.outputs import glances_curses as tui_mod

    engine = _FakeEngine()
    engine.sort_key = "memory_percent"  # reverse=True default
    monkeypatch.setattr(tui_mod, "glances_processes", engine)
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)

    snapshot = {
        "processlist": {
            "data": [
                {"pid": 1, "cpu_percent": 90.0, "memory_percent": 1.0, "name": "a"},
                {"pid": 2, "cpu_percent": 1.0, "memory_percent": 90.0, "name": "b"},
            ],
            "_levels": {},
        }
    }
    tui._apply_live_sort(snapshot)
    pids = [p["pid"] for p in snapshot["processlist"]["data"]]
    assert pids == [2, 1]  # memory_percent descending


def test_tui_live_sort_does_not_mutate_store_payload(monkeypatch, fake_store, fake_alerts, fake_config):
    """The shallow store snapshot must not be mutated — the entry is replaced
    by a fresh dict with a freshly sorted list, leaving the original intact."""
    from glances.outputs import glances_curses as tui_mod

    engine = _FakeEngine()
    engine.sort_key = "memory_percent"
    monkeypatch.setattr(tui_mod, "glances_processes", engine)
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)

    original_payload = {
        "data": [
            {"pid": 1, "cpu_percent": 90.0, "memory_percent": 1.0, "name": "a"},
            {"pid": 2, "cpu_percent": 1.0, "memory_percent": 90.0, "name": "b"},
        ],
        "_levels": {},
    }
    original_data = original_payload["data"]
    snapshot = {"processlist": original_payload}
    tui._apply_live_sort(snapshot)
    # Snapshot entry replaced (not the same object) but the original payload
    # and its list keep their original order.
    assert snapshot["processlist"] is not original_payload
    assert [p["pid"] for p in original_data] == [1, 2]


def test_tui_live_sort_noop_without_key(monkeypatch, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    engine = _FakeEngine()
    engine.sort_key = None
    monkeypatch.setattr(tui_mod, "glances_processes", engine)
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)

    payload = {"data": [{"pid": 1, "cpu_percent": 1.0, "memory_percent": 1.0, "name": "a"}], "_levels": {}}
    snapshot = {"processlist": payload}
    tui._apply_live_sort(snapshot)
    assert snapshot["processlist"] is payload  # untouched


# ---------------------------------------------------------------- help overlay


def test_tui_every_hotkey_is_documented(fake_store, fake_alerts, fake_config):
    """Req #1 (exhaustiveness): every dispatched key carries a help group +
    description, and the group is one the overlay actually renders. Guards
    against adding a hotkey without documenting it."""
    from glances.outputs import glances_curses as tui_mod

    for key, spec in tui_mod.Tui._HOTKEYS.items():
        assert spec.get("desc"), f"hotkey {key!r} has no help description"
        assert spec.get("group") in tui_mod.Tui._HELP_GROUPS, f"hotkey {key!r} has an unknown help group"


def test_tui_help_lines_cover_all_hotkeys(fake_store, fake_alerts, fake_config):
    """The generated help body mentions every hotkey from the dispatch table
    (single source of truth → no drift)."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    rendered = "\n".join(cell.text for row in tui._help_lines() for cell in row.cells)
    for key in tui_mod.Tui._HOTKEYS:
        assert f" {key} " in f" {rendered} " or f"{key:>2}" in rendered, f"{key!r} missing from help body"
    # Group headers present.
    for group in tui_mod.Tui._HELP_GROUPS:
        assert group in rendered


def test_tui_h_key_opens_help(fake_store, fake_alerts, fake_config):
    """Pressing 'h' opens the overlay and asks for an immediate repaint."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._view.show_help is False
    assert tui._handle_key(ord("h")) == "repaint"
    assert tui._view.show_help is True
    assert tui._help_scroll == 0


def test_tui_help_close_keys_return_to_stats(fake_store, fake_alerts, fake_config):
    """While help is open, q / ESC / h all close it (and never quit)."""
    from glances.outputs import glances_curses as tui_mod

    for closing in (ord("q"), 27, ord("h")):
        tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
        tui._view.show_help = True
        assert tui._handle_key(closing) == "repaint"
        assert tui._view.show_help is False


def test_tui_help_swallows_stats_hotkeys(monkeypatch, fake_store, fake_alerts, fake_config):
    """An open overlay captures all input: a sort key does NOT reach the
    engine, and the app does not quit on a non-close key."""
    from glances.outputs import glances_curses as tui_mod

    engine = _FakeEngine()
    monkeypatch.setattr(tui_mod, "glances_processes", engine)
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.show_help = True

    assert tui._handle_key(ord("c")) == "ignored"  # 'c' is not a help-nav key
    assert engine.calls == []  # never reached the sort engine
    assert tui._view.show_help is True  # still open


def test_tui_help_scroll_keys(fake_store, fake_alerts, fake_config):
    """Arrow / vim / page keys move the scroll offset; up is floored at 0."""
    import curses

    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.show_help = True

    assert tui._handle_key(curses.KEY_DOWN) == "repaint"
    assert tui._help_scroll == 1
    assert tui._handle_key(ord("j")) == "repaint"
    assert tui._help_scroll == 2
    assert tui._handle_key(curses.KEY_UP) == "repaint"
    assert tui._help_scroll == 1
    # Up past the top floors at 0.
    tui._handle_key(curses.KEY_UP)
    tui._handle_key(curses.KEY_UP)
    assert tui._help_scroll == 0
    # Page down jumps by the page step.
    assert tui._handle_key(curses.KEY_NPAGE) == "repaint"
    assert tui._help_scroll == tui._HELP_PAGE_STEP
    # Home returns to the top.
    assert tui._handle_key(curses.KEY_HOME) == "repaint"
    assert tui._help_scroll == 0


def test_tui_paint_help_renders_title_and_keys(fake_store, fake_alerts, fake_config):
    """`_paint_help` paints the title and at least one documented key."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    # Tall and wide enough for the whole document: this asserts on CONTENT,
    # and the overlay scrolls rather than clips when it does not fit. At 80
    # columns the key list falls back to a single column (the longest
    # description, `4`'s, is 34 chars), which makes it far too tall to fit.
    fake_stdscr.getmaxyx.return_value = (80, 100)
    tui._paint_help(fake_stdscr)

    flat = " ".join(str(call) for call in fake_stdscr.addstr.call_args_list)
    assert "Glances" in flat
    assert "help" in flat
    assert "SORT PROCESSES" in flat
    assert "SHOW/HIDE" in flat
    assert "Quit Glances" in flat


def test_tui_help_shows_config_file(fake_store, fake_alerts):
    """The overlay shows the configuration file actually in use (v4 parity)."""
    from pathlib import Path

    from glances.outputs import glances_curses as tui_mod

    cfg = MagicMock()
    cfg.loaded_sources = [Path("/etc/glances/glances.conf")]
    tui = _make_tui(tui_mod, fake_store, fake_alerts, cfg)
    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (30, 100)
    tui._paint_help(fake_stdscr)

    flat = " ".join(str(call) for call in fake_stdscr.addstr.call_args_list)
    assert "Configuration file:" in flat
    # Compare the painted text, not the call repr: it doubles Windows backslashes.
    painted = [call.args[2] for call in fake_stdscr.addstr.call_args_list]
    assert any(str(cfg.loaded_sources[0]) in text for text in painted)


def test_tui_help_config_file_defaults_note_when_none(fake_store, fake_alerts):
    """No config file loaded → a clear 'built-in defaults' note, not a crash."""
    from glances.outputs import glances_curses as tui_mod

    cfg = MagicMock()
    cfg.loaded_sources = []
    tui = _make_tui(tui_mod, fake_store, fake_alerts, cfg)
    assert "(none" in tui._loaded_config_path()


def test_tui_help_config_path_is_defensive(fake_store, fake_alerts):
    """A config object without `loaded_sources` must not crash the overlay."""
    from glances.outputs import glances_curses as tui_mod

    class _NoSources:
        def get(self, section, key, default=None):
            return default

        @property
        def loaded_sources(self):
            raise AttributeError("nope")

    tui = _make_tui(tui_mod, fake_store, fake_alerts, _NoSources())
    assert tui._loaded_config_path() == ""


def test_tui_help_shows_doc_link(fake_store, fake_alerts, fake_config):
    """The overlay links to the readthedocs interactive-commands page."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    # Tall enough for the whole document (it grew with the SHOW/HIDE keys);
    # when it does not fit, the overlay scrolls rather than clips.
    fake_stdscr.getmaxyx.return_value = (80, 100)
    tui._paint_help(fake_stdscr)

    flat = " ".join(str(call) for call in fake_stdscr.addstr.call_args_list)
    assert "https://glances.readthedocs.io/en/latest/cmds.html#interactive-commands" in flat


def test_tui_help_shows_color_binding(fake_store, fake_alerts, fake_config):
    """The colour-binding legend documents the v5 palette + decorations."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    # Tall enough for the whole document (it grew with the SHOW/HIDE keys);
    # when it does not fit, the overlay scrolls rather than clips.
    fake_stdscr.getmaxyx.return_value = (90, 100)
    tui._paint_help(fake_stdscr)

    flat = " ".join(str(call) for call in fake_stdscr.addstr.call_args_list)
    assert "Color binding:" in flat
    for sample in ("OK", "CAREFUL", "WARNING", "CRITICAL", "Title", "Sort"):
        assert sample in flat
    # The four severities appear twice: plain, then as the highlighted badge.
    assert flat.count("'CRITICAL'") == 2
    assert "an event is ongoing" in flat


def test_tui_help_color_rows_use_real_attributes(fake_store, fake_alerts, fake_config):
    """Each legend sample carries the actual ColorRole / decoration so it
    renders in the colour it documents."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import ColorRole

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    levels, prominent, decorations = tui._help_color_rows()
    by_text = {c.text: c for c in levels.cells}
    assert by_text["OK"].color is ColorRole.OK
    assert by_text["CRITICAL"].color is ColorRole.CRITICAL
    # The plain severity row must NOT be highlighted — it is the counterpart
    # the `prominent` row is meant to contrast with.
    assert all(c.prominent is False for c in levels.cells)
    deco = {c.text: c for c in decorations.cells}
    assert deco["Sort"].underline is True


def test_tui_help_documents_the_prominent_badge(fake_store, fake_alerts, fake_config):
    """The legend carries a row showing every severity as a highlighted badge,
    so the `prominent` decoration is discoverable rather than folk knowledge."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import ColorRole

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    _, prominent, _ = tui._help_color_rows()
    samples = {c.text: c for c in prominent.cells if c.prominent}
    assert set(samples) == {"OK", "CAREFUL", "WARNING", "CRITICAL"}
    assert samples["OK"].color is ColorRole.OK
    assert samples["CRITICAL"].color is ColorRole.CRITICAL


def test_tui_paint_help_clamps_scroll_and_shows_footer(fake_store, fake_alerts, fake_config):
    """On a terminal too short for the whole list, an over-scroll is clamped
    and the scroll footer is shown."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    # Tiny + narrow → single column, content overflows vertically.
    fake_stdscr.getmaxyx.return_value = (8, 30)
    tui._help_scroll = 999  # absurd over-scroll
    tui._paint_help(fake_stdscr)

    # Clamped to a sane bound (< total rows).
    assert tui._help_scroll < 999
    flat = " ".join(str(call) for call in fake_stdscr.addstr.call_args_list)
    assert "more" in flat  # the scroll footer was painted


def test_tui_paint_help_no_footer_when_everything_fits(fake_store, fake_alerts, fake_config):
    """A roomy terminal shows the whole help with no scroll footer."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    # Height grows with every hotkey group; the two-column layout at 120
    # halves it, but "roomy" still has to mean roomy for the CURRENT table.
    fake_stdscr.getmaxyx.return_value = (50, 120)
    tui._paint_help(fake_stdscr)

    flat = " ".join(str(call) for call in fake_stdscr.addstr.call_args_list)
    assert "more" not in flat  # nothing to scroll → no footer


def test_tui_repaint_uses_help_when_open(fake_store, fake_alerts, fake_config):
    """`_repaint` paints the help overlay (not the stats frame) when open."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.show_help = True
    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (24, 80)
    tui._repaint(fake_stdscr)

    flat = " ".join(str(call) for call in fake_stdscr.addstr.call_args_list)
    assert "Glances" in flat and "help" in flat


def test_tui_repaint_brackets_refresh_with_synchronized_output(monkeypatch, fake_store, fake_alerts, fake_config):
    """The terminal write is wrapped in DEC mode 2026 so a frame is never
    displayed half-drawn (ncurses scrolls rows mid-frame, then repairs them)."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    events = []
    monkeypatch.setattr(tui_mod.os, "write", lambda fd, data: events.append((fd, data)))
    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (24, 80)
    fake_stdscr.refresh.side_effect = lambda: events.append("refresh")
    tui._repaint(fake_stdscr)

    assert events == [(1, b"\x1b[?2026h"), "refresh", (1, b"\x1b[?2026l")]


def test_tui_repaint_ends_synchronized_output_when_refresh_fails(monkeypatch, fake_store, fake_alerts, fake_config):
    """A failing refresh must not leave the terminal holding its display."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    written = []
    monkeypatch.setattr(tui_mod.os, "write", lambda fd, data: written.append(data))
    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (24, 80)
    fake_stdscr.refresh.side_effect = curses.error("boom")
    with pytest.raises(curses.error):
        tui._repaint(fake_stdscr)

    assert written == [b"\x1b[?2026h", b"\x1b[?2026l"]


def test_tui_q_key_fires_on_quit_callback(monkeypatch, fake_store, fake_alerts, fake_config):
    """Pressing 'q' fires the on_quit callback so the main loop can shut down."""
    from glances.outputs import glances_curses as tui_mod

    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (24, 80)
    fake_stdscr.getch.side_effect = [ord("q"), -1, -1]

    monkeypatch.setattr(tui_mod, "_safe_curses_wrapper", lambda fn: fn(fake_stdscr))

    fired: list[bool] = []
    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
        on_quit=lambda: fired.append(True),
    )
    tui.start()
    tui.join(timeout=1.0)
    assert fired == [True]


# ---------------------------------------------------------------- header line


def test_paint_header_places_first_left_and_last_right(fake_store, fake_alerts, fake_config):
    """Header: first block flush-left at x=0; last block's right edge near max_x."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, PluginBlock, Row

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    left = PluginBlock(name="system", rows=[Row(cells=[Cell(text="myhost Ubuntu")])])
    right = PluginBlock(name="uptime", rows=[Row(cells=[Cell(text="Uptime: 3d04h")])])

    fake_stdscr = MagicMock()
    height = tui._paint_header(fake_stdscr, [left, right], y0=0, max_x=80)

    assert height == 1
    calls = [(c.args[0], c.args[1], c.args[2]) for c in fake_stdscr.addstr.call_args_list]
    # Left block at x=0.
    assert any(y == 0 and x == 0 and "myhost" in text for (y, x, text) in calls)
    # Right block flush-right: its x is max_x - width("Uptime: 3d04h").
    expected_right_x = 80 - len("Uptime: 3d04h")
    assert any(y == 0 and x == expected_right_x and "Uptime" in text for (y, x, text) in calls)


def test_paint_header_two_blocks_unchanged(fake_store, fake_alerts, fake_config):
    """REGRESSION GUARD: the 2-block path (system/uptime, no middle block)
    must stay byte-for-byte equivalent to the pre-ip painter behaviour.
    """
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, PluginBlock, Row

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    left = PluginBlock(name="system", rows=[Row(cells=[Cell(text="myhost Ubuntu")])])
    right = PluginBlock(name="uptime", rows=[Row(cells=[Cell(text="Uptime: 3d04h")])])

    fake_stdscr = MagicMock()
    height = tui._paint_header(fake_stdscr, [left, right], y0=0, max_x=80)

    assert height == 1
    calls = [(c.args[0], c.args[1], c.args[2]) for c in fake_stdscr.addstr.call_args_list]
    assert any(y == 0 and x == 0 and "myhost" in text for (y, x, text) in calls)
    expected_right_x = 80 - len("Uptime: 3d04h")
    assert any(y == 0 and x == expected_right_x and "Uptime" in text for (y, x, text) in calls)


def test_paint_header_packs_middle_block_between_first_and_last(fake_store, fake_alerts, fake_config):
    """Header with 3 blocks (system/ip/uptime): first flush-left, middle
    packed after it, last flush-right — v4 parity (`system … ip … uptime`).
    """
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, ColorRole, PluginBlock, Row

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    system = PluginBlock(name="system", rows=[Row(cells=[Cell(text="myhost Ubuntu")])])
    ip = PluginBlock(
        name="ip",
        rows=[Row(cells=[Cell(text="IP", color=ColorRole.HEADER), Cell(text="192.168.1.10/24")])],
    )
    uptime = PluginBlock(name="uptime", rows=[Row(cells=[Cell(text="Uptime: 3d04h")])])

    fake_stdscr = MagicMock()
    max_x = 120
    height = tui._paint_header(fake_stdscr, [system, ip, uptime], y0=0, max_x=max_x)

    assert height == 1
    calls = [(c.args[0], c.args[1], c.args[2]) for c in fake_stdscr.addstr.call_args_list]
    uptime_x = max_x - len("Uptime: 3d04h")

    # First block flush-left.
    assert any(y == 0 and x == 0 and "myhost" in text for (y, x, text) in calls)
    # Middle block (ip) painted after the first block and before the
    # flush-right last block.
    assert any(
        y == 0 and system.width < x < uptime_x and ("IP" in text or "192.168.1.10" in text) for (y, x, text) in calls
    )
    # Last block flush-right.
    assert any(y == 0 and x == uptime_x and "Uptime" in text for (y, x, text) in calls)


def test_paint_header_right_aligns_uptime_and_now_as_a_group(fake_store, fake_alerts, fake_config):
    """Header with 4 blocks: `system`/`ip` packed left, `uptime`/`now`
    right-aligned as one group with `now` flush against the right edge.
    """
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, ColorRole, PluginBlock, Row

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    system = PluginBlock(name="system", rows=[Row(cells=[Cell(text="myhost Ubuntu")])])
    ip = PluginBlock(
        name="ip",
        rows=[Row(cells=[Cell(text="IP", color=ColorRole.HEADER), Cell(text="192.168.1.10/24")])],
    )
    uptime = PluginBlock(name="uptime", rows=[Row(cells=[Cell(text="Uptime: 3d04h")])])
    now = PluginBlock(name="now", rows=[Row(cells=[Cell(text="2026-07-25 11:30:00")])])

    fake_stdscr = MagicMock()
    max_x = 120
    height = tui._paint_header(fake_stdscr, [system, ip, uptime, now], y0=0, max_x=max_x)

    assert height == 1
    calls = [(c.args[0], c.args[1], c.args[2]) for c in fake_stdscr.addstr.call_args_list]
    now_x = max_x - now.width
    uptime_x = now_x - tui._HEADER_GAP - uptime.width

    # Left group.
    assert any(y == 0 and x == 0 and "myhost" in text for (y, x, text) in calls)
    assert any(
        y == 0 and system.width < x < uptime_x and ("IP" in text or "192.168.1.10" in text) for (y, x, text) in calls
    )
    # Right group: uptime then now, now's right edge exactly at max_x.
    assert any(y == 0 and x == uptime_x and "Uptime" in text for (y, x, text) in calls)
    assert any(y == 0 and x == now_x and "2026-07-25 11:30:00" in text for (y, x, text) in calls)


def test_paint_header_right_group_never_overlaps_the_left_group(fake_store, fake_alerts, fake_config):
    """On a terminal too narrow for both groups the right group is pushed past
    the left-packed blocks rather than painted over them."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, PluginBlock, Row

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    system = PluginBlock(name="system", rows=[Row(cells=[Cell(text="myhost Ubuntu 24.04 LTS 64bit")])])
    uptime = PluginBlock(name="uptime", rows=[Row(cells=[Cell(text="Uptime: 3d04h")])])
    now = PluginBlock(name="now", rows=[Row(cells=[Cell(text="2026-07-25 11:30:00")])])

    fake_stdscr = MagicMock()
    max_x = 40  # smaller than system.width + uptime.width + gap + now.width
    tui._paint_header(fake_stdscr, [system, uptime, now], y0=0, max_x=max_x)

    calls = [(c.args[0], c.args[1], c.args[2]) for c in fake_stdscr.addstr.call_args_list]
    painted_x = [x for (y, x, text) in calls if y == 0 and "Uptime" in text]
    assert painted_x, "uptime must still be painted"
    assert all(x > system.width for x in painted_x)


def test_paint_header_empty_returns_zero(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    assert tui._paint_header(MagicMock(), [], y0=0, max_x=80) == 0


def test_paint_shifts_top_row_below_header(fake_store, fake_alerts, fake_config):
    """When a header is present, a separator sits at y=1 and the top row at y=2."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, Frame, PluginBlock, Row

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    frame = Frame(
        header=[PluginBlock(name="system", rows=[Row(cells=[Cell(text="myhost")])])],
        top=[PluginBlock(name="cpu", rows=[Row(cells=[Cell(text="CPU 5%")])])],
    )
    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (24, 80)
    tui._paint(fake_stdscr, frame)

    calls = [(c.args[0], c.args[2]) for c in fake_stdscr.addstr.call_args_list]
    # Header on row 0, separator (─) on row 1, CPU top-row on row 2.
    assert any(y == 0 and "myhost" in text for (y, text) in calls)
    assert any(y == 1 and "─" in text for (y, text) in calls)
    assert any(y == 2 and "CPU" in text for (y, text) in calls)


def test_separator_default_enabled_uses_box_drawing_char(fake_store, fake_alerts, fake_config):
    """Default separator glyph is ─ (U+2500), not the ASCII hyphen."""
    from glances.outputs import glances_curses as tui_mod

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    assert tui._separator_enabled is True
    fake_stdscr = MagicMock()
    tui._paint_separator(fake_stdscr, y=3, x0=0, width=20)
    drawn = [c.args[2] for c in fake_stdscr.addstr.call_args_list]
    assert any("─" in text for text in drawn)
    # The old ASCII-hyphen rule must be gone.
    assert not any(set(text) == {"-"} for text in drawn)


def test_separator_disabled_paints_nothing(fake_store, fake_alerts):
    """[outputs] separator=False → _paint_separator draws no glyph."""
    from glances.outputs import glances_curses as tui_mod

    cfg = MagicMock()
    cfg.get.side_effect = lambda section, key, default=None: (
        False if (section, key) == ("outputs", "separator") else default
    )
    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=cfg,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    assert tui._separator_enabled is False
    fake_stdscr = MagicMock()
    tui._paint_separator(fake_stdscr, y=3, x0=0, width=20)
    fake_stdscr.addstr.assert_not_called()


def test_disable_unicode_flag_beats_separator_config(fake_store, fake_alerts):
    """--disable-unicode → no ─ rule, even with [outputs] separator=True.

    v4 parity (glances/main.py: "Unicode => No separator"); the command line
    overrides the configuration file (v4 d2836579).
    """
    from glances.outputs import glances_curses as tui_mod

    cfg = MagicMock()
    cfg.get.side_effect = lambda section, key, default=None: (
        True if (section, key) == ("outputs", "separator") else default
    )
    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=cfg,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
        disable_unicode=True,
    )
    assert tui._separator_enabled is False
    fake_stdscr = MagicMock()
    tui._paint_separator(fake_stdscr, y=3, x0=0, width=20)
    fake_stdscr.addstr.assert_not_called()


def test_separator_disabled_renders_blank_line(fake_store, fake_alerts):
    """[outputs] separator=False → separator rows are blank, layout preserved.

    The top row still lands at y=2 (header y=0, blank separator y=1), so the
    vertical rhythm matches the enabled case — only the ─ glyph disappears."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, Frame, PluginBlock, Row

    cfg = MagicMock()
    cfg.get.side_effect = lambda section, key, default=None: (
        False if (section, key) == ("outputs", "separator") else default
    )
    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=cfg,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )
    frame = Frame(
        header=[PluginBlock(name="system", rows=[Row(cells=[Cell(text="myhost")])])],
        top=[PluginBlock(name="cpu", rows=[Row(cells=[Cell(text="CPU 5%")])])],
    )
    fake_stdscr = MagicMock()
    fake_stdscr.getmaxyx.return_value = (24, 80)
    tui._paint(fake_stdscr, frame)

    calls = [(c.args[0], c.args[2]) for c in fake_stdscr.addstr.call_args_list]
    # No box-drawing rule anywhere.
    assert not any("─" in text for (_y, text) in calls)
    # But the blank separator row is still reserved: top row remains at y=2.
    assert any(y == 0 and "myhost" in text for (y, text) in calls)
    assert any(y == 2 and "CPU" in text for (y, text) in calls)


# ------------------------------------------------- TOP-row responsive degrade


# Realistic TOP set (quicklook / cpu / mem / memswap / load) with representative
# payloads + fields lifted from the per-plugin render-curses tests, so the
# measured PluginBlock widths are real and the degradation cascade actually
# triggers at a narrow ``max_x``. Driving the real renderers (not mocks) is the
# whole point: the fitted-frame loop keys on ``PluginBlock.width``, which only
# means something when the blocks carry real content. With this set the natural
# TOP width is ~144 cols, so a 120-col terminal forces degradation while a
# 400-col one takes the no-degradation early return.
_TOP_PAYLOADS = {
    "quicklook": {
        "cpu": 20.0,
        "mem": 42.0,
        "swap": 10.0,
        "load": 25.0,
        "_levels": {
            "cpu": {"level": "ok", "prominent": True},
            "mem": {"level": "ok", "prominent": True},
            "load": {"level": "ok", "prominent": True},
        },
    },
    "cpu": {
        "total": 4.5,
        "user": 3.8,
        "system": 0.7,
        "idle": 95.5,
        "nice": 0.0,
        "iowait": 0.5,
        "irq": 0.0,
        "steal": 0.0,
        "guest": 0.1,
        "ctx_switches": 6727.5,
        "interrupts": 3000.4,
        "soft_interrupts": 1782.5,
        "_levels": {"total": {"level": "ok", "prominent": True}},
    },
    "mem": {
        "total": 16_421_208_064,
        "available": 7_691_833_344,
        "percent": 53.2,
        "used": 8_729_374_720,
        "free": 2_740_531_200,
        "active": 6_184_337_408,
        "inactive": 4_744_855_552,
        "buffers": 194_555_904,
        "cached": 4_538_667_008,
        "_levels": {"percent": {"level": "careful", "prominent": True}},
    },
    "memswap": {
        "total": 16 * 1024**3,
        "used": 4 * 1024**3,
        "free": 12 * 1024**3,
        "percent": 25.0,
        "sin": 100_000.0,
        "sout": 0.0,
        "_levels": {"percent": {"level": "ok", "prominent": True}},
    },
    "load": {
        "min1": 0.857,
        "min5": 0.716,
        "min15": 0.801,
        "cpucore": 16,
        "_levels": {"min15": {"level": "ok", "prominent": True}},
    },
}

_TOP_FIELDS = {
    "quicklook": {
        "cpu": {"unit": "percent"},
        "mem": {"unit": "percent"},
        "load": {"unit": "percent"},
    },
    "cpu": {
        "total": {"unit": "percent", "watched": True, "prominent": True, "label": "CPU"},
        "user": {"unit": "percent"},
        "system": {"unit": "percent"},
        "idle": {"unit": "percent"},
        "nice": {"unit": "percent"},
        "iowait": {"unit": "percent"},
        "irq": {"unit": "percent"},
        "steal": {"unit": "percent"},
        "guest": {"unit": "percent"},
        "ctx_switches": {"unit": "number", "rate": True, "short_name": "ctx_sw"},
        "interrupts": {"unit": "number", "rate": True, "short_name": "inter"},
        "soft_interrupts": {"unit": "number", "rate": True, "short_name": "sw_int"},
    },
    "mem": {
        "total": {"unit": "bytes", "label": "total"},
        "available": {"unit": "bytes", "label": "avail"},
        "percent": {"unit": "percent", "label": "MEM", "watched": True, "prominent": True},
        "used": {"unit": "bytes", "label": "used"},
        "free": {"unit": "bytes", "label": "free"},
        "active": {"unit": "bytes", "label": "active"},
        "inactive": {"unit": "bytes", "label": "inactive"},
        "buffers": {"unit": "bytes", "label": "buffers"},
        "cached": {"unit": "bytes", "label": "cached"},
    },
    "memswap": {
        "total": {"unit": "bytes"},
        "used": {"unit": "bytes"},
        "free": {"unit": "bytes"},
        "percent": {"unit": "percent", "watched": True, "prominent": True},
        "sin": {"unit": "bytespers", "rate": True},
        "sout": {"unit": "bytespers", "rate": True},
    },
    "load": {
        "min1": {"unit": "float", "label": "1 min", "watched": True},
        "min5": {"unit": "float", "label": "5 min", "watched": True, "prominent": True},
        "min15": {"unit": "float", "label": "15 min", "watched": True, "prominent": True},
        "cpucore": {"unit": "number", "internal": True},
    },
}


@pytest.fixture
def make_tui_with_top(fake_alerts, fake_config):
    """Build a ``Tui`` whose registry is a full, realistic TOP set.

    The store snapshot and fields drive the real cpu/mem/quicklook/memswap/load
    curses renderers, so ``PluginBlock.width`` reflects genuine content and the
    measure-driven cascade behaves as it would on a real terminal.
    """
    from glances.outputs import glances_curses as tui_mod

    def _factory():
        store = MagicMock()
        store.as_dict.return_value = {name: dict(p) for name, p in _TOP_PAYLOADS.items()}
        alerts = MagicMock()
        alerts.get_history.return_value = []
        alerts.get_ongoing.return_value = {}
        alerts.get_ongoing_since.return_value = {}
        alerts.is_initializing.return_value = False
        return tui_mod.Tui(
            store=store,
            alerts=alerts,
            config=fake_config,
            registry=[
                ("quicklook", False),
                ("cpu", False),
                ("mem", False),
                ("memswap", False),
                ("load", False),
            ],
            fields_by_plugin={name: dict(f) for name, f in _TOP_FIELDS.items()},
            refresh_interval=0.01,
        )

    return _factory


def test_degrade_steps_order():
    """The cascade order is the maintainer's v4 spec a→g, exported as a list."""
    from glances.outputs.glances_curses import _DEGRADE_STEPS

    assert _DEGRADE_STEPS == [
        ("mem_cols", 1),
        ("cpu_cols", 2),
        ("cpu_cols", 1),
        ("quicklook_freq_only", True),
        ("hide_quicklook", True),
        ("hide_memswap", True),
        ("hide_gpu", True),
    ]


def test_wide_terminal_no_degradation(make_tui_with_top):
    """A roomy terminal keeps every TOP plugin at full width (no degradation)."""
    tui = make_tui_with_top()
    natural = tui._build_frame(max_x=400)
    fitted = tui._build_fitted_frame(max_x=400)
    # All TOP plugins present.
    assert {"quicklook", "cpu", "mem", "memswap", "load"} <= {b.name for b in fitted.top}
    # Byte-for-byte the same widths as the non-degraded frame (early return).
    assert [b.width for b in fitted.top] == [b.width for b in natural.top]


def test_narrow_terminal_drops_load_never(make_tui_with_top):
    """A narrow terminal degrades cols / blocks but never clips LOAD, and the
    resulting TOP row actually fits ``max_x`` (the painter's own fit test)."""
    tui = make_tui_with_top()
    # Sanity: the natural row genuinely overflows 120 cols, so the cascade runs.
    natural = tui._build_frame(max_x=120)
    nat_w = [b.width for b in natural.top]
    assert sum(nat_w) + max(0, len(nat_w) - 1) * tui._TOP_GAP_MIN > 120

    frame = tui._build_fitted_frame(max_x=120)
    names = {b.name for b in frame.top}
    # LOAD must survive (the whole point of the cascade).
    assert "load" in names
    # The fitted top row must actually fit, mirroring the painter's fit rule.
    widths = [b.width for b in frame.top]
    assert sum(widths) + max(0, len(widths) - 1) * tui._TOP_GAP_MIN <= 120
    assert tui._top_fits(frame, 120) is True


def test_extreme_narrow_keeps_protected_blocks(make_tui_with_top):
    """Limit behaviour: an absurdly narrow ``max_x`` the cascade can never
    satisfy must not raise or loop forever. The cascade exhausts its hide
    steps (quicklook / memswap gone) but the protected blocks cpu/mem/load
    always survive — LOAD is protected by design, so the minimal degraded row
    can still exceed ``max_x`` (and curses clips). This documents that
    intended residual."""
    tui = make_tui_with_top()
    frame = tui._build_fitted_frame(max_x=20)
    names = {b.name for b in frame.top}
    # Protected blocks never hidden, even when the row cannot fit.
    assert {"cpu", "mem", "load"} <= names
    # The cascade exhausted its hide steps.
    assert "quicklook" not in names
    assert "memswap" not in names


# ------------------------------------------- RIGHT-sidebar processlist width
#
# The processlist block is painted in the RIGHT sidebar at
# ``right_width = max_x - left_width - _SIDEBAR_SEPARATOR_GAP``. ``Tui``
# computes that width and feeds it to the renderer as ``view["right_width"]``
# so it can drop low-priority columns to keep ``Command`` readable. A wide
# terminal leaves enough room for all 13 columns; a narrow one forces a drop.
# A realistic processlist payload + at least one LEFT plugin (network) make the
# sidebar split non-trivial, so the measured ``left_width`` is genuine.

# Realistic processlist payload + fields, lifted from
# ``tests/test_plugin_processlist_render_curses.py`` so the real renderer
# produces genuine column widths.
_PROC_FIELDS = {
    "pid": {"unit": "number", "primary_key": True},
    "name": {"unit": "string"},
    "username": {"unit": "string"},
    "status": {"unit": "string", "watched": True, "threshold_type": "categorical"},
    "nice": {"unit": "number", "watched": True, "threshold_type": "categorical"},
    "num_threads": {"unit": "number"},
    "cpu_percent": {"unit": "percent", "watched": True, "prominent": False},
    "memory_percent": {"unit": "percent", "watched": True, "prominent": False},
    "cmdline": {"unit": "list"},
    "cpu_num": {"unit": "number"},
    "memory_info": {"unit": "byte", "internal": True},
    "io_counters": {"unit": "byte", "internal": True},
    "time_since_update": {"unit": "second", "internal": True},
}


def _proc(**overrides):
    base = {
        "pid": 1234,
        "name": "python3",
        "username": "alice",
        "status": "S",
        "nice": 0,
        "num_threads": 4,
        "cpu_percent": 12.5,
        "memory_percent": 3.1,
        "cmdline": ["python3", "myscript.py"],
        "cpu_num": 2,
        "memory_info": {"rss": 32 * 1024**2, "vms": 120 * 1024**2},
        "io_counters": [0, 0, 0, 0, 1],
        "cpu_times": {"user": 1.0, "system": 0.5},
        "time_since_update": 1.0,
    }
    base.update(overrides)
    return base


_BODY_PAYLOADS = {
    "processlist": {
        "data": [
            _proc(pid=1, cpu_percent=78.4, memory_percent=12.5, name="hot"),
            _proc(pid=42, cpu_percent=12.5, memory_percent=3.1, name="med"),
            _proc(pid=512, cpu_percent=0.5, memory_percent=0.2, username="root", name="sshd"),
        ],
        "_levels": {},
    },
    "network": {
        "data": [
            {"interface_name": "eth0", "bytes_recv": 1000, "bytes_sent": 500, "is_up": True, "time_since_update": 1.0},
            {"interface_name": "lo", "bytes_recv": 0, "bytes_sent": 0, "is_up": True, "time_since_update": 1.0},
        ],
        "_levels": {},
    },
}

_BODY_FIELDS = {
    "processlist": _PROC_FIELDS,
    "network": {
        "interface_name": {"unit": "string", "primary_key": True},
        "bytes_recv": {"unit": "bytespers", "rate": True, "watched": True},
        "bytes_sent": {"unit": "bytespers", "rate": True, "watched": True},
    },
}


@pytest.fixture
def make_tui_with_body(fake_alerts, fake_config):
    """Build a ``Tui`` with a realistic body: ``processlist`` in the RIGHT
    slot and ``network`` in the LEFT slot, so the sidebar split is non-trivial
    and the right-sidebar width fed to the processlist renderer is genuine.
    """
    from glances.outputs import glances_curses as tui_mod

    def _factory():
        store = MagicMock()
        store.as_dict.return_value = {name: dict(p) for name, p in _BODY_PAYLOADS.items()}
        alerts = MagicMock()
        alerts.get_history.return_value = []
        alerts.get_ongoing.return_value = {}
        alerts.get_ongoing_since.return_value = {}
        alerts.is_initializing.return_value = False
        return tui_mod.Tui(
            store=store,
            alerts=alerts,
            config=fake_config,
            registry=[
                ("network", False),
                ("processlist", True),
            ],
            fields_by_plugin={name: dict(f) for name, f in _BODY_FIELDS.items()},
            refresh_interval=0.01,
        )

    return _factory


def test_right_width_passed_and_narrows_columns(make_tui_with_body):
    """A narrow terminal: the right sidebar is small, so the processlist
    renderer drops columns (fewer than the full 14 header cells) while always
    keeping ``Command``."""
    tui = make_tui_with_body()
    frame = tui._build_fitted_frame(max_x=95)
    proc = next(b for b in frame.right if b.name == "processlist")
    header = proc.rows[0]
    assert len(header.cells) < 14
    assert any("Command" in c.text for c in header.cells)


def test_wide_terminal_keeps_all_proclist_columns(make_tui_with_body):
    """A roomy terminal leaves the right sidebar wide enough for every
    column — all 14 header cells survive."""
    tui = make_tui_with_body()
    frame = tui._build_fitted_frame(max_x=400)
    proc = next(b for b in frame.right if b.name == "processlist")
    assert len(proc.rows[0].cells) == 14


def test_right_width_is_published_even_without_a_processlist_block(fake_alerts, fake_config):
    """The alert block always exists in the RIGHT column, so the width hint
    must not be gated on a processlist block being present."""
    from unittest.mock import MagicMock

    store = MagicMock()
    store.as_dict.return_value = {}
    alerts = MagicMock()
    alerts.get_history.return_value = []
    alerts.is_initializing.return_value = False
    alerts.get_ongoing.return_value = {}
    alerts.get_ongoing_since.return_value = {}
    tui = _tui_with(store, alerts, fake_config, [], {})

    frame = tui._build_fitted_frame(max_x=100, max_y=40)
    assert [b.name for b in frame.right] == ["alert"]  # no processlist block present
    view = tui._build_view(100)
    tui._fit_right_width(view, frame, 100)
    assert isinstance(view["right_width"], int)
    assert view["right_width"] > 0


def test_right_width_is_not_published_when_the_right_column_is_empty(fake_alerts, fake_config):
    from unittest.mock import MagicMock

    from glances.outputs.curses_renderer import Frame

    store = MagicMock()
    store.as_dict.return_value = {}
    tui = _tui_with(store, fake_alerts, fake_config, [], {})
    view = tui._build_view(100)
    empty = Frame(header=[], top=[], left=[], right=[])
    tui._fit_right_width(view, empty, 100)
    assert "right_width" not in view


def test_only_right_width_key_is_published(make_tui_with_body):
    """One mechanism, one name — the retired processlist-only key is gone.

    Built from two literal fragments (rather than the name itself) so this
    regression test does not itself reintroduce the retired key into the
    codebase."""
    tui = make_tui_with_body()
    view = tui._build_view(100)
    frame = tui._build_fitted_frame(max_x=100, max_y=40)
    tui._fit_right_width(view, frame, 100)
    retired_key = "proclist" + "_width"
    assert retired_key not in view
    assert view["right_width"] > 0


def test_alert_block_still_renders_last_in_the_right_column(make_tui_with_body):
    """§11 — moving the append before the sort must not move the block."""
    tui = make_tui_with_body()
    frame = tui._build_fitted_frame(max_x=120, max_y=45)
    assert frame.right[-1].name == "alert"


def test_alert_block_is_appended_exactly_once(make_tui_with_body):
    tui = make_tui_with_body()
    frame = tui._build_fitted_frame(max_x=120, max_y=45)
    assert [b.name for b in frame.right].count("alert") == 1


def test_alert_hotkey_hides_block_and_reclaims_rows(make_tui_with_body):
    """Hiding active alerts frees the header and separator as well as incident rows."""
    tui = make_tui_with_body()
    tui.alerts.get_ongoing.return_value = {("cpu", "core0", "total"): "warning"}
    tui.store.as_dict.return_value["processlist"]["data"] = [_proc(pid=i) for i in range(1, 51)]

    shown = tui._build_fitted_frame(max_x=120, max_y=24)
    assert shown.right[-1].name == "alert"
    assert shown.right[-1].data_pinned == 1

    tui._handle_key(ord("l"))
    hidden = tui._build_fitted_frame(max_x=120, max_y=24)
    assert [b.name for b in hidden.right] == ["processlist"]
    assert hidden.right[0].height == tui._body_geometry(hidden, 24)[1]

    tui._handle_key(ord("l"))
    restored = tui._build_fitted_frame(max_x=120, max_y=24)
    assert restored.right[-1].name == "alert"
    assert restored.right[-1].data_pinned == 1


def test_alert_block_never_overflows_the_right_column(make_tui_with_body):
    """No emitted row exceeds the painted block width, at any terminal size.

    ``make_tui_with_body``'s default alerts stub is empty history / no
    ongoing alerts, which collapses the block to the 1-row placeholder and
    never exercises the grid at all. Give it 20 ongoing (fully-evicted, no
    matching history) incidents so the grid genuinely renders, and compare
    against the real painted width (``view["right_width"]``), not ``max_x``
    — the alert block is only one of several blocks sharing the row.
    """
    tui = make_tui_with_body()
    tui.alerts.get_history.return_value = []
    tui.alerts.get_ongoing.return_value = {("cpu", f"core{i}", "total"): "warning" for i in range(20)}
    tui.alerts.get_ongoing_since.return_value = {}
    for max_x in (80, 96, 120, 200):
        view = tui._build_view(max_x)
        frame = tui._build_fitted_frame(max_x=max_x, max_y=45)
        frame = tui._fit_right_width(view, frame, max_x)
        block = next(b for b in frame.right if b.name == "alert")
        assert len(block.rows) > 1, "grid did not actually render"
        assert block.width <= view["right_width"]


def test_right_width_rebuild_skipped_at_unchanged_width(make_tui_with_body, monkeypatch):
    """The fit seeds the ``right_width`` the previous fit settled on for the
    same terminal width, so ``_fit_right_width``'s extra ``build_frame`` call
    only fires on the first repaint and on a resize — not on every repaint."""
    from glances.outputs import glances_curses as tui_mod

    tui = make_tui_with_body()
    calls = []
    original_build_frame = tui_mod.build_frame

    def spy(*args, **kwargs):
        calls.append(1)
        return original_build_frame(*args, **kwargs)

    monkeypatch.setattr(tui_mod, "build_frame", spy)

    tui._build_fitted_frame(max_x=95)
    first_frame_calls = len(calls)
    calls.clear()
    tui._build_fitted_frame(max_x=95)  # same width again — no resize
    second_frame_calls = len(calls)
    calls.clear()
    tui._build_fitted_frame(max_x=120)  # resize — the seed no longer applies
    resized_frame_calls = len(calls)

    assert first_frame_calls == 2
    assert second_frame_calls == 1
    assert resized_frame_calls == 2


def test_seeded_right_width_frame_matches_unseeded(make_tui_with_body):
    """Skipping the rebuild must not change what is painted: the seeded frame
    is the one a fresh, unseeded fit produces at the same width."""
    import dataclasses

    seeded = make_tui_with_body()
    seeded._build_fitted_frame(max_x=95)
    frame_seeded = seeded._build_fitted_frame(max_x=95)
    frame_fresh = make_tui_with_body()._build_fitted_frame(max_x=95)

    assert dataclasses.asdict(frame_seeded) == dataclasses.asdict(frame_fresh)


def test_hide_gpu_is_last_cascade_step():
    from glances.outputs.glances_curses import _DEGRADE_STEPS

    keys = [k for k, _ in _DEGRADE_STEPS]
    assert keys[-1] == "hide_gpu"
    # Ordering contract: gpu hidden only after quicklook + memswap.
    assert keys.index("hide_memswap") < keys.index("hide_gpu")


def test_fit_header_progressively_degrades(fake_store, fake_alerts, fake_config):
    """Header line (system … ip … uptime) degrades in the maintainer order as
    the terminal narrows: full → drop system OS-info → hide ip → hide uptime.

    Thresholds are computed from the real block widths so the test does not
    hardcode fragile pixel counts; it asserts which level ``_build_fitted_frame``
    settles on at each straddled width."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.as_dict.return_value = {
        "system": {"hostname": "host", "hr_name": "Ubuntu 24.04 64bit / Linux 6.17", "_levels": {}},
        "ip": {"address": "192.168.1.100", "mask_cidr": 24, "_levels": {}},
        "uptime": {"seconds": 3600, "_levels": {}},
    }
    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("system", False), ("ip", False), ("uptime", False)],
        fields_by_plugin={
            "system": {"hostname": {"unit": "string"}, "hr_name": {"unit": "string"}},
            "ip": {"address": {"unit": "string"}, "mask_cidr": {"unit": "number"}},
            "uptime": {"seconds": {"unit": "seconds"}},
        },
        refresh_interval=0.01,
    )

    def _flat(block):
        return " ".join(c.text for r in block.rows for c in r.cells)

    gap = tui_mod.Tui._HEADER_GAP

    # Measure real widths at a very wide terminal (level 0 — everything shown).
    wide = tui._build_fitted_frame(1000)
    assert [b.name for b in wide.header] == ["system", "ip", "uptime"]
    w = {b.name: b.width for b in wide.header}
    assert "Ubuntu" in _flat(next(b for b in wide.header if b.name == "system"))

    # Short-system width (hostname only) via the hide_os_info view.
    short_view = {**tui._build_view(1000), "hide_os_info": True}
    w_sys_short = next(b.width for b in tui._frame_for_view(short_view).header if b.name == "system")

    # Level 1 — too narrow for the OS-info, but short system + ip + uptime fit.
    f1 = tui._build_fitted_frame(w_sys_short + gap + w["ip"] + gap + w["uptime"])
    assert [b.name for b in f1.header] == ["system", "ip", "uptime"]
    assert "Ubuntu" not in _flat(next(b for b in f1.header if b.name == "system"))

    # Level 2 — ip dropped (only short system + uptime fit).
    f2 = tui._build_fitted_frame(w_sys_short + gap + w["uptime"])
    assert [b.name for b in f2.header] == ["system", "uptime"]

    # Level 3 — uptime dropped too (only the hostname survives).
    f3 = tui._build_fitted_frame(w_sys_short)
    assert [b.name for b in f3.header] == ["system"]


def test_os_info_is_dropped_before_the_now_block(fake_store, fake_alerts, fake_config):
    """The system OS/kernel string is static host metadata, so it is shrunk
    away before any live block is hidden: the first notch of width pressure
    costs the OS-info, not `now`. `now` only goes at the next notch, which
    brings the banner back to the v4 `system … ip … uptime` layout."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.as_dict.return_value = {
        "system": {"hostname": "host", "hr_name": "Ubuntu 24.04 64bit / Linux 6.17", "_levels": {}},
        "ip": {"address": "192.168.1.100", "mask_cidr": 24, "_levels": {}},
        "uptime": {"seconds": 3600, "_levels": {}},
        "now": {"custom": "2026-07-25 11:30:00 CEST", "iso": "2026-07-25T11:30:00+02:00", "_levels": {}},
    }
    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("system", False), ("ip", False), ("uptime", False), ("now", False)],
        fields_by_plugin={
            "system": {"hostname": {"unit": "string"}, "hr_name": {"unit": "string"}},
            "ip": {"address": {"unit": "string"}, "mask_cidr": {"unit": "number"}},
            "uptime": {"seconds": {"unit": "seconds"}},
            "now": {"custom": {"unit": "string"}, "iso": {"unit": "string"}},
        },
        refresh_interval=0.01,
    )
    gap = tui_mod.Tui._HEADER_GAP

    # Wide terminal: the four blocks, now last.
    wide = tui._build_fitted_frame(1000)
    assert [b.name for b in wide.header] == ["system", "ip", "uptime", "now"]
    w = {b.name: b.width for b in wide.header}

    # Short-system width (hostname only) via the hide_os_info view.
    short_view = {**tui._build_view(1000), "hide_os_info": True}
    w_sys_short = next(b.width for b in tui._frame_for_view(short_view).header if b.name == "system")

    # One char short of the full banner → the OS-info is dropped, the four
    # blocks all survive.
    narrow = tui._build_fitted_frame(w["system"] + gap + w["ip"] + gap + w["uptime"] + gap + w["now"] - 1)
    assert [b.name for b in narrow.header] == ["system", "ip", "uptime", "now"]
    system_text = " ".join(c.text for r in next(b for b in narrow.header if b.name == "system").rows for c in r.cells)
    assert "Ubuntu" not in system_text

    # One notch further → `now` goes, leaving the v4 banner (hostname only).
    narrower = tui._build_fitted_frame(w_sys_short + gap + w["ip"] + gap + w["uptime"] + gap + w["now"] - 1)
    assert [b.name for b in narrower.header] == ["system", "ip", "uptime"]


def test_ip_location_is_dropped_before_the_os_info(fake_store, fake_alerts, fake_config):
    """The ip geolocation string (`[ip] public_template`) is the very first
    thing sacrificed after the opt-in cloud block: it is the widest, least
    essential segment of the banner, and the addresses survive it. The
    system OS/kernel string only goes at the next notch."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.as_dict.return_value = {
        "system": {"hostname": "host", "hr_name": "Ubuntu 24.04 64bit / Linux 6.17", "_levels": {}},
        "ip": {
            "address": "192.168.1.100",
            "mask_cidr": 24,
            "public_address": "1.2.3.4",
            "public_info_human": "Wonderland/Rabbit Hole",
            "_levels": {},
        },
        "uptime": {"seconds": 3600, "_levels": {}},
    }
    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("system", False), ("ip", False), ("uptime", False)],
        fields_by_plugin={
            "system": {"hostname": {"unit": "string"}, "hr_name": {"unit": "string"}},
            "ip": {"address": {"unit": "string"}, "mask_cidr": {"unit": "number"}},
            "uptime": {"seconds": {"unit": "seconds"}},
        },
        refresh_interval=0.01,
    )

    def _flat(frame, name):
        block = next(b for b in frame.header if b.name == name)
        return " ".join(c.text for r in block.rows for c in r.cells)

    gap = tui_mod.Tui._HEADER_GAP

    wide = tui._build_fitted_frame(1000)
    assert "Wonderland" in _flat(wide, "ip")
    assert "Ubuntu" in _flat(wide, "system")
    w = {b.name: b.width for b in wide.header}

    # One char short of the full banner → the geolocation goes, and nothing
    # else: both addresses and the OS/kernel string are still there.
    narrow = tui._build_fitted_frame(w["system"] + gap + w["ip"] + gap + w["uptime"] - 1)
    assert [b.name for b in narrow.header] == ["system", "ip", "uptime"]
    ip_text = _flat(narrow, "ip")
    assert "Wonderland" not in ip_text
    assert "192.168.1.100/24" in ip_text
    assert "1.2.3.4" in ip_text
    assert "Ubuntu" in _flat(narrow, "system")

    # Narrow enough that dropping the geolocation is not sufficient → the
    # OS/kernel string goes next, the ip block still intact.
    located_view = {**tui._build_view(1000), "hide_ip_location": True}
    w_ip_short = next(b.width for b in tui._frame_for_view(located_view).header if b.name == "ip")
    narrower = tui._build_fitted_frame(w["system"] + gap + w_ip_short + gap + w["uptime"] - 1)
    assert [b.name for b in narrower.header] == ["system", "ip", "uptime"]
    assert "Ubuntu" not in _flat(narrower, "system")
    assert "1.2.3.4" in _flat(narrower, "ip")


def test_cloud_is_dropped_before_now_ip_and_uptime(fake_store, fake_alerts, fake_config):
    """`cloud` is opt-in: it must be the first block sacrificed under width
    pressure, so enabling it never costs the user information (ip, uptime,
    now) that was already on screen before cloud was turned on."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.as_dict.return_value = {
        "system": {"hostname": "host", "hr_name": "Ubuntu 24.04 64bit / Linux 6.17", "_levels": {}},
        "ip": {"address": "192.168.1.100", "mask_cidr": 24, "_levels": {}},
        "uptime": {"seconds": 3600, "_levels": {}},
        "cloud": {"platform": "OpenStack", "type": "gold", "name": "my-vm", "region": "eu-west-1a", "_levels": {}},
        "now": {"custom": "2026-07-25 11:30:00 CEST", "iso": "2026-07-25T11:30:00+02:00", "_levels": {}},
    }
    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[
            ("system", False),
            ("ip", False),
            ("uptime", False),
            ("cloud", False),
            ("now", False),
        ],
        fields_by_plugin={
            "system": {"hostname": {"unit": "string"}, "hr_name": {"unit": "string"}},
            "ip": {"address": {"unit": "string"}, "mask_cidr": {"unit": "number"}},
            "uptime": {"seconds": {"unit": "seconds"}},
            "cloud": {"platform": {"unit": "string"}},
            "now": {"custom": {"unit": "string"}, "iso": {"unit": "string"}},
        },
        refresh_interval=0.01,
    )
    gap = tui_mod.Tui._HEADER_GAP

    # Wide terminal: all five blocks, cloud between uptime and now.
    wide = tui._build_fitted_frame(1000)
    assert [b.name for b in wide.header] == ["system", "ip", "uptime", "cloud", "now"]
    w = {b.name: b.width for b in wide.header}

    # One char short of the full banner → cloud is dropped first, `now`
    # (and everything before it) survives untouched.
    narrow = tui._build_fitted_frame(
        w["system"] + gap + w["ip"] + gap + w["uptime"] + gap + w["cloud"] + gap + w["now"] - 1
    )
    assert [b.name for b in narrow.header] == ["system", "ip", "uptime", "now"]


def test_hide_cloud_is_the_first_header_cascade_step():
    """`cloud` is opt-in: turning it on must never degrade information that
    was already on screen, so it is sacrificed before everything else. Then
    come the two content shrinks — the ip geolocation string, then the system
    OS/kernel string — because dropping static, non-essential text costs less
    than hiding a whole live block (`now`, `ip`, `uptime`)."""
    from glances.outputs.glances_curses import _HEADER_DEGRADE_STEPS

    keys = [k for k, _ in _HEADER_DEGRADE_STEPS]
    assert keys[:4] == ["hide_cloud", "hide_ip_location", "hide_os_info", "hide_now"]
    # Ordering contract: uptime stays the last resort.
    assert keys[-1] == "hide_uptime"
    # Content shrinks come before every whole-block hide.
    assert keys.index("hide_ip_location") < keys.index("hide_ip")


def test_attr_for_prominent_badge_is_bold():
    """The prominent badge is always bold — on an 8-colour terminal that is
    what promotes the light-gray foreground (colour 7) to true white."""
    import curses

    from glances.outputs.curses_renderer import Cell, ColorRole
    from glances.outputs.glances_curses import _attr_for

    cell = Cell(text="92.0", color=ColorRole.CRITICAL, prominent=True)
    assert _attr_for(cell) & curses.A_BOLD


def _badge_pairs(monkeypatch, colors: int) -> dict:
    """Run `_init_colors` against a fake curses and return {role: (fg, bg)}."""
    import curses

    calls: dict[int, tuple[int, int]] = {}
    monkeypatch.setattr(curses, "has_colors", lambda: True)
    monkeypatch.setattr(curses, "start_color", lambda: None)
    monkeypatch.setattr(curses, "use_default_colors", lambda: None)
    monkeypatch.setattr(curses, "COLORS", colors, raising=False)
    monkeypatch.setattr(curses, "init_pair", lambda n, fg, bg: calls.__setitem__(n, (fg, bg)))
    monkeypatch.setattr(curses, "color_pair", lambda n: n)
    monkeypatch.setattr("glances.outputs.glances_curses._COLOR_PAIRS", {})
    monkeypatch.setattr("glances.outputs.glances_curses._COLOR_PAIRS_REVERSE", {})

    from glances.outputs.glances_curses import _init_colors

    _init_colors()

    from glances.outputs.glances_curses import _COLOR_PAIRS_REVERSE as reverse

    return {role: calls[pair] for role, pair in reverse.items()}


def test_init_colors_badge_uses_theme_proof_cube_colours(monkeypatch):
    """The badge must paint itself in ABSOLUTE cube colours (>= 16).

    Themes redefine ANSI 0-15, so a badge built on them has unknowable
    contrast: under Catppuccin Mocha, ANSI red is the light pink #f38ba8 and
    white-on-red collapses to ~2:1. Indices 16-255 are spec-fixed, keeping the
    badge >= 11:1 whatever the theme. Foreground 16 rather than 0 because
    A_BOLD brightens 0-7 into mid-gray on many terminals.
    """
    from glances.outputs.curses_renderer import ColorRole

    fg_bg = _badge_pairs(monkeypatch, 256)

    assert fg_bg == {
        ColorRole.OK: (16, 120),
        ColorRole.CAREFUL: (16, 117),
        ColorRole.WARNING: (16, 183),
        ColorRole.CRITICAL: (16, 210),
    }
    assert all(bg >= 16 for _, bg in fg_bg.values())  # never a themed ANSI slot


def test_init_colors_badge_falls_back_on_16_colour_terminals(monkeypatch):
    """Below 256 colours there is no absolute palette — fall back to ANSI
    without crashing, picking the foreground by DEFAULT xterm luminance."""
    import curses

    from glances.outputs.curses_renderer import ColorRole

    fg_bg = _badge_pairs(monkeypatch, 16)

    # Green is the only light background in the default palette.
    assert fg_bg[ColorRole.OK] == (curses.COLOR_BLACK, curses.COLOR_GREEN)
    # The dark ones get true white (15), not the light-gray colour 7.
    assert fg_bg[ColorRole.CRITICAL] == (15, curses.COLOR_RED)


def _header_color(monkeypatch, colors: int, theme: str = "dark") -> int:
    """Run `_init_colors` against a fake curses and return the HEADER fg."""
    import curses

    from glances.outputs.curses_renderer import ColorRole

    calls: dict[int, tuple[int, int]] = {}
    monkeypatch.setattr(curses, "has_colors", lambda: True)
    monkeypatch.setattr(curses, "start_color", lambda: None)
    monkeypatch.setattr(curses, "use_default_colors", lambda: None)
    monkeypatch.setattr(curses, "COLORS", colors, raising=False)
    monkeypatch.setattr(curses, "init_pair", lambda n, fg, bg: calls.__setitem__(n, (fg, bg)))
    monkeypatch.setattr(curses, "color_pair", lambda n: n)
    monkeypatch.setattr("glances.outputs.glances_curses._COLOR_PAIRS", {})
    monkeypatch.setattr("glances.outputs.glances_curses._COLOR_PAIRS_REVERSE", {})

    from glances.outputs.glances_curses import _init_colors

    _init_colors(theme)

    from glances.outputs.glances_curses import _COLOR_PAIRS as fg_pairs

    return calls[fg_pairs[ColorRole.HEADER]][0]


def test_init_colors_header_default_theme_is_unchanged(monkeypatch):
    """The default MUST stay v4's bold white — every existing deployment
    renders it, and `theme` exists to add an option, not to move the default."""
    import curses

    assert _header_color(monkeypatch, 256) == curses.COLOR_WHITE
    assert _header_color(monkeypatch, 16) == curses.COLOR_WHITE


def test_init_colors_header_light_theme_is_dark_grey(monkeypatch):
    """`theme=light` mirrors the default for a white background: ~13:1 instead
    of the ~1.2:1 bold white lands at. Cube index, so no theme redefines it."""
    import curses

    assert _header_color(monkeypatch, 256, "light") == 236  # #303030
    assert _header_color(monkeypatch, 256, "light") >= 16  # never a themable ANSI slot
    assert _header_color(monkeypatch, 16, "light") == curses.COLOR_BLACK  # fallback


def test_init_colors_header_unknown_theme_falls_back_to_dark(monkeypatch):
    """An unrecognised `theme=` value must not break the TUI — treat it as dark."""
    import curses

    assert _header_color(monkeypatch, 256, "solarized-mocha") == curses.COLOR_WHITE


def test_tui_reads_theme_from_config(fake_store, fake_alerts):
    """`[outputs] theme` reaches `_init_colors`, normalised (case/whitespace)."""
    from unittest.mock import MagicMock

    from glances.outputs import glances_curses as tui_mod

    cfg = MagicMock()
    cfg.get.side_effect = lambda section, key, default=None: "  LIGHT  " if key == "theme" else default
    tui = _make_tui(tui_mod, fake_store, fake_alerts, cfg)
    assert tui._theme == "light"


def test_tui_treats_white_as_light_and_a_user_theme_as_dark(fake_store, fake_alerts):
    """`theme=white` is `light`; a user theme (a .css path) is WebUI-only, so the TUI stays dark."""
    from unittest.mock import MagicMock

    from glances.outputs import glances_curses as tui_mod

    for value, expected in (("white", "light"), ("./conf/sample_theme.css", "dark")):
        cfg = MagicMock()
        cfg.get.side_effect = lambda section, key, default=None, value=value: value if key == "theme" else default
        tui = _make_tui(tui_mod, fake_store, fake_alerts, cfg)
        assert tui._theme == expected


def test_tui_theme_defaults_to_dark(fake_store, fake_alerts, fake_config):
    """No config key → dark, so an unconfigured user keeps the majority case."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._theme == "dark"


# ------------------------------------------- RIGHT column vertical fit (body geometry)


def _tui_with(store, alerts, config, registry, fields):
    from glances.outputs import glances_curses as tui_mod

    return tui_mod.Tui(
        store=store,
        alerts=alerts,
        config=config,
        registry=registry,
        fields_by_plugin=fields,
        refresh_interval=0.01,
    )


def test_body_geometry_matches_what_paint_computes(fake_store, fake_alerts, fake_config):
    """The fitter and the painter must share EXACTLY the same geometry."""
    from glances.outputs.curses_renderer import Cell, Frame, PluginBlock, Row

    tui = _tui_with(fake_store, fake_alerts, fake_config, [], {})
    frame = Frame()
    frame.header.append(PluginBlock(name="system", rows=[Row(cells=[Cell(text="host")])]))
    frame.top.append(PluginBlock(name="cpu", rows=[Row(cells=[Cell(text="CPU")]) for _ in range(4)]))

    body_y0, body_height = tui._body_geometry(frame, 40)
    # header(1) + sep(1) + top(4) + sep(1)
    assert body_y0 == 7
    assert body_height == 33


def test_body_geometry_without_header_or_top(fake_store, fake_alerts, fake_config):
    from glances.outputs.curses_renderer import Frame

    tui = _tui_with(fake_store, fake_alerts, fake_config, [], {})
    assert tui._body_geometry(Frame(), 24) == (0, 24)


def test_tall_terminal_shows_more_than_twenty_processes(fake_alerts, fake_config):
    """Main rule: the processlist fills the terminal vertically."""
    from unittest.mock import MagicMock

    procs = [
        {
            "pid": 100 + i,
            "name": f"p{i}",
            "cmdline": [f"p{i}"],
            "cpu_percent": 1.0,
            "memory_percent": 1.0,
            "username": "root",
            "num_threads": 1,
            "nice": 0,
            "status": "S",
            "memory_info": {"vms": 1024, "rss": 512},
        }
        for i in range(300)
    ]
    store = MagicMock()
    store.as_dict.return_value = {"processlist": {"data": procs, "_levels": {}}}

    tui = _tui_with(store, fake_alerts, fake_config, [("processlist", True)], {"processlist": {}})
    frame = tui._build_fitted_frame(200, 80)
    block = [b for b in frame.right if b.name == "processlist"][0]
    assert block.height > 21


def test_short_terminal_keeps_the_alert_block_visible(fake_alerts, fake_config):
    """Fixed regression: the alert block must no longer be squeezed out."""
    from unittest.mock import MagicMock

    procs = [
        {
            "pid": 100 + i,
            "name": f"p{i}",
            "cmdline": [f"p{i}"],
            "cpu_percent": 1.0,
            "memory_percent": 1.0,
            "username": "root",
            "num_threads": 1,
            "nice": 0,
            "status": "S",
            "memory_info": {"vms": 1024, "rss": 512},
        }
        for i in range(300)
    ]
    store = MagicMock()
    store.as_dict.return_value = {"processlist": {"data": procs, "_levels": {}}}
    fake_alerts.get_history.return_value = [
        {
            "ts": f"2026-08-05T10:{i:02d}:00+00:00",
            "plugin": "cpu",
            "key": None,
            "field": "total",
            "level": "warning",
            "previous_level": "ok",
        }
        for i in range(20)
    ]

    tui = _tui_with(store, fake_alerts, fake_config, [("processlist", True)], {"processlist": {}})
    frame = tui._build_fitted_frame(200, 24)
    _, body_height = tui._body_geometry(frame, 24)

    total = sum(b.height for b in frame.right if b.rows)
    total += max(0, len([b for b in frame.right if b.rows]) - 1)
    assert total <= body_height, "the right column overflows the body"
    assert any(b.name == "alert" and b.rows for b in frame.right)


@pytest.mark.parametrize(
    ("max_x", "expect_degradation"),
    [(200, False), (120, True)],
    ids=["wide-early-return", "narrow-after-degradation"],
)
def test_right_column_never_overflows_across_heights(fake_alerts, fake_config, max_x, expect_degradation):
    """Invariant: whatever the height, the plan fits inside the body.

    Parametrised over the TWO return paths of ``_build_fitted_frame``: the wide
    terminal takes the early return (the TOP row already fits), the narrow one
    only returns after the horizontal degradation cascade has run. The vertical
    fit must hold on both, since the body height it budgets against depends on
    the TOP-row height the cascade is free to change.
    """
    from unittest.mock import MagicMock

    procs = [
        {
            "pid": 100 + i,
            "name": f"p{i}",
            "cmdline": [f"p{i}"],
            "cpu_percent": 1.0,
            "memory_percent": 1.0,
            "username": "root",
            "num_threads": 1,
            "nice": 0,
            "status": "S",
            "memory_info": {"vms": 1024, "rss": 512},
        }
        for i in range(300)
    ]
    containers = [
        {
            "name": f"ctr{i}",
            "status": "running",
            "cpu_percent": 1.0,
            "memory_usage_no_cache": 1024,
            "memory_limit": 4096,
        }
        for i in range(25)
    ]
    store = MagicMock()
    store.as_dict.return_value = {
        "processlist": {"data": procs, "_levels": {}},
        "containers": {"data": containers, "_levels": {}, "disable_stats": []},
        **{name: dict(p) for name, p in _TOP_PAYLOADS.items()},
    }
    # A populated, still-ongoing alert history — not `[]` — so the grid
    # actually renders (title + column-header + incident rows) at every
    # swept height, instead of collapsing to the single-row "no alert"
    # line. Distinct `field`s so each event opens its own incident
    # (`_derive_incidents` groups by `(plugin, key, field)`).
    alert_history = [
        {
            "ts": f"2026-08-05T10:{i:02d}:00+00:00",
            "plugin": "cpu",
            "key": None,
            "field": f"metric{i}",
            "level": "warning",
            "previous_level": "ok",
        }
        for i in range(30)
    ]
    fake_alerts.get_history.return_value = alert_history
    fake_alerts.get_ongoing.return_value = {("cpu", None, f"metric{i}"): "warning" for i in range(30)}
    fake_alerts.get_ongoing_since.return_value = {}

    tui = _tui_with(
        store,
        fake_alerts,
        fake_config,
        [
            ("quicklook", False),
            ("cpu", False),
            ("mem", False),
            ("memswap", False),
            ("load", False),
            ("processlist", True),
            ("containers", True),
        ],
        {"processlist": {}, "containers": {}, **{name: dict(f) for name, f in _TOP_FIELDS.items()}},
    )

    # Which return path does ``_build_fitted_frame`` take at this width? The
    # early one iff the natural TOP row already fits (mirrors ``_top_fits``).
    natural = tui._build_frame(max_x=max_x)
    nat_w = [b.width for b in natural.top]
    assert nat_w, "the registry must produce a real TOP row"
    overflows = sum(nat_w) + max(0, len(nat_w) - 1) * tui._TOP_GAP_MIN > max_x
    assert overflows is expect_degradation, f"max_x={max_x} does not exercise the intended return path"

    # The TOP row eats rows off the top, so sweep ``max_y`` relative to it and
    # cover the very same body heights (12→80) on both paths.
    offset, _ = tui._body_geometry(tui._build_fitted_frame(max_x, 200), 200)
    for body in range(12, 81):
        max_y = body + offset
        frame = tui._build_fitted_frame(max_x, max_y)
        _, body_height = tui._body_geometry(frame, max_y)
        assert body_height == body, f"unexpected body height at max_y={max_y}"
        visible = [b for b in frame.right if b.rows]
        total = sum(b.height for b in visible) + max(0, len(visible) - 1)
        assert total <= body_height, f"overflow at max_y={max_y}: {total} > {body_height}"


# ------------------------------------------- plancher « alertes actives »


def _with_ongoing(tui, n):
    """Donne à la TUI `n` alertes ACTIVES entièrement évincées de
    l'historique — l'`ongoing` du moteur fait autorité (`_derive_incidents`)."""
    tui.alerts.get_history.return_value = []
    tui.alerts.get_ongoing.return_value = {("cpu", f"core{i}", "total"): "warning" for i in range(n)}
    tui.alerts.get_ongoing_since.return_value = {}
    return tui


def test_active_alerts_all_stay_visible_on_a_short_terminal(make_tui_with_body):
    """Le bout-en-bout de la demande : 6 alertes actives, du terminal
    confortable au terminal très court — les 6 restent affichées.

    Balayer les hauteurs plutôt qu'en figer une : à 20 lignes la cascade
    d'origine laissait déjà passer 6 alertes, le test aurait été vacant.
    """
    tui = _with_ongoing(make_tui_with_body(), 6)
    for max_y in range(24, 9, -1):
        frame = tui._build_fitted_frame(max_x=200, max_y=max_y)
        alert = next(b for b in frame.right if b.name == "alert")
        # 2 lignes d'en-tête (titre + en-têtes de colonnes) + 1 par alerte.
        assert len(alert.rows) == 2 + 6, f"une alerte active a été coupée à max_y={max_y}"


def test_process_block_vanishes_before_an_active_alert(make_tui_with_body):
    """Palier l de bout en bout : à 10 lignes, la processlist disparaît
    entièrement plutôt que de rogner une des 6 alertes actives.

    Un renderer qui ne produit aucune ligne voit son bloc écarté par
    `build_frame` (« skip empty blocks »), donc le bloc quitte carrément la
    frame — il ne reste pas sous la forme d'un bloc vide.
    """
    tui = _with_ongoing(make_tui_with_body(), 6)
    frame = tui._build_fitted_frame(max_x=200, max_y=10)
    alert = next(b for b in frame.right if b.name == "alert")
    assert len(alert.rows) == 2 + 6
    assert [b.name for b in frame.right] == ["alert"]


def test_quiet_alert_block_leaves_the_process_list_alone(make_tui_with_body):
    """Non-régression : sans alerte active, le même terminal court garde la
    cascade historique et la processlist ne disparaît jamais."""
    tui = make_tui_with_body()
    frame = tui._build_fitted_frame(max_x=200, max_y=10)
    proc = next(b for b in frame.right if b.name == "processlist")
    assert len(proc.rows) >= 2, "la processlist a été masquée sans alerte active"


# ------------------------------------------- truncation counter (N/M)


def _sensors_block(n_items: int):
    """A SENSORS-shaped block: one header row + `n_items` marked item rows."""
    from glances.outputs.curses_renderer import Cell, ColorRole, PluginBlock, Row

    rows = [Row(cells=[Cell(text="SENSORS".ljust(19), color=ColorRole.HEADER, bold=True)])]
    rows += [Row(cells=[Cell(text=f"temp{i}".ljust(19)), Cell(text="42C")], item_start=True) for i in range(n_items)]
    return PluginBlock(name="sensors", rows=rows)


def _tui(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    return tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[],
        fields_by_plugin={},
        refresh_interval=0.01,
    )


def test_paint_sidebar_adds_a_counter_when_a_list_block_is_cut(fake_store, fake_alerts, fake_config):
    tui = _tui(fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    # 7 sensors + header = 8 rows, but only 6 lines of room → 5 items shown.
    tui._paint_sidebar(fake_stdscr, [_sensors_block(7)], y0=0, x0=0, width=34, height=6)

    painted = [call.args[2] for call in fake_stdscr.addstr.call_args_list]
    assert painted[0] == "SENSORS 5/7".ljust(19)


def test_paint_sidebar_leaves_the_header_alone_when_everything_fits(fake_store, fake_alerts, fake_config):
    tui = _tui(fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    tui._paint_sidebar(fake_stdscr, [_sensors_block(7)], y0=0, x0=0, width=34, height=20)

    painted = [call.args[2] for call in fake_stdscr.addstr.call_args_list]
    assert painted[0] == "SENSORS".ljust(19)


def test_paint_sidebar_drops_a_list_block_that_cannot_show_one_item(fake_store, fake_alerts, fake_config):
    """A lonely "SENSORS 0/7" header carries no information — drop the block."""
    tui = _tui(fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    tui._paint_sidebar(fake_stdscr, [_sensors_block(7)], y0=0, x0=0, width=34, height=1)

    assert fake_stdscr.addstr.call_args_list == []


def test_paint_sidebar_keeps_a_list_block_showing_a_single_item(fake_store, fake_alerts, fake_config):
    """One item is worth showing; the drop must not eat the 1/7 case."""
    tui = _tui(fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    tui._paint_sidebar(fake_stdscr, [_sensors_block(7)], y0=0, x0=0, width=34, height=2)

    painted = [call.args[2] for call in fake_stdscr.addstr.call_args_list]
    assert painted[0] == "SENSORS 1/7".ljust(19)


def test_paint_sidebar_offers_the_freed_line_to_the_next_block(fake_store, fake_alerts, fake_config):
    """Dropping a block must not burn its line: `y` does not advance."""
    from glances.outputs.curses_renderer import Cell, PluginBlock, Row

    scalar = PluginBlock(name="connections", rows=[Row(cells=[Cell(text="TCP CONNECTIONS")])])

    tui = _tui(fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    tui._paint_sidebar(fake_stdscr, [_sensors_block(7), scalar], y0=0, x0=0, width=34, height=1)

    painted = [(call.args[0], call.args[2]) for call in fake_stdscr.addstr.call_args_list]
    assert painted == [(0, "TCP CONNECTIONS")]


def test_paint_sidebar_never_drops_a_block_without_marked_items(fake_store, fake_alerts, fake_config):
    """The drop is opt-in like the counter: an unmarked block keeps its
    historical output, header-only cut included."""
    from glances.outputs.curses_renderer import Cell, PluginBlock, Row

    rows = [Row(cells=[Cell(text="TCP CONNECTIONS")])] + [Row(cells=[Cell(text=f"line{i}")]) for i in range(5)]

    tui = _tui(fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    tui._paint_sidebar(fake_stdscr, [PluginBlock(name="connections", rows=rows)], y0=0, x0=0, width=34, height=1)

    painted = [call.args[2] for call in fake_stdscr.addstr.call_args_list]
    assert painted == ["TCP CONNECTIONS"]


def test_paint_sidebar_counts_items_not_lines_for_multi_row_items(fake_store, fake_alerts, fake_config):
    """raid/smart emit several lines per item; only the head row is marked."""
    from glances.outputs.curses_renderer import Cell, ColorRole, PluginBlock, Row

    rows = [Row(cells=[Cell(text="RAID disks".ljust(18), color=ColorRole.HEADER, bold=True)])]
    for i in range(3):
        rows.append(Row(cells=[Cell(text=f"md{i}".ljust(18))], item_start=True))
        rows.append(Row(cells=[Cell(text="└─ Degraded mode")]))
    block = PluginBlock(name="raid", rows=rows)

    tui = _tui(fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    # 4 lines: header + md0 + its sub-line + md1 → 2 of the 3 arrays shown.
    tui._paint_sidebar(fake_stdscr, [block], y0=0, x0=0, width=34, height=4)

    painted = [call.args[2] for call in fake_stdscr.addstr.call_args_list]
    assert painted[0] == "RAID disks 2/3".ljust(18)


def test_paint_sidebar_does_not_touch_blocks_without_marked_items(fake_store, fake_alerts, fake_config):
    """A block that never marks an item row (connections, scalar plugins)
    keeps its historical output even when cut."""
    from glances.outputs.curses_renderer import Cell, ColorRole, PluginBlock, Row

    rows = [Row(cells=[Cell(text="TCP CONNECTIONS", color=ColorRole.HEADER, bold=True)])]
    rows += [Row(cells=[Cell(text=f"line{i}")]) for i in range(5)]
    block = PluginBlock(name="connections", rows=rows)

    tui = _tui(fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    tui._paint_sidebar(fake_stdscr, [block], y0=0, x0=0, width=34, height=3)

    painted = [call.args[2] for call in fake_stdscr.addstr.call_args_list]
    assert painted[0] == "TCP CONNECTIONS"


def test_paint_sidebar_does_not_mutate_the_block(fake_store, fake_alerts, fake_config):
    block = _sensors_block(7)
    tui = _tui(fake_store, fake_alerts, fake_config)
    tui._paint_sidebar(MagicMock(), [block], y0=0, x0=0, width=34, height=6)

    assert block.rows[0].cells[0].text == "SENSORS".ljust(19)


def test_paint_sidebar_skips_the_counter_on_a_block_with_no_header_row(fake_store, fake_alerts, fake_config):
    """`ports` is deliberately title-less (it reads as a continuation of
    `network`). Marking its items must never turn its first DATA row into a
    counter — with no header there is nowhere to put one."""
    from glances.outputs.curses_renderer import Cell, PluginBlock, Row

    rows = [Row(cells=[Cell(text=f"host{i}".ljust(18)), Cell(text="12ms")], item_start=True) for i in range(5)]
    block = PluginBlock(name="ports", rows=rows)

    tui = _tui(fake_store, fake_alerts, fake_config)
    fake_stdscr = MagicMock()
    tui._paint_sidebar(fake_stdscr, [block], y0=0, x0=0, width=34, height=2)

    painted = [call.args[2] for call in fake_stdscr.addstr.call_args_list]
    assert painted[0] == "host0".ljust(18)


@pytest.mark.parametrize("max_x", [100, 160, 240])
def test_full_quicklook_fills_the_row_exactly(make_tui_with_top, max_x):
    """Full-quicklook owns the whole row and must end exactly at the right
    edge — never past it.

    This guard predates the 2026-09-22 decision to hide every sibling: back
    then the bars were sized at a flat `max_x - 8`, which overflowed and
    pushed LOAD off screen. The sibling it protected is gone, the overflow it
    protects against is not, so the assertion moves from "LOAD still fits"
    to "quicklook is exactly the row".
    """
    tui = make_tui_with_top()
    tui._full_quicklook = True
    frame = tui._build_fitted_frame(max_x=max_x)
    assert [b.name for b in frame.top] == ["quicklook"]
    assert tui._top_fits(frame, max_x) is True
    assert frame.top[0].width == max_x


def test_paint_row_neutralises_control_characters(fake_store, fake_alerts, fake_config):
    """A process started as `python3 -c $'import time\\ntime.sleep(999)'` put a
    raw newline in its Command cell: curses moved to the next line and
    overwrote the left sidebar (v4 strips it, #1692). Every C0 control
    character and DEL is painted as one space, so widths stay exact."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, Row

    tui = tui_mod.Tui(
        store=fake_store,
        alerts=fake_alerts,
        config=fake_config,
        registry=[("mem", False)],
        fields_by_plugin={"mem": {}},
        refresh_interval=0.01,
    )
    stdscr = MagicMock()
    row = Row(cells=[Cell(text="python3"), Cell(text="-c import time\ntime.sleep(999)\t\x1b[2J\x7f")])

    consumed = tui._paint_row(stdscr, row, 0, 0, 200)

    painted = [call.args[2] for call in stdscr.addstr.call_args_list]
    assert painted == ["python3", "-c import time time.sleep(999)  [2J "]
    assert consumed == len("python3") + 1 + len(painted[1])


# --------------------------------------------------- SHOW/HIDE hotkeys (2.X-a)
#
# v4 parity for the SHOW/HIDE key family. Design:
# `docs/superpowers/specs/2026-09-21-glances-v5-tui-show-hide-toggles-design.md`.


def _hide_keys(tui_mod) -> dict[str, tuple[str, ...]]:
    """Every SHOW/HIDE key mapped to the plugin names it reaches."""
    return {k: spec["hide"] for k, spec in tui_mod.Tui._HOTKEYS.items() if "hide" in spec}


def test_show_hide_family_covers_the_v4_keys(fake_store, fake_alerts, fake_config):
    """The 24 keys of the v4 SHOW/HIDE family, minus `4` (already ported as
    full-quicklook) and `e` (extended stats — needs the process cursor, so it
    belongs to 2.X-b), plus `C` (missing from Part 3 of the parity inventory)
    and `r` (filed there under MISCELLANEOUS, but a visibility toggle)."""
    from glances.outputs import glances_curses as tui_mod

    expected = set("ACdDfGIKlnNPQrRsVWz7823 5".replace(" ", ""))
    assert set(_hide_keys(tui_mod)) == expected
    assert len(expected) == 24


@pytest.mark.parametrize("key", sorted("ACdDfGIKlnNPQrRsVWz78235"))
def test_hide_key_toggles_its_plugins_on_and_off(key, fake_store, fake_alerts, fake_config):
    """Each key adds exactly its own names, then removes exactly those, and
    reports `"changed"` so the caller repaints."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    names = set(_hide_keys(tui_mod)[key])

    assert tui._view.hidden_plugins == set()
    assert tui._handle_key(ord(key)) == "changed"
    assert tui._view.hidden_plugins == names
    assert tui._handle_key(ord(key)) == "changed"
    assert tui._view.hidden_plugins == set()


def test_compound_key_never_lands_half_hidden(fake_store, fake_alerts, fake_config):
    """`f` reaches fs AND folders (v4 `_handle_fs_stats`). Whatever the prior
    state of its members, one press leaves them all the same way — the tuple
    flips as a unit, keyed on its first member."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert set(_hide_keys(tui_mod)["f"]) == {"fs", "folders"}

    # Start from a half state: folders hidden on its own, fs visible.
    tui._view.hidden_plugins = {"folders"}
    tui._handle_key(ord("f"))
    assert tui._view.hidden_plugins == {"fs", "folders"}
    tui._handle_key(ord("f"))
    assert tui._view.hidden_plugins == set()


def test_slot_keys_cover_their_whole_slot(fake_store, fake_alerts, fake_config):
    """`2` and `5` are expanded to their slot members at press time, so a later
    single-plugin key acts on that one plugin (design §5.4)."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import LEFT_SLOT, TOP_SLOT

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)

    tui._handle_key(ord("2"))
    assert tui._view.hidden_plugins == set(LEFT_SLOT)
    # `n` now un-hides network alone, leaving the rest of the sidebar hidden.
    tui._handle_key(ord("n"))
    assert tui._view.hidden_plugins == set(LEFT_SLOT) - {"network"}

    tui._view.hidden_plugins = set()
    tui._handle_key(ord("5"))
    assert tui._view.hidden_plugins == set(TOP_SLOT)


def test_every_hide_key_names_a_real_plugin(fake_store, fake_alerts, fake_config):
    """Drift guard. A typo'd or renamed plugin name would make a key silently
    do nothing — invisible, because a key for a config-disabled plugin is a
    legitimate no-op (design §6.1)."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import HEADER_SLOT, LEFT_SLOT, RIGHT_SLOT, TOP_SLOT

    known = set(HEADER_SLOT) | set(TOP_SLOT) | set(LEFT_SLOT) | set(RIGHT_SLOT)
    for key, names in _hide_keys(tui_mod).items():
        assert isinstance(names, tuple), f"{key}: `hide` must always be a tuple"
        assert names, f"{key}: empty `hide` tuple"
        unknown = set(names) - known
        assert not unknown, f"{key} names unknown plugin(s): {sorted(unknown)}"


def test_hide_keys_do_not_collide_with_the_rest_of_the_table(fake_store, fake_alerts, fake_config):
    """Every hotkey is one action kind only — a key carrying both `hide` and
    `switch`/`sort`/`action` would dispatch by dict order."""
    from glances.outputs import glances_curses as tui_mod

    for key, spec in tui_mod.Tui._HOTKEYS.items():
        kinds = {k for k in ("hide", "switch", "sort", "action") if k in spec}
        assert len(kinds) == 1, f"{key}: {sorted(kinds)}"


def test_hide_keys_are_documented_in_the_help_overlay(fake_store, fake_alerts, fake_config):
    """The overlay is generated from `_HOTKEYS`, so every key documents itself
    — but only if its group is listed in `_HELP_GROUPS`."""
    from glances.outputs import glances_curses as tui_mod

    assert "SHOW/HIDE" in tui_mod.Tui._HELP_GROUPS
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    text = " ".join(c.text for row in tui._help_lines() for c in row.cells)
    for key in _hide_keys(tui_mod):
        assert f" {key}  " in text, f"{key} is missing from the help overlay"


def test_build_view_publishes_the_user_hide_set(fake_store, fake_alerts, fake_config):
    """`_build_view` hands `build_frame` a frozenset copy: the per-cycle view
    must not be a back door onto the live ViewState, which the fit loops mutate."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._handle_key(ord("n"))
    view = tui._build_view(120)

    assert view["user_hidden"] == frozenset({"network"})
    assert isinstance(view["user_hidden"], frozenset)


def test_hidden_right_column_plugin_frees_its_row_budget(make_tui_with_body):
    """A hidden block is filtered before the vertical budget is planned, so
    `plan_right_column` sees `n_processes == 0` and redistributes its rows —
    exactly as if the plugin were not registered at all (design §6.2)."""
    tui = make_tui_with_body()
    tui._view.hidden_plugins = {"processlist"}
    frame = tui._build_fitted_frame(max_x=120, max_y=20)
    assert "processlist" not in [b.name for b in frame.right]
    hidden_plan = tui._build_view(120)["row_budget"]

    # Same TUI, but processlist never registered: the plan must match.
    from glances.outputs import glances_curses as tui_mod

    bare = tui_mod.Tui(
        store=tui.store,
        alerts=tui.alerts,
        config=tui.config,
        registry=[("network", False)],
        fields_by_plugin={"network": dict(_BODY_FIELDS["network"])},
        refresh_interval=0.01,
    )
    bare._build_fitted_frame(max_x=120, max_y=20)
    assert hidden_plan == bare._build_view(120)["row_budget"]


def test_empty_left_sidebar_gives_its_width_to_the_right_column(make_tui_with_body):
    """Hiding the left sidebar (`2`, or its plugins one by one) must hand the
    freed width to the right column, not leave a blank band.

    v4's `_left_sidebar_min_width = 23` is a floor for a column that HAS
    content. It used to apply to an absent one too, so the right column still
    started at column 25 over 23 blank columns — reported from a TUI smoke
    test."""
    tui = make_tui_with_body()
    max_x = 160

    frame = tui._build_fitted_frame(max_x=max_x, max_y=40)
    assert [b.name for b in frame.left] == ["network"], "fixture must have a left column"
    left_width, right_x, right_width = tui._body_columns(frame, max_x)
    assert left_width >= 23 and right_x == left_width + tui._SIDEBAR_SEPARATOR_GAP

    tui._handle_key(ord("2"))  # hide the whole LEFT slot
    frame = tui._build_fitted_frame(max_x=max_x, max_y=40)
    assert frame.left == []
    left_width, right_x, right_width = tui._body_columns(frame, max_x)
    assert (left_width, right_x, right_width) == (0, 0, max_x)


def test_right_column_renderers_are_told_the_widened_width(make_tui_with_body):
    """The width the right column is PAINTED at and the width its renderers are
    TOLD must agree — both now come from `_body_columns`."""
    tui = make_tui_with_body()
    max_x = 160

    tui._handle_key(ord("2"))
    view = tui._build_view(max_x)
    frame = tui._frame_for_view(view)
    tui._fit_right_width(view, frame, max_x)

    assert view["right_width"] == max_x


def test_hiding_left_plugins_one_by_one_also_frees_the_width(make_tui_with_body):
    """Same outcome by a different route: `2` is only a bulk form of `n`."""
    tui = make_tui_with_body()
    max_x = 160

    tui._handle_key(ord("n"))  # network is the fixture's only left plugin
    frame = tui._build_fitted_frame(max_x=max_x, max_y=40)
    assert frame.left == []
    assert tui._body_columns(frame, max_x) == (0, 0, max_x)


# ------------------------------------------------ data-type toggles (2.X-c)


@pytest.mark.parametrize(("key", "attr"), [("b", "byte"), ("6", "meangpu")])
def test_a_data_type_key_flips_its_view_flag(key, attr, fake_store, fake_alerts, fake_config):
    """`b` and `6` are plain ViewState booleans: the renderers already read
    both modes (`--byte`, `--meangpu`), so the key is the whole feature."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert getattr(tui._view, attr) is False
    assert tui._handle_key(ord(key)) == "changed"
    assert getattr(tui._view, attr) is True
    assert tui._build_view(120)[attr] is True
    tui._handle_key(ord(key))
    assert getattr(tui._view, attr) is False


def test_a_data_type_key_starts_from_the_cli_flag(fake_store, fake_alerts, fake_config):
    """A server started with `--byte` must see `b` turn it OFF, not on."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, byte=True)
    assert tui._view.byte is True
    tui._handle_key(ord("b"))
    assert tui._view.byte is False
    assert tui._build_view(120)["byte"] is False


def test_the_latency_key_starts_from_the_cli_flag(fake_store, fake_alerts, fake_config):
    """`--diskio-latency` seeds the mode; `L` then turns it OFF."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, diskio_latency=True)
    assert tui._build_view(120)["diskio_latency"] is True
    tui._handle_key(ord("L"))
    assert tui._build_view(120)["diskio_latency"] is False


def test_fs_free_space_follows_the_payload_until_the_key_is_pressed(fake_store, fake_alerts, fake_config):
    """`[fs] free_space` is plugin CONFIG: it reaches the renderer as payload
    metadata, and the TUI has no constructor argument to seed from. So the
    ViewState field is tri-state — `None` means "whatever the payload says",
    and `_build_view` publishes nothing at all until `F` is pressed."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.as_dict.return_value = {"fs": {"free_space": False, "data": []}}
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)

    assert tui._view.fs_free_space is None
    assert "fs_free_space" not in tui._build_view(120), "an unpressed key must not override the config"

    assert tui._handle_key(ord("F")) == "changed"
    assert tui._build_view(120)["fs_free_space"] is True


def test_fs_free_space_key_flips_a_config_that_already_says_free(fake_store, fake_alerts, fake_config):
    """The first press resolves the tri-state against the payload, so on a
    server with `[fs] free_space=true` it turns the mode OFF. Starting from a
    hardcoded `False` would make that first press do nothing."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.as_dict.return_value = {"fs": {"free_space": True, "data": []}}
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)

    tui._handle_key(ord("F"))
    assert tui._build_view(120)["fs_free_space"] is False


def test_the_fs_renderer_prefers_the_view_override_over_the_payload():
    from glances.plugins.fs.render_curses import render

    payload = {
        "data": [{"mnt_point": "/", "size": 100_000_000_000, "used": 60_000_000_000, "free": 40_000_000_000}],
        "free_space": False,
        "_levels": {},
    }
    fields = {"used": {"unit": "bytes"}, "free": {"unit": "bytes"}, "size": {"unit": "bytes"}}

    # The header labels come from `fields_desc`; this minimal dict carries no
    # `short_name`, so `field_label` falls back to the field key itself --
    # which is exactly the value under test (`used` vs `free`).
    used_header = " ".join(c.text for c in render(payload, fields)[0].cells)
    free_header = " ".join(c.text for c in render(payload, fields, view={"fs_free_space": True})[0].cells)

    assert "used" in used_header and "free" not in used_header, used_header
    assert "free" in free_header and "used" not in free_header, free_header


@pytest.mark.parametrize(
    ("key", "attr"),
    [("B", "diskio_iops"), ("L", "diskio_latency"), ("0", "load_irix"), ("T", "network_sum"), ("U", "network_cumul")],
)
def test_a_render_mode_key_flips_its_view_flag(key, attr, fake_store, fake_alerts, fake_config):
    """`B`, `0` and `T` do not remove a block either: they change which fields
    a renderer draws. Unlike `b`/`6` the second mode had to be written — v5
    rendered only one of each — but the data was already collected."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._build_view(120)[attr] is False
    assert tui._handle_key(ord(key)) == "changed"
    assert tui._build_view(120)[attr] is True


def test_b_and_l_select_one_disk_io_mode_at_a_time(fake_store, fake_alerts, fake_config):
    """As in v4: `L` pressed in IOPS mode shows the latency, and `B` goes back to IOPS."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    modes = []
    for key in "BLBBLL":
        assert tui._handle_key(ord(key)) == "changed"
        view = tui._build_view(120)
        modes.append((view["diskio_iops"], view["diskio_latency"]))

    iops, latency, rates = (True, False), (False, True), (False, False)
    assert modes == [iops, latency, iops, rates, latency, rates]


# ------------------------------------------- 2.X-b1/b2: cursor and actions


def _procs(n: int) -> list[dict]:
    return [{"pid": 1000 + i, "name": f"proc{i}", "cmdline": [f"/bin/proc{i}"]} for i in range(n)]


def _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config, n=5, **kw):
    """A TUI whose cursor addresses `n` drawn process rows.

    `_cursor_items` and `_cursor_max` are normally filled by `_repaint` from
    the painted frame; setting them directly is what lets these tests exercise
    the dispatch without a terminal.
    """
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, **kw)
    tui._cursor_items = _procs(n)
    tui._cursor_max = n
    return tui


def test_arrow_keys_move_the_cursor_and_stop_at_both_ends(fake_store, fake_alerts, fake_config):
    """`UP`/`DOWN` are keyed by curses KEYCODE, not by character — they have no
    character to be keyed by (design §5.1)."""
    import curses

    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config, n=3)

    assert tui._handle_key(curses.KEY_UP) == "ignored"  # already at the top
    assert tui._view.cursor_position == 0
    assert tui._handle_key(curses.KEY_DOWN) == "changed"
    assert tui._handle_key(curses.KEY_DOWN) == "changed"
    assert tui._view.cursor_position == 2
    # Ceiling: 3 rows drawn -> the last selectable index is 2.
    assert tui._handle_key(curses.KEY_DOWN) == "ignored"
    assert tui._view.cursor_position == 2
    assert tui._handle_key(curses.KEY_UP) == "changed"
    assert tui._view.cursor_position == 1


def test_the_ansi_arrow_codes_are_not_bound_because_they_are_A_and_B(fake_store, fake_alerts, fake_config):
    """v4 also accepts the raw codes 65/66 for KEY_UP/KEY_DOWN — and those are
    `ord("A")` and `ord("B")`, both bound to real hotkeys. v4 runs both of its
    dispatch tables on every key, so pressing `A` there toggles AMPs *and*
    moves the cursor. v5 binds the codes to the letters only."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)

    assert 65 not in tui_mod.Tui._SPECIAL_HOTKEYS
    assert 66 not in tui_mod.Tui._SPECIAL_HOTKEYS
    assert tui._handle_key(65) == "changed"  # `A` -> show/hide AMPs
    assert "amps" in tui._view.hidden_plugins
    assert tui._view.cursor_position == 0  # ... and the cursor did NOT move


def test_the_cursor_is_clamped_to_the_rows_actually_drawn(fake_store, fake_alerts, fake_config):
    """The ceiling is the frame's row count, not the process count: the
    selection has to stay on screen, because `k` names what it is about to
    kill and must never name something invisible (design §5.3)."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config, n=50)
    tui._cursor_max = 4  # a short terminal drew 4 rows out of the 50 processes
    for _ in range(10):
        tui._handle_key(curses.KEY_DOWN)
    assert tui._view.cursor_position == 3


def test_a_shrinking_frame_pulls_the_cursor_back_into_view(fake_store, fake_alerts, fake_config):
    """The terminal can shrink under a cursor that never moved. `_repaint`
    re-clamps from the painted frame, so a stale index cannot survive."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Frame, PluginBlock, Row

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config, n=20)
    tui._view.cursor_position = 15

    # 1 header row + 3 item rows.
    frame = Frame(right=[PluginBlock(name="processlist", rows=[Row() for _ in range(4)])])
    tui._note_cursor_bound(frame)

    assert tui._cursor_max == 3
    assert tui._view.cursor_position == 2


def test_disable_cursor_neutralises_every_key_that_needs_a_target(fake_store, fake_alerts, fake_config):
    """v4 guards each such key with `and not self.args.disable_cursor`
    (`glances_curses.py:279-290`); v5 carries the guard on the table entry."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config, disable_cursor=True)
    # Off 0, so a LEFT that got through would show as a move.
    tui._view.command_offset = 1

    for key in (curses.KEY_UP, curses.KEY_DOWN, ord("k"), ord("+"), ord("-"), curses.KEY_LEFT, curses.KEY_RIGHT):
        assert tui._handle_key(key) == "ignored", key
    assert tui._view.cursor_position == 0
    assert tui._view.command_offset == 1
    assert tui._pending is None
    # ... and the renderer is told nothing, so no row is decorated.
    assert "cursor_position" not in tui._build_view(120)


def test_the_cursor_reaches_the_renderer_through_the_view(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._handle_key(curses.KEY_DOWN)
    assert tui._build_view(120)["cursor_position"] == 1


@pytest.mark.parametrize(("key", "verb"), [("k", "kill_process"), ("+", "nice_increase"), ("-", "nice_decrease")])
def test_a_mutating_key_defers_to_the_loop_instead_of_acting(key, verb, fake_store, fake_alerts, fake_config):
    """`_handle_key` is pure — no curses I/O — so a key that needs a popup
    records what to do and returns `"modal"` (design §5.4)."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._handle_key(ord(key)) == "modal"
    assert tui._pending == verb


def test_the_help_overlay_documents_both_hotkey_tables(fake_store, fake_alerts, fake_config):
    """2.X-a's invariant — a bound key cannot go undocumented — now has to
    span the keycode table too, or the arrows would be silent."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    text = " ".join(c.text for row in tui._help_lines() for c in row.cells)

    for spec in tui_mod.Tui._HOTKEYS.values():
        assert spec["desc"] in text, spec
    documented = [spec for spec in tui_mod.Tui._SPECIAL_HOTKEYS.values() if spec.get("desc")]
    for spec in documented:
        assert spec["desc"] in text, spec
        assert spec["label"] in text, spec

    # An entry with no `desc` is an ALIAS of one that has it (KEY_ENTER beside
    # 10) and must not be listed twice -- but it must still be an alias of a
    # verb the table really documents, not an orphan.
    verbs = {spec["action"] for spec in documented}
    for spec in tui_mod.Tui._SPECIAL_HOTKEYS.values():
        if not spec.get("desc"):
            assert spec["action"] in verbs, spec


# ------------------------------------------------------- acting on a process


def test_the_selected_process_is_the_row_on_screen(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.cursor_position = 2
    process, refusal = tui._selected_process()
    assert refusal is None
    assert process["pid"] == 1002


def test_the_program_view_refuses_to_act(fake_store, fake_alerts, fake_config):
    """v4 resolves the pid from the PROCESS list even while the PROGRAM list is
    displayed (`glances_curses.py:638`,`:641`,`:647`), acting on a row other
    than the one shown. v5's programlist carries no pid at all (design §8.3)."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.programs = True
    process, refusal = tui._selected_process()
    assert process is None
    assert "program view" in refusal


def test_glances_refuses_to_act_on_itself(fake_store, fake_alerts, fake_config):
    """The engine guards this with a bare `assert` (`processes.py:782`), which
    `python -O` strips — and it guards only `kill`, not the nice keys."""
    import os

    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._cursor_items = [{"pid": os.getpid(), "name": "glances"}]
    process, refusal = tui._selected_process()
    assert process is None
    assert "Glances itself" in refusal


def test_an_empty_process_list_refuses_rather_than_raising(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config, n=0)
    process, refusal = tui._selected_process()
    assert process is None
    assert "No process" in refusal


def test_kill_asks_first_and_acts_on_the_pid_it_named(monkeypatch, fake_store, fake_alerts, fake_config):
    """The whole point of §5.6: the pid is captured BEFORE the popup and the
    engine is called with that captured value. Here the list re-sorts while
    the confirmation is up — a re-resolve by index would kill the wrong one."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.cursor_position = 1  # pid 1001
    killed = []
    monkeypatch.setattr(tui_mod.glances_processes, "kill", lambda pid: killed.append(pid))

    asked = []

    def _yesno(self, stdscr, message):
        asked.append(message)
        tui._cursor_items = list(reversed(tui._cursor_items))  # the list re-sorts
        return True

    monkeypatch.setattr(tui_mod.Tui, "_popup_yesno", _yesno)
    tui._pending = "kill_process"
    tui._run_pending(MagicMock())

    assert "1001" in asked[0] and "proc1" in asked[0]
    assert killed == [1001]


def test_answering_no_kills_nothing(monkeypatch, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    killed = []
    monkeypatch.setattr(tui_mod.glances_processes, "kill", lambda pid: killed.append(pid))
    monkeypatch.setattr(tui_mod.Tui, "_popup_yesno", lambda self, stdscr, message: False)
    tui._pending = "kill_process"
    tui._run_pending(MagicMock())
    assert killed == []


def test_nice_does_not_ask_but_reports_a_refusal(monkeypatch, fake_store, fake_alerts, fake_config):
    """v4 logs a refused renice and shows nothing (`processes.py:767`,`:778`),
    so the key looks broken to a TUI user. The engine now says whether it
    worked and the TUI puts a refusal on screen (design §5.6)."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    monkeypatch.setattr(tui_mod.glances_processes, "nice_increase", lambda pid: False)
    shown = []
    monkeypatch.setattr(tui_mod.Tui, "_popup_info", lambda self, stdscr, message: shown.append(message))
    monkeypatch.setattr(tui_mod.Tui, "_popup_yesno", lambda self, stdscr, message: pytest.fail("nice must not ask"))

    tui._pending = "nice_increase"
    tui._run_pending(MagicMock())
    assert shown and "Not allowed" in shown[0]


def test_a_process_that_exited_is_reported_not_raised(monkeypatch, fake_store, fake_alerts, fake_config):
    import psutil

    from glances.outputs import glances_curses as tui_mod

    def _gone(pid):
        raise psutil.NoSuchProcess(pid)

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    monkeypatch.setattr(tui_mod.glances_processes, "kill", _gone)
    monkeypatch.setattr(tui_mod.Tui, "_popup_yesno", lambda self, stdscr, message: True)
    shown = []
    monkeypatch.setattr(tui_mod.Tui, "_popup_info", lambda self, stdscr, message: shown.append(message))

    tui._pending = "kill_process"
    tui._run_pending(MagicMock())
    assert shown and "already gone" in shown[0]


def test_a_refusal_is_shown_and_nothing_is_touched(monkeypatch, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config, n=0)
    monkeypatch.setattr(tui_mod.glances_processes, "kill", lambda pid: pytest.fail("nothing to kill"))
    shown = []
    monkeypatch.setattr(tui_mod.Tui, "_popup_info", lambda self, stdscr, message: shown.append(message))

    tui._pending = "kill_process"
    tui._run_pending(MagicMock())
    assert shown and "No process" in shown[0]


def test_the_stashed_order_is_the_one_the_renderer_draws(fake_store, fake_alerts, fake_config):
    """`_cursor_items` must be filtered exactly as the renderer filters, or
    index *i* here would not be the row drawn at *i*."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    snapshot = {"processlist": {"data": [{"pid": 1}, "not-a-dict", {"pid": 2}]}}
    assert tui._ordered_process_items(snapshot) == [{"pid": 1}, {"pid": 2}]


def test_the_cursor_follows_whichever_process_block_is_drawn(fake_store, fake_alerts, fake_config):
    """`j` swaps processlist for programlist in the frame; the cursor bound and
    the stashed order have to follow it, not stay pinned to one name."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._cursor_block_name() == "processlist"
    tui._view.programs = True
    assert tui._cursor_block_name() == "programlist"
    snapshot = {"processlist": {"data": [{"pid": 1}]}, "programlist": {"data": [{"name": "a"}, {"name": "b"}]}}
    assert len(tui._ordered_process_items(snapshot)) == 2


# --------------------------------------- escape sequences ncurses hands back


class _ScriptedScreen:
    """A stdscr whose `getch` replays a byte script, honouring `nodelay`.

    `nodelay(True)` is what `_read_key` uses to peek behind an ESC, so the
    script must be able to say "nothing more right now" — which is what the
    `None` sentinel means here.
    """

    def __init__(self, script, size=(40, 120)):
        self._script = list(script)
        self._nodelay = False
        self._size = size

    def nodelay(self, flag):
        self._nodelay = bool(flag)

    def getmaxyx(self):
        return self._size

    def __getattr__(self, name):
        """Every other curses call (erase, addstr, refresh, timeout…) is a
        no-op here: these tests are about which BYTES reach `_handle_key`,
        not about what gets painted."""
        return lambda *a, **kw: None

    def getch(self):
        if not self._script:
            return -1
        if self._script[0] is None:
            # Nothing pending: a non-blocking read says so, a blocking one
            # would wait — which no test wants.
            self._script.pop(0)
            return -1
        return self._script.pop(0)


def test_a_lone_escape_is_still_escape(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._read_key(_ScriptedScreen([27, None])) == 27
    assert tui._handle_key(27) == "quit"


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ([27, ord("["), ord("B")], curses.KEY_DOWN),  # normal cursor mode
        ([27, ord("O"), ord("B")], curses.KEY_DOWN),  # application cursor mode
        ([27, ord("["), ord("A")], curses.KEY_UP),
        ([27, ord("O"), ord("A")], curses.KEY_UP),
    ],
)
def test_an_unassembled_arrow_resolves_to_its_key(script, expected, fake_store, fake_alerts, fake_config):
    """ncurses translates whichever form its terminfo entry lists and hands
    the other back byte by byte. Observed live: under a pty announcing
    `xterm-256color`, `\\x1b[B` arrived as 27, 91, 66 — and 27 means QUIT."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._read_key(_ScriptedScreen(script)) == expected


def test_an_arrow_key_does_not_quit_glances(fake_store, fake_alerts, fake_config):
    """The regression this guards: before `_read_key`, pressing Down in such a
    terminal exited Glances on the leading ESC."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    key = tui._read_key(_ScriptedScreen([27, ord("["), ord("B")]))
    assert tui._handle_key(key) != "quit"
    assert tui._view.cursor_position == 1


def test_an_unknown_escape_sequence_is_swallowed_whole(fake_store, fake_alerts, fake_config):
    """A mouse report, a bracketed paste or an unmapped function key is an
    escape sequence too. None of them may quit, and none of them may have its
    tail dispatched as separate keystrokes — `[`, `2`, `~` are not hotkeys
    today, but `O` and `B` are."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._read_key(_ScriptedScreen([27, ord("["), ord("2"), ord("~")])) == -1


def test_the_peek_is_non_blocking_and_restores_the_mode(fake_store, fake_alerts, fake_config):
    """A real Esc must cost nothing, and the loop's own timeout must survive
    the peek — leaving `nodelay` on would turn the getch loop into a spin."""
    from glances.outputs import glances_curses as tui_mod

    calls = []

    class _Recording(_ScriptedScreen):
        def nodelay(self, flag):
            calls.append(flag)
            super().nodelay(flag)

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._read_key(_Recording([27, None]))
    assert calls == [True, False]


def test_a_plain_key_never_pays_for_the_peek(fake_store, fake_alerts, fake_config):
    """Only ESC is ambiguous; every other key returns before `nodelay`."""
    from glances.outputs import glances_curses as tui_mod

    calls = []

    class _Recording(_ScriptedScreen):
        def nodelay(self, flag):
            calls.append(flag)
            super().nodelay(flag)

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._read_key(_Recording([ord("q")])) == ord("q")
    assert calls == []


def test_a_plain_key_after_escape_means_the_escape_was_real(fake_store, fake_alerts, fake_config):
    """Only `[` (CSI) or `O` (SS3) can START a sequence. Anything else means
    the Esc was an Esc — and the key is handed back rather than eaten, which
    in a text field is the difference between cancelling and losing whatever
    was typed next."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    screen = _ScriptedScreen([27] + [ord("x")] * 100)

    assert tui._read_key(screen) == 27
    # Exactly one key was looked at, not the bounded tail and certainly not
    # the whole 100.
    assert len(screen._script) == 99


def test_an_unknown_sequence_is_consumed_to_its_final_byte_and_no_further(fake_store, fake_alerts, fake_config):
    """`\x1b[1;5A` (Ctrl-Up) is a sequence this table does not name. It must be
    swallowed whole — and stop at its final byte, because reading the bounded
    tail regardless would eat the keystrokes after it."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    rest = [ord("a"), ord("b")]
    screen = _ScriptedScreen([27, *(ord(c) for c in "[1;5A"), *rest])

    assert tui._read_key(screen) == -1
    assert screen._script == rest


def test_the_escape_tail_is_bounded(fake_store, fake_alerts, fake_config):
    """A terminal emitting a sequence with no final byte must not hold the
    loop. `[` starts one, so the peek keeps reading — up to the bound."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    screen = _ScriptedScreen([27, ord("[")] + [ord("1")] * 100)

    assert tui._read_key(screen) == -1
    assert len(screen._script) >= 100 - tui_mod.Tui._ESCAPE_TAIL_MAX


def test_the_loop_itself_reads_keys_through_the_resolver(fake_store, fake_alerts, fake_config):
    """Testing `_read_key` in isolation proves nothing about the loop: the
    original defect was precisely that `_loop` called `getch` directly, so an
    arrow key's leading ESC reached `_handle_key` and quit. This drives the
    real loop with the byte script a pty produced, and asserts the cursor
    moved — which cannot happen if the resolver is bypassed."""
    from glances.outputs import glances_curses as tui_mod

    script = [27, ord("["), ord("B"), None, 27, ord("["), ord("B"), None, ord("q")]

    screen = _ScriptedScreen(script)
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    # Two process rows available to move onto.
    tui._note_cursor_bound = lambda frame: setattr(tui, "_cursor_max", 5)

    tui._loop(screen)

    assert tui._view.cursor_position == 2
    assert tui._stop_event.is_set()  # `q` still quits


def test_arrows_now_scroll_the_help_overlay_instead_of_closing_it(fake_store, fake_alerts, fake_config):
    """A latent bug the resolver fixes for free: `_handle_help_key` already
    accepted `curses.KEY_DOWN`, but an untranslated Down arrived as a bare 27
    — which closes the overlay. Scrolling the help with the arrows only ever
    worked in terminals whose terminfo matched."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.show_help = True

    key = tui._read_key(_ScriptedScreen([27, ord("["), ord("B")]))
    assert tui._handle_key(key) == "repaint"
    assert tui._view.show_help is True
    assert tui._help_scroll == 1


# ------------------------------------------- 2.X-b3: extended stats (`e`)


@pytest.fixture
def engine(monkeypatch):
    """The process engine, with its `e` state isolated per test."""
    from glances.outputs import glances_curses as tui_mod

    monkeypatch.setattr(tui_mod.glances_processes, "extended_pid", None, raising=False)
    monkeypatch.setattr(tui_mod.glances_processes, "extended_process", None, raising=False)
    monkeypatch.setattr(tui_mod.glances_processes, "disable_extended_tag", True, raising=False)
    return tui_mod.glances_processes


def test_enter_defers_to_the_loop_like_the_other_selection_keys(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._handle_key(10) == "modal"
    assert tui._pending == "extended"


def test_e_no_longer_pins(fake_store, fake_alerts, fake_config):
    """ENTER replaced `e` as the pin/unpin key."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._handle_key(ord("e")) == "ignored"
    assert tui._pending is None


def test_e_pins_the_selected_pid_on_the_engine(engine, fake_store, fake_alerts, fake_config):
    """A PID, not a position: the list re-sorts every cycle, so a position
    would make the block describe a moving target (design §5.5)."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.cursor_position = 2

    tui._pending = "extended"
    tui._run_pending(MagicMock())

    assert tui._view.extended is True
    assert engine.extended_pid == 1002
    assert engine.disable_extended_tag is False


def test_e_again_unpins_and_stops_the_engine_grabbing(engine, fake_store, fake_alerts, fake_config):
    """Clearing `extended_process` is what actually stops the grab — it is
    keyed on that being set, not on `disable_extended_tag`. v4 leaves it set
    and keeps paying for it after `e` is pressed again."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._pending = "extended"
    tui._run_pending(MagicMock())
    engine.extended_process = {"pid": 1000, "name": "proc0"}

    tui._pending = "extended"
    tui._run_pending(MagicMock())

    assert tui._view.extended is False
    assert engine.extended_pid is None
    assert engine.extended_process is None
    assert engine.disable_extended_tag is True


def test_the_cursor_freezes_while_extended_is_on(engine, fake_store, fake_alerts, fake_config):
    """v4 does the same (`glances_curses.py:356`). Without it the block
    describes whatever the cursor last touched while the user is still
    moving it."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._handle_key(curses.KEY_DOWN)
    assert tui._view.cursor_position == 1

    tui._pending = "extended"
    tui._run_pending(MagicMock())

    assert tui._handle_key(curses.KEY_DOWN) == "ignored"
    assert tui._handle_key(curses.KEY_UP) == "ignored"
    assert tui._view.cursor_position == 1

    # ... and unfreezes when `e` is pressed again.
    tui._pending = "extended"
    tui._run_pending(MagicMock())
    assert tui._handle_key(curses.KEY_DOWN) == "changed"


def test_e_may_target_glances_itself_where_k_may_not(engine, fake_store, fake_alerts, fake_config):
    """`e` only LOOKS at the process. Refusing to show Glances its own
    extended stats would be the surprise, not the protection."""
    import os

    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._cursor_items = [{"pid": os.getpid(), "name": "glances"}]

    assert tui._selected_process(mutating=False)[0] is not None
    assert tui._selected_process(mutating=True)[0] is None

    tui._pending = "extended"
    tui._run_pending(MagicMock())
    assert engine.extended_pid == os.getpid()


def test_e_refuses_in_the_program_view(monkeypatch, engine, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._view.programs = True
    shown = []
    monkeypatch.setattr(tui_mod.Tui, "_popup_info", lambda self, stdscr, message: shown.append(message))

    tui._pending = "extended"
    tui._run_pending(MagicMock())

    assert shown and "program view" in shown[0]
    assert tui._view.extended is False
    assert engine.extended_pid is None


def test_unpinning_is_never_refused_by_a_selection(engine, fake_store, fake_alerts, fake_config):
    """Turning `e` OFF needs no selection — otherwise pressing `j` while
    pinned would trap the user with a block they cannot dismiss."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._pending = "extended"
    tui._run_pending(MagicMock())
    assert tui._view.extended is True

    tui._view.programs = True  # the very state that refuses to PIN
    tui._pending = "extended"
    tui._run_pending(MagicMock())
    assert tui._view.extended is False


def test_the_extended_payload_reaches_the_renderer_through_the_view(engine, fake_store, fake_alerts, fake_config):
    """Through `view`, never by the renderer reaching for the singleton: the
    renderers are pure functions of (payload, fields, view), and this also
    keeps the extended stats out of the REST payload entirely (design §8.1)."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    assert "extended_process" not in tui._build_view(120)

    tui._pending = "extended"
    tui._run_pending(MagicMock())
    engine.extended_process = {"pid": 1000, "name": "proc0", "cpu_min": 1.0}

    assert tui._build_view(120)["extended_process"]["pid"] == 1000


def test_a_stale_extended_payload_is_not_published(engine, fake_store, fake_alerts, fake_config):
    """Two cycles need this guard: the one after `e` (the engine has not
    grabbed yet) and the one after the pin moves. Showing the previous
    process' numbers under the new name is worse than showing nothing."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._pending = "extended"
    tui._run_pending(MagicMock())
    engine.extended_process = {"pid": 4242, "name": "someone-else"}

    assert "extended_process" not in tui._build_view(120)


def test_a_shrink_repins_so_the_block_describes_the_underlined_row(engine, fake_store, fake_alerts, fake_config):
    """`e` freezes the cursor, so nothing the USER does separates the pin from
    the underline. A shrink can — the block spends four rows of the list's
    budget. Re-pinning keeps what is described equal to what is selected."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Frame, PluginBlock, Row

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config, n=20)
    tui._view.cursor_position = 15
    tui._pending = "extended"
    tui._run_pending(MagicMock())
    assert engine.extended_pid == 1015

    # The terminal shrinks to 1 header + 3 item rows.
    tui._note_cursor_bound(Frame(right=[PluginBlock(name="processlist", rows=[Row() for _ in range(4)])]))

    assert tui._view.cursor_position == 2
    assert engine.extended_pid == 1002


def test_no_repin_when_extended_is_off(engine, fake_store, fake_alerts, fake_config):
    """A shrink with no pin must not create one."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Frame, PluginBlock, Row

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config, n=20)
    tui._view.cursor_position = 15
    tui._note_cursor_bound(Frame(right=[PluginBlock(name="processlist", rows=[Row() for _ in range(4)])]))

    assert tui._view.cursor_position == 2
    assert engine.extended_pid is None


def test_the_vertical_solver_is_told_what_the_block_costs(engine, fake_store, fake_alerts, fake_config):
    """`_fit_right_column` must PASS the cost, not merely have it available.
    Without this the solver keeps its "one line per data row plus one header"
    model and the body overflows by the height of the block."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Frame, PluginBlock, Row

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    seen = {}

    def _spy(**kwargs):
        seen.update(kwargs)
        return {"processlist": 5}

    monkeypatched = tui_mod.plan_right_column
    tui_mod.plan_right_column = _spy
    try:
        frame = Frame(
            top=[PluginBlock(name="mem", rows=[Row()])],
            right=[PluginBlock(name="processlist", rows=[Row() for _ in range(6)], data_count=40)],
        )
        payload = {"pid": 1, "name": "hot"}
        tui._fit_right_column({"extended_process": payload}, frame, 40)
    finally:
        tui_mod.plan_right_column = monkeypatched

    from glances.plugins.processlist.render_curses import extended_block_height

    assert seen["process_extra_rows"] == extended_block_height(payload)
    assert seen["process_extra_rows"] > 0


def test_nothing_extra_is_reserved_when_the_block_is_off(engine, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Frame, PluginBlock, Row

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    seen = {}

    def _spy(**kwargs):
        seen.update(kwargs)
        return {"processlist": 5}

    original = tui_mod.plan_right_column
    tui_mod.plan_right_column = _spy
    try:
        frame = Frame(
            top=[PluginBlock(name="mem", rows=[Row()])],
            right=[PluginBlock(name="processlist", rows=[Row() for _ in range(6)], data_count=40)],
        )
        tui._fit_right_column({}, frame, 40)
    finally:
        tui_mod.plan_right_column = original

    assert seen["process_extra_rows"] == 0


def test_the_tui_unfreezes_when_the_pinned_process_exits(engine, fake_store, fake_alerts, fake_config):
    """The pin can end without this TUI asking: the process exits and the
    engine forgets it. Without the re-sync, `e` would leave the cursor frozen
    on a block that is no longer drawn, and the next `e` would UNpin something
    already gone — two presses to get back to where one should."""
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Frame, PluginBlock, Row

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._pending = "extended"
    tui._run_pending(MagicMock())
    assert tui._view.extended is True
    assert tui._handle_key(curses.KEY_DOWN) == "ignored"  # frozen

    engine.extended_pid = None  # the engine dropped a dead pin
    tui._note_cursor_bound(Frame(right=[PluginBlock(name="processlist", rows=[Row() for _ in range(6)])]))

    assert tui._view.extended is False
    assert tui._handle_key(curses.KEY_DOWN) == "changed"  # and moves again


def test_a_live_pin_is_not_dropped_by_the_resync(engine, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Frame, PluginBlock, Row

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    tui._pending = "extended"
    tui._run_pending(MagicMock())
    tui._note_cursor_bound(Frame(right=[PluginBlock(name="processlist", rows=[Row() for _ in range(6)])]))

    assert tui._view.extended is True
    assert engine.extended_pid == 1000


# ------------------------------------------- 2.X-b4: the process filter


@pytest.fixture
def filtered(monkeypatch):
    """The engine's filter, isolated per test.

    The whole `GlancesFilter` is swapped rather than the two properties:
    `process_filter_input` is read-only (it reads through to the filter
    object), so there is nothing to patch there — and replacing the object
    resets the compiled regex and the raw input together, which is what
    "no filter" actually means.
    """
    from glances.filter import GlancesFilter
    from glances.outputs import glances_curses as tui_mod

    monkeypatch.setattr(tui_mod.glances_processes, "_filter", GlancesFilter(), raising=False)
    return tui_mod.glances_processes


def _answer(monkeypatch, tui_mod, text):
    """Make the input popup return `text` without a terminal."""
    seen = {}

    def _input(self, stdscr, message, value=""):
        seen["message"] = message
        seen["seed"] = value
        return text

    monkeypatch.setattr(tui_mod.Tui, "_popup_input", _input)
    return seen


def test_enter_is_keyed_by_code_so_the_help_can_name_it(fake_store, fake_alerts, fake_config):
    """`chr(10)` is well defined, but ENTER lives in the keycode table so the
    overlay prints "ENTER" instead of a line break."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    assert 10 in tui_mod.Tui._SPECIAL_HOTKEYS
    assert "\n" not in tui_mod.Tui._HOTKEYS
    assert tui._handle_key(10) == "modal"
    assert tui._pending == "extended"


def test_the_keypad_enter_is_an_alias(fake_store, fake_alerts, fake_config):
    """Some terminals send KEY_ENTER instead of 10; both must work, and the
    overlay must list the key once."""
    import curses as _curses

    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._handle_key(_curses.KEY_ENTER) == "modal"
    assert tui._pending == "extended"
    assert " ".join(c.text for row in tui._help_lines() for c in row.cells).count("ENTER") == 1


def test_f4_opens_the_process_filter(fake_store, fake_alerts, fake_config):
    import curses as _curses

    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._handle_key(_curses.KEY_F4) == "modal"
    assert tui._pending == "edit_filter"
    assert any("F4" in c.text and "process filter" in c.text for row in tui._help_lines() for c in row.cells)


def test_a_filter_typed_at_the_prompt_reaches_the_engine(monkeypatch, filtered, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    _answer(monkeypatch, tui_mod, ".*python.*")

    tui._pending = "edit_filter"
    tui._run_pending(MagicMock())

    assert filtered.process_filter == ".*python.*"


def test_the_prompt_is_seeded_with_the_current_filter(monkeypatch, filtered, fake_store, fake_alerts, fake_config):
    """Editing an existing filter must not mean retyping it."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = "python"
    seen = _answer(monkeypatch, tui_mod, "python3")

    tui._pending = "edit_filter"
    tui._run_pending(MagicMock())

    assert seen["seed"] == "python"
    assert filtered.process_filter == "python3"


def test_escaping_the_prompt_changes_nothing(monkeypatch, filtered, fake_store, fake_alerts, fake_config):
    """None is ESC. A user who opened the prompt by accident gets back exactly
    where they were -- which `curses.textpad.Textbox`, what v4 uses, cannot
    express at all."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = "python"
    _answer(monkeypatch, tui_mod, None)

    tui._pending = "edit_filter"
    tui._run_pending(MagicMock())

    assert filtered.process_filter == "python"


def test_an_empty_answer_clears_the_filter(monkeypatch, filtered, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = "python"
    _answer(monkeypatch, tui_mod, "   ")

    tui._pending = "edit_filter"
    tui._run_pending(MagicMock())

    assert filtered.process_filter is None


def test_an_invalid_pattern_is_reported(monkeypatch, filtered, fake_store, fake_alerts, fake_config):
    """`GlancesFilter`'s setter compiles the regex and, on failure, quietly
    sets the filter back to None and writes a log line
    (`glances/filter.py:141-145`). In v4 that makes a typo a keypress that
    does nothing, with no feedback anywhere the user is looking."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    _answer(monkeypatch, tui_mod, "[unterminated")
    shown = []
    monkeypatch.setattr(tui_mod.Tui, "_popup_info", lambda self, stdscr, m: shown.append(m))

    tui._pending = "edit_filter"
    tui._run_pending(MagicMock())

    assert filtered.process_filter is None
    assert shown and "valid filter pattern" in shown[0]


def test_a_valid_pattern_is_not_reported(monkeypatch, filtered, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    _answer(monkeypatch, tui_mod, "python")
    monkeypatch.setattr(tui_mod.Tui, "_popup_info", lambda self, stdscr, m: pytest.fail(f"unexpected popup: {m}"))

    tui._pending = "edit_filter"
    tui._run_pending(MagicMock())

    assert filtered.process_filter == "python"


def test_E_erases_the_filter_without_asking(filtered, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = "python"

    assert tui._handle_key(ord("E")) == "changed"
    assert filtered.process_filter is None


def test_no_summary_without_a_filter(filtered, fake_store, fake_alerts, fake_config):
    """v4 draws the aggregate rows only under a FILTERED table, which is also
    why `M` could not ship before this chantier."""
    from glances.outputs import glances_curses as tui_mod

    tui = _tui_with_processes(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._filter_summary() is None
    assert "filter_summary" not in tui._build_view(120)


_PYTHON = {"pid": 1, "name": "python", "cpu_percent": 1.0}
_FIREFOX = {"pid": 2, "name": "firefox", "cpu_percent": 90.0}


def _publish(store, filter_id, *processes):
    """Publish a process list, built by the engine when its filter had this ID."""
    store.as_dict.return_value = {"processlist": {"data": list(processes), "_filter_id": filter_id}}


def test_the_summary_sums_the_rows_on_screen(filtered, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = "python"
    _publish(
        fake_store,
        filtered.process_filter_id,
        {"pid": 1, "name": "python", "cpu_percent": 2.0, "memory_percent": 1.0},
        {"pid": 2, "name": "python", "cpu_percent": 3.0, "memory_percent": 0.5},
    )

    summary = tui._filter_summary()
    assert summary["current"]["cpu_percent"] == 5.0
    assert summary["current"]["memory_percent"] == 1.5


def test_min_and_max_accumulate_across_frames(filtered, fake_store, fake_alerts, fake_config):
    """A pure renderer cannot remember, so the memory lives in the TUI. v4
    keeps it on the plugin instance instead, which is what makes its renderer
    stateful."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = "python"

    # Neither extreme is the LAST sample, on purpose: with 5, 2, 9 an
    # accumulator that simply overwrote would still report max 9.
    for total in (5.0, 9.0, 2.0):
        _publish(fake_store, filtered.process_filter_id, {"pid": 1, "name": "python", "cpu_percent": total})
        summary = tui._filter_summary()

    assert summary["current"]["cpu_percent"] == 2.0
    assert summary["min"]["cpu_percent"] == 2.0
    assert summary["max"]["cpu_percent"] == 9.0


def test_M_resets_the_accumulated_min_and_max(filtered, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = "python"
    for total in (5.0, 2.0, 9.0):
        _publish(fake_store, filtered.process_filter_id, {"pid": 1, "name": "python", "cpu_percent": total})
        tui._filter_summary()

    assert tui._handle_key(ord("M")) == "modal"
    tui._pending = "reset_minmax"
    tui._run_pending(MagicMock())

    _publish(fake_store, filtered.process_filter_id, {"pid": 1, "name": "python", "cpu_percent": 4.0})
    summary = tui._filter_summary()
    assert summary["min"]["cpu_percent"] == 4.0
    assert summary["max"]["cpu_percent"] == 4.0


def test_M_without_a_filter_says_so(monkeypatch, filtered, fake_store, fake_alerts, fake_config):
    """v4 reads its reset flag inside `if process_filter is not None`, so with
    no filter the key does nothing AND says nothing."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    shown = []
    monkeypatch.setattr(tui_mod.Tui, "_popup_info", lambda self, stdscr, m: shown.append(m))

    tui._pending = "reset_minmax"
    tui._run_pending(MagicMock())

    assert shown and "No process filter" in shown[0]


def test_changing_the_filter_resets_the_memory(filtered, fake_store, fake_alerts, fake_config):
    """The extremes describe a set of processes that no longer exists; keeping
    them would make the new filter start from the old one's numbers."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = "python"
    _publish(fake_store, filtered.process_filter_id, {"pid": 1, "name": "python", "cpu_percent": 90.0})
    tui._filter_summary()

    tui._set_filter("bash")
    _publish(fake_store, filtered.process_filter_id, {"pid": 2, "name": "bash", "cpu_percent": 1.0})

    assert tui._filter_summary()["max"]["cpu_percent"] == 1.0


@pytest.mark.parametrize(
    ("old", "old_rows", "new", "new_rows"),
    [
        pytest.param(None, [_PYTHON, _FIREFOX], "python", [_PYTHON], id="first filter"),
        pytest.param("firefox", [_FIREFOX], "python", [_PYTHON], id="another filter"),
        pytest.param("python", [_PYTHON], "python|firefox", [_PYTHON, _FIREFOX], id="wider filter"),
    ],
)
def test_the_rows_of_the_previous_filter_are_not_a_sample(
    filtered, fake_store, fake_alerts, fake_config, old, old_rows, new, new_rows
):
    """The engine applies a new filter to its next list only. Until then, the
    min and max took the rows of the previous one, and kept them."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = old
    _publish(fake_store, filtered.process_filter_id, *old_rows)
    tui._build_frame()

    tui._set_filter(new)
    tui._build_frame()
    _publish(fake_store, filtered.process_filter_id, *new_rows)
    tui._build_frame()
    summary = tui._build_view(120)["filter_summary"]
    expected = sum(row["cpu_percent"] for row in new_rows)
    assert [summary[row]["cpu_percent"] for row in ("current", "min", "max")] == [expected] * 3


def test_the_list_published_before_the_first_scan_is_not_a_sample(filtered, fake_store, fake_alerts, fake_config):
    """With `--process-filter`, the min stayed at 0 from that empty list. Once
    the filter is applied, an empty list is a sample: the program has stopped."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = "python"
    _publish(fake_store, None)
    tui._build_frame()
    assert set(tui._build_view(120)["filter_summary"]) == {"current"}, "no min/max to show yet"

    for rows, expected in (([_PYTHON], 1.0), ([], 0.0)):
        _publish(fake_store, filtered.process_filter_id, *rows)
        tui._build_frame()
        assert tui._build_view(120)["filter_summary"]["min"]["cpu_percent"] == expected


def test_erasing_the_filter_resets_the_memory(filtered, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    filtered.process_filter = "python"
    _publish(fake_store, filtered.process_filter_id, {"pid": 1, "name": "python", "cpu_percent": 90.0})
    tui._filter_summary()

    tui._handle_key(ord("E"))

    assert tui._view.filter_mmm == {"min": {}, "max": {}}


# ----------------------------------------- the text input popup (2.X-b4)


class _FakeInputWindow:
    """A popup window that replays a key script and records what was drawn."""

    def __init__(self, keys):
        self._keys = list(keys)
        self.drawn = []
        self.exhausted = False

    def getch(self):
        if self._keys:
            key = self._keys.pop(0)
            # `None` means "nothing pending right now", without the script
            # being over -- which is what `_read_key`'s non-blocking peek sees
            # behind a real Esc.
            return -1 if key is None else key
        # The script is spent. Without this the popup's own loop -- which only
        # exits on submit, on cancel, or on `stop()` -- would spin forever, and
        # a regression that swallowed ESC would HANG the suite instead of
        # failing it.
        self.exhausted = True
        return -1

    def addnstr(self, y, x, text, n):
        self.drawn.append(text[:n])

    def __getattr__(self, name):
        return lambda *a, **kw: None


def _typed(monkeypatch, tui, keys):
    window = _FakeInputWindow(keys)
    monkeypatch.setattr(type(tui), "_popup_window", lambda self, stdscr, message, extra_rows=0: window)
    # Running out of script ends the popup, so a key the loop should have
    # acted on but did not is a failed assertion and not a hung test.
    original = tui._stop_event.is_set
    tui._stop_event.is_set = lambda: window.exhausted or original()
    return window


def test_typing_and_submitting_returns_the_text(monkeypatch, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    _typed(monkeypatch, tui, [ord("p"), ord("y"), ord("\n")])
    assert tui._popup_input(MagicMock(), "filter: ") == "py"


def test_escape_cancels_and_returns_none(monkeypatch, fake_store, fake_alerts, fake_config):
    """The case `curses.textpad.Textbox` — what v4 uses — cannot express at
    all: there is no cancel, so a prompt opened by accident has to be cleared
    by hand."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    # `None` is "nothing pending" -- what the peek behind a real Esc sees. The
    # keys after it are never read if the popup honours the cancel; without
    # them, "returned None" would also be satisfied by a loop that simply ran
    # out of script, which is not the same thing at all.
    window = _typed(monkeypatch, tui, [ord("p"), 27, None, ord("q"), ord("\n")])

    assert tui._popup_input(MagicMock(), "filter: ") is None
    assert window.exhausted is False, "the ESC was swallowed and the loop kept reading"


@pytest.mark.parametrize("erase", [127, 8, curses.KEY_BACKSPACE])
def test_every_backspace_a_terminal_sends_erases(erase, monkeypatch, fake_store, fake_alerts, fake_config):
    """127 is DEL, which most terminals actually send for Backspace; 8 is ^H,
    which some still do."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    _typed(monkeypatch, tui, [ord("a"), ord("b"), erase, ord("\n")])
    assert tui._popup_input(MagicMock(), "filter: ") == "a"


def test_ctrl_u_clears_the_whole_line_before_retyping(monkeypatch, fake_store, fake_alerts, fake_config):
    """The hidden prefix of a scrolling field must go too."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    seed = "a" * (tui._INPUT_FIELD + 5)
    _typed(monkeypatch, tui, [21, ord("x"), ord("\n")])

    assert tui._popup_input(MagicMock(), "filter: ", seed) == "x"


@pytest.mark.parametrize("finish, expected", [([10], None), ([27, None], "python")], ids=["submit", "cancel"])
def test_ctrl_u_only_changes_the_active_filter_on_submit(
    finish, expected, monkeypatch, filtered, fake_store, fake_alerts, fake_config
):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._set_filter("python")
    window = _typed(monkeypatch, tui, [21, *finish])

    tui._edit_filter(MagicMock())

    assert not window.exhausted
    assert window.drawn[-1].strip() == ""
    assert filtered.process_filter == expected


def test_backspace_on_an_empty_field_is_harmless(monkeypatch, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    _typed(monkeypatch, tui, [127, 127, ord("x"), ord("\n")])
    assert tui._popup_input(MagicMock(), "filter: ") == "x"


@pytest.mark.parametrize("submit", [10, 13, curses.KEY_ENTER])
def test_every_enter_a_terminal_sends_submits(submit, monkeypatch, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    _typed(monkeypatch, tui, [ord("z"), submit])
    assert tui._popup_input(MagicMock(), "filter: ") == "z"


def test_the_field_is_seeded_and_editable(monkeypatch, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    _typed(monkeypatch, tui, [127, ord("3"), ord("\n")])
    assert tui._popup_input(MagicMock(), "filter: ", "python") == "pytho3"


def test_a_non_printable_key_is_ignored_not_inserted(monkeypatch, fake_store, fake_alerts, fake_config):
    """An arrow or a function key arrives as a keycode far above 127; inserting
    `chr()` of it would put a stray glyph in the pattern."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    _typed(monkeypatch, tui, [ord("a"), curses.KEY_UP, curses.KEY_F5, ord("b"), ord("\n")])
    assert tui._popup_input(MagicMock(), "filter: ") == "ab"


def test_a_pattern_longer_than_the_box_scrolls(monkeypatch, fake_store, fake_alerts, fake_config):
    """The visible tail, not a truncated head: a user typing past the edge
    must keep seeing what they are typing."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    field = tui_mod.Tui._INPUT_FIELD
    # A repeating pattern rather than one character: with `xxxx...` the head
    # and the tail are identical, and a field that showed the wrong end would
    # look right.
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    text = "".join(alphabet[i % len(alphabet)] for i in range(field + 5))
    window = _typed(monkeypatch, tui, [*(ord(c) for c in text), ord("\n")])

    assert tui._popup_input(MagicMock(), "filter: ") == text
    assert all(len(drawn) == field for drawn in window.drawn)
    assert window.drawn[-1] == text[-field:]
    assert window.drawn[-1] != text[:field]


def test_a_popup_that_does_not_fit_cancels(monkeypatch, fake_store, fake_alerts, fake_config):
    """`_popup_window` returns None on a terminal too small to draw in. A
    prompt the user cannot see must not silently accept an empty pattern and
    clear their filter."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    monkeypatch.setattr(type(tui), "_popup_window", lambda self, stdscr, message, extra_rows=0: None)
    assert tui._popup_input(MagicMock(), "filter: ", "python") is None


def test_the_filter_prompt_fits_in_80_columns(monkeypatch, filtered, fake_store, fake_alerts, fake_config):
    """The popup was 84 columns wide, so F4 did nothing in an 80x24 terminal."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    window = _FakeInputWindow([ord("p"), ord("y"), ord("\n")])
    tui._stop_event.is_set = lambda: window.exhausted
    monkeypatch.setattr(tui_mod.curses, "newwin", lambda *geometry: window)
    stdscr = MagicMock()
    stdscr.getmaxyx.return_value = (24, 80)

    tui._edit_filter(stdscr)

    assert filtered.process_filter == "py"


def test_an_arrow_key_in_the_prompt_does_not_throw_the_text_away(monkeypatch, fake_store, fake_alerts, fake_config):
    """The prompt reads through `_read_key` too, so an untranslated arrow --
    which arrives as a bare 27 followed by its tail -- is swallowed rather
    than read as a cancel. Before this, pressing Left in the filter prompt
    discarded whatever had been typed.

    The cost, stated: Esc followed IMMEDIATELY by another keystroke now reads
    as an unrecognised sequence rather than a cancel. That is the same trade
    the main loop makes, and a user who means to cancel presses Esc and stops.
    """
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    _typed(monkeypatch, tui, [ord("a"), 27, ord("["), ord("D"), ord("b"), ord("\n")])

    assert tui._popup_input(MagicMock(), "filter: ") == "ab"


# ------------------------- F5 and the arrow keys (Phase 2.X, last bullet)


@pytest.fixture
def sorted_engine(monkeypatch):
    """The engine's sort key, isolated per test."""
    from glances.outputs import glances_curses as tui_mod

    monkeypatch.setattr(tui_mod.glances_processes, "_sort_key", "cpu_percent", raising=False)
    monkeypatch.setattr(tui_mod.glances_processes, "auto_sort", False, raising=False)
    return tui_mod.glances_processes


def test_f5_and_ctrl_r_both_drop_the_process_cache(monkeypatch, fake_store, fake_alerts, fake_config):
    """v4's `_handle_refresh` (`glances_curses.py:432-433`), under both of the
    spellings it accepts."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    calls = []
    monkeypatch.setattr(tui_mod.glances_processes, "reset_internal_cache", lambda: calls.append(1))

    assert tui._handle_key(curses.KEY_F5) == "changed"
    assert tui._handle_key(18) == "changed"
    assert len(calls) == 2


def test_a_failing_refresh_does_not_take_the_tui_down(monkeypatch, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    def _boom():
        raise RuntimeError("boom")

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    monkeypatch.setattr(tui_mod.glances_processes, "reset_internal_cache", _boom)
    assert tui._handle_key(curses.KEY_F5) == "changed"


def test_the_sort_arrows_step_v4s_own_loop(sorted_engine, fake_store, fake_alerts, fake_config):
    """`sort_processes_stats_list` (`processes.py:33-34`) is the list v4 steps
    through, and stepping wraps as its `%` does."""
    from glances.outputs import glances_curses as tui_mod
    from glances.processes import sort_processes_stats_list as loop

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)

    assert tui._handle_key(curses.KEY_SRIGHT) == "changed"
    assert sorted_engine.sort_key == loop[1]
    assert tui._handle_key(curses.KEY_SLEFT) == "changed"
    assert sorted_engine.sort_key == loop[0]
    # ... and wraps off the front.
    tui._handle_key(curses.KEY_SLEFT)
    assert sorted_engine.sort_key == loop[-1]


def test_the_sort_position_is_read_back_from_the_engine(sorted_engine, fake_store, fake_alerts, fake_config):
    """A sort set by `c`/`m`/`u` and one set by the arrows must be the same
    thing — so the position is read from the engine, never tracked here."""
    from glances.outputs import glances_curses as tui_mod
    from glances.processes import sort_processes_stats_list as loop

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    tui._handle_key(ord("u"))  # sort by username, through the letter key
    assert sorted_engine.sort_key == "username"

    tui._handle_key(curses.KEY_SRIGHT)
    assert sorted_engine.sort_key == loop[loop.index("username") + 1]


def test_an_unknown_sort_key_starts_the_loop_from_the_front(sorted_engine, fake_store, fake_alerts, fake_config):
    """`set_sort_key('auto')` leaves a key the loop does not carry; stepping
    from there must not raise."""
    from glances.outputs import glances_curses as tui_mod
    from glances.processes import sort_processes_stats_list as loop

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    sorted_engine._sort_key = "not_in_the_loop"

    tui._handle_key(curses.KEY_SRIGHT)
    assert sorted_engine.sort_key == loop[1]


def test_the_command_arrows_scroll_and_floor_at_zero(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)

    assert tui._handle_key(curses.KEY_LEFT) == "ignored"  # already at 0
    assert tui._handle_key(curses.KEY_RIGHT) == "scrolled"
    assert tui._handle_key(curses.KEY_RIGHT) == "scrolled"
    assert tui._view.command_offset == 2
    assert tui._handle_key(curses.KEY_LEFT) == "scrolled"
    assert tui._view.command_offset == 1
    assert tui._build_view(120)["command_offset"] == 1


def test_arrow_keys_sort_swaps_the_two_pairs(sorted_engine, fake_store, fake_alerts, fake_config):
    """v4 issue #3385 (`glances_curses.py:281-288`)."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, arrow_keys_sort=True)

    # Plain arrows now sort...
    assert tui._handle_key(curses.KEY_RIGHT) == "changed"
    assert sorted_engine.sort_key != "cpu_percent"
    assert tui._view.command_offset == 0
    # ... and SHIFT+arrows scroll.
    assert tui._handle_key(curses.KEY_SRIGHT) == "scrolled"
    assert tui._view.command_offset == 1


def test_the_help_describes_the_binding_that_is_actually_live(fake_store, fake_alerts, fake_config):
    """A static table would describe the wrong binding in one of the two
    configurations — and "the overlay cannot drift from what the TUI does" is
    the property every chantier since 2.X-a has kept."""
    from glances.outputs import glances_curses as tui_mod

    def rows(**kw):
        tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, **kw)
        return {r.cells[0].text.strip() for r in tui._help_lines()}

    default = rows()
    swapped = rows(arrow_keys_sort=True)

    assert any(line.startswith("SHIFT-RIGHT") and "sort" in line.lower() for line in default)
    assert any(line.startswith("RIGHT") and "command" in line.lower() for line in default)
    assert any(line.startswith("RIGHT") and "sort" in line.lower() for line in swapped)
    assert any(line.startswith("SHIFT-RIGHT") and "command" in line.lower() for line in swapped)


def test_disable_cursor_neutralises_the_scroll_but_not_the_sort(sorted_engine, fake_store, fake_alerts, fake_config):
    """v4 guards the scroll pair with `not disable_cursor` and the sort pair
    without (`glances_curses.py:281-288`); mirrored."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, disable_cursor=True)

    assert tui._handle_key(curses.KEY_RIGHT) == "ignored"
    assert tui._view.command_offset == 0
    assert tui._handle_key(curses.KEY_SRIGHT) == "changed"
    assert sorted_engine.sort_key != "cpu_percent"


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ([27, ord("["), ord("C")], curses.KEY_RIGHT),  # normal cursor mode
        ([27, ord("O"), ord("C")], curses.KEY_RIGHT),  # application cursor mode
        ([27, ord("["), ord("D")], curses.KEY_LEFT),
        ([27, ord("O"), ord("D")], curses.KEY_LEFT),
    ],
)
def test_the_horizontal_arrows_resolve_too(script, expected, fake_store, fake_alerts, fake_config):
    """Left and right were absent from the table until these keys were bound.

    Found in a pty, not in a test: `\\x1b[C` was swallowed as an unknown
    sequence and the command column simply did not scroll, while
    `SHIFT+arrow` worked because its terminfo entry translates. The table only
    ever covered the two directions something was bound to.
    """
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    assert tui._read_key(_ScriptedScreen(script)) == expected


def test_every_arrow_the_tui_binds_is_resolvable(fake_store, fake_alerts, fake_config):
    """The guard that would have caught the above by construction: a key the
    dispatcher binds but the resolver cannot produce is a key that only works
    on terminals whose terminfo happens to translate it."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    resolvable = set(tui_mod.Tui._ESCAPE_SEQUENCES.values())
    # KEY_SLEFT / KEY_SRIGHT are excluded: no terminal sends them as a bare
    # CSI arrow, and every terminfo that knows shift-arrows translates them.
    plain_arrows = {curses.KEY_UP, curses.KEY_DOWN, curses.KEY_LEFT, curses.KEY_RIGHT}
    bound = set(tui._special_hotkeys()) & plain_arrows

    assert bound <= resolvable, f"bound but unresolvable: {sorted(bound - resolvable)}"


def test_the_view_names_the_process_focus(fake_store, fake_alerts, fake_config, monkeypatch):
    """`--process-focus` reaches the process block's banner through `view`."""
    from glances.filter import GlancesFilterList
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config)
    monkeypatch.setattr(tui_mod.glances_processes, "_filter_focus", GlancesFilterList(), raising=False)
    assert "process_focus" not in tui._build_view(120)
    tui_mod.glances_processes.process_focus = "sshd,.*python.*"
    assert tui._build_view(120)["process_focus"] == ["sshd", ".*python.*"]


@pytest.mark.parametrize(
    ("kwarg", "attr", "value"),
    [("diskio_iops", "diskio_iops", True), ("process_short_name", "process_short_name", False)],
)
def test_cli_flags_seed_their_view_state(kwarg, attr, value, fake_store, fake_alerts, fake_config):
    """`--diskio-iops` and `--process-long-name` start the TUI in that mode."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, **{kwarg: value})
    assert getattr(tui._view, attr) is value


# ------------------------------------------------ startup flags (v4 -2 -3 -5 --light ...)


@pytest.mark.parametrize(
    ("flag", "hidden", "shown"),
    [
        ("disable_left_sidebar", {"network", "diskio", "fs", "sensors"}, {"quicklook", "processlist"}),
        ("disable_quicklook", {"quicklook"}, {"cpu", "network"}),
        ("disable_top", {"quicklook", "cpu", "mem", "load"}, {"network"}),
        ("disable_process", {"processlist", "programlist", "processcount"}, {"cpu"}),
        ("enable_light", {"network", "processlist", "alert", "amps", "containers", "vms"}, {"quicklook", "cpu"}),
    ],
)
def test_a_startup_flag_presses_its_keys_once(flag, hidden, shown, fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, startup_hidden_flags={flag})
    assert hidden <= tui._view.hidden_plugins
    assert not (shown & tui._view.hidden_plugins)


def test_the_key_brings_a_startup_hidden_block_back(fake_store, fake_alerts, fake_config):
    """v4: `-3` then `3` shows quicklook again -- the flag IS the key."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, startup_hidden_flags={"disable_quicklook"})
    tui._handle_key(ord("3"))
    assert "quicklook" not in tui._view.hidden_plugins


def test_every_startup_key_is_a_show_hide_key():
    from glances.outputs.glances_curses import Tui

    for keys in Tui._STARTUP_HIDE_KEYS.values():
        for key in keys:
            assert "hide" in Tui._HOTKEYS[key], key


def test_irix_flag_seeds_the_0_key(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, load_irix=True)
    assert tui._build_view(120)["load_irix"] is True


def test_disable_separator_suppresses_the_rule(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    assert _make_tui(tui_mod, fake_store, fake_alerts, fake_config)._separator_enabled is True
    assert _make_tui(tui_mod, fake_store, fake_alerts, fake_config, disable_separator=True)._separator_enabled is False


def test_disable_bg_flag_or_config(fake_store, fake_alerts, fake_config):
    from glances.outputs import glances_curses as tui_mod

    assert _make_tui(tui_mod, fake_store, fake_alerts, fake_config, disable_bg=True)._disable_bg is True
    assert _make_tui(tui_mod, fake_store, fake_alerts, fake_config)._disable_bg is False
    fake_config.get.side_effect = lambda section, key, default=None: (
        True if (section, key) == ("outputs", "disable_bg") else default
    )
    assert _make_tui(tui_mod, fake_store, fake_alerts, fake_config)._disable_bg is True


def test_style_switches_drop_the_badge_and_the_bold(monkeypatch):
    """`--disable-bg`: a prominent level keeps its colour, not the badge.
    `--disable-bold`: no A_BOLD anywhere, headers included."""
    import curses

    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import Cell, ColorRole

    monkeypatch.setattr(tui_mod, "_COLOR_PAIRS", {ColorRole.CRITICAL: 0x100, ColorRole.HEADER: 0x200})
    monkeypatch.setattr(tui_mod, "_COLOR_PAIRS_REVERSE", {ColorRole.CRITICAL: 0x400})
    badge = Cell(text="x", color=ColorRole.CRITICAL, prominent=True)
    header = Cell(text="CPU", color=ColorRole.HEADER)
    try:
        tui_mod._set_style(bold=True, background=True)
        assert tui_mod._attr_for(badge) & 0x400
        tui_mod._set_style(bold=True, background=False)
        assert not tui_mod._attr_for(badge) & 0x400 and tui_mod._attr_for(badge) & 0x100
        tui_mod._set_style(bold=False, background=True)
        assert not tui_mod._attr_for(header) & curses.A_BOLD
    finally:
        tui_mod._set_style()


def test_stop_after_counts_regular_paints(fake_store, fake_alerts, fake_config):
    """`--stop-after N` (v4): the Nth cadence repaint ends the TUI."""
    from glances.outputs import glances_curses as tui_mod

    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, stop_after=2)
    assert tui._count_regular_paint() is False
    assert tui._count_regular_paint() is True
    assert _make_tui(tui_mod, fake_store, fake_alerts, fake_config)._count_regular_paint() is False


# ------------------------------------------------------- the LLM report (H)


def _llm_tui(monkeypatch, fake_store, fake_alerts, fake_config, request=None, stored=None):
    """A TUI whose `H` calls `request`, over a store holding `stored` as the llm_reporter payload."""
    from glances.outputs import glances_curses as tui_mod

    fake_store.get.side_effect = lambda name, default=None: stored if name == "llm_reporter" else default
    tui = _make_tui(tui_mod, fake_store, fake_alerts, fake_config, request_llm_report=request)
    shown: list[str] = []
    monkeypatch.setattr(tui_mod.Tui, "_popup_info", lambda self, stdscr, message: shown.append(message))
    return tui_mod, tui, shown


_IDLE_REPORT = {
    "state": "idle",
    "report": "Summary: The CPU is busy.\n1. Overall health status: Degraded",
    "status": "degraded",
    "model": "llama3.2",
    "generated_at": "2026-11-20T10:04:05+00:00",
    "age": 25,
    "available_in": 35,
    "error": None,
    "revision": 2,
}


def test_h_is_a_modal_key_listed_in_the_help(monkeypatch, fake_store, fake_alerts, fake_config):
    tui_mod, tui, _ = _llm_tui(monkeypatch, fake_store, fake_alerts, fake_config)
    assert tui._handle_key(ord("H")) == "modal"
    assert tui._pending == "llm_report"
    assert tui_mod.Tui._HOTKEYS["H"]["group"] == "MISCELLANEOUS"
    assert "Request an AI health report" in " ".join(str(row) for row in tui._help_lines())


def test_h_without_the_plugin_says_how_to_enable_it(monkeypatch, fake_store, fake_alerts, fake_config):
    _, tui, shown = _llm_tui(monkeypatch, fake_store, fake_alerts, fake_config)
    tui._handle_key(ord("H"))
    tui._run_pending(MagicMock())
    assert shown and "disable=False in the [llm_reporter]" in shown[0]
    assert not tui._view.show_llm_report


def test_h_requests_a_report_and_opens_the_window(monkeypatch, fake_store, fake_alerts, fake_config):
    asked = []
    answer = {"state": "generating", "model": "llama3.2", "revision": 1}
    _, tui, shown = _llm_tui(
        monkeypatch, fake_store, fake_alerts, fake_config, request=lambda: asked.append(1) or answer
    )
    tui._llm_scroll = 7  # from a previous window
    tui._handle_key(ord("H"))
    tui._run_pending(MagicMock())
    assert asked == [1]
    assert shown == []
    assert tui._view.show_llm_report
    assert tui._llm_scroll == 0
    assert tui._llm_report_state() == answer


def test_the_window_holds_the_keys_until_it_is_closed(monkeypatch, fake_store, fake_alerts, fake_config):
    _, tui, _ = _llm_tui(monkeypatch, fake_store, fake_alerts, fake_config, request=lambda: dict(_IDLE_REPORT))
    for close in (ord("H"), ord("q"), 27):
        tui._handle_key(ord("H"))
        tui._run_pending(MagicMock())
        percpu = tui._view.show_percpu
        assert tui._handle_key(ord("1")) == "ignored"  # no stats key behind the window
        assert tui._view.show_percpu == percpu
        assert tui._handle_key(curses.KEY_DOWN) == "repaint"
        assert tui._handle_key(curses.KEY_NPAGE) == "repaint"
        assert tui._llm_scroll == 11
        assert tui._handle_key(curses.KEY_HOME) == "repaint"
        assert tui._llm_scroll == 0
        assert tui._handle_key(curses.KEY_UP) == "repaint"
        assert tui._llm_scroll == 0
        # `q` and ESC close the window; they do not quit Glances.
        assert tui._handle_key(close) == "repaint"
        assert not tui._view.show_llm_report


@pytest.mark.parametrize(
    "stored_revision, shown",
    [(None, "answer"), (1, "answer"), (2, "stored"), (3, "stored")],
)
def test_the_window_shows_the_newer_of_the_answer_and_the_store(
    monkeypatch, fake_store, fake_alerts, fake_config, stored_revision, shown
):
    """The store lags a request by up to a refresh; on a tie, its copy is the live one."""
    answer = {"state": "generating", "revision": 2}
    stored = None if stored_revision is None else {"state": "idle", "revision": stored_revision}
    _, tui, _ = _llm_tui(monkeypatch, fake_store, fake_alerts, fake_config, request=lambda: answer, stored=stored)
    tui._handle_key(ord("H"))
    tui._run_pending(MagicMock())
    assert tui._llm_report_state() is (answer if shown == "answer" else stored)


def _local_hms(iso: str) -> str:
    from datetime import datetime

    return datetime.fromisoformat(iso).astimezone().strftime("%H:%M:%S")


def test_llm_report_lines_while_starting_or_generating_hide_the_previous_report():
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import ColorRole

    starting = {**_IDLE_REPORT, "state": "starting"}
    generating = {**_IDLE_REPORT, "state": "generating"}
    assert tui_mod.llm_report_lines(starting) == [("Waiting for the end of Glances' startup…", ColorRole.HEADER)]
    assert tui_mod.llm_report_lines(generating) == [("Generating the report with llama3.2…", ColorRole.HEADER)]
    assert tui_mod.llm_report_lines({**generating, "model": None}, unicode_ok=False) == [
        ("Generating the report...", ColorRole.HEADER)
    ]


def test_llm_report_lines_give_the_report_its_time_age_and_model(monkeypatch):
    from datetime import datetime

    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import ColorRole

    today = datetime.now().astimezone().replace(microsecond=0).isoformat()
    lines = tui_mod.llm_report_lines({**_IDLE_REPORT, "generated_at": today})
    assert lines == [
        (f"Generated at {_local_hms(today)}, 25 s ago, by llama3.2", ColorRole.HEADER),
        ("A new report can be requested in 35 s.", ColorRole.DEFAULT),
        ("", ColorRole.DEFAULT),
        ("Summary: The CPU is busy.", ColorRole.DEFAULT),
        ("1. Overall health status: Degraded", ColorRole.DEFAULT),
    ]
    # Another day: its date too.
    past = "2026-01-02T10:04:05+00:00"
    other_day = tui_mod.llm_report_lines({**_IDLE_REPORT, "generated_at": past, "available_in": 0})
    stamp = datetime.fromisoformat(past).astimezone().strftime("%Y-%m-%d %H:%M")
    assert other_day[0] == (f"Generated at {stamp}, 25 s ago, by llama3.2", ColorRole.HEADER)
    assert other_day[1] == ("", ColorRole.DEFAULT)  # no cooldown line at 0


def test_llm_report_lines_put_the_error_first_and_keep_the_previous_report():
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import ColorRole

    failed = {**_IDLE_REPORT, "error": "The LLM call failed: see the Glances log.", "age": 7200}
    lines = tui_mod.llm_report_lines(failed)
    assert lines[0] == ("The LLM call failed: see the Glances log.", ColorRole.WARNING)
    assert lines[1][0].endswith(", 2 h ago, by llama3.2")
    assert ("Summary: The CPU is busy.", ColorRole.DEFAULT) in lines
    never = {**_IDLE_REPORT, "report": None, "generated_at": None, "age": None, "error": "The LLM reporter is off."}
    assert tui_mod.llm_report_lines(never) == [
        ("The LLM reporter is off.", ColorRole.WARNING),
        ("A new report can be requested in 35 s.", ColorRole.DEFAULT),
    ]


@pytest.mark.parametrize("state", [None, {"state": "idle", "report": None, "available_in": 0, "revision": 0}])
def test_llm_report_lines_without_any_report(state):
    from glances.outputs import glances_curses as tui_mod
    from glances.outputs.curses_renderer import ColorRole

    assert tui_mod.llm_report_lines(state) == [("No report yet.", ColorRole.DEFAULT)]


@pytest.mark.parametrize(
    "seconds, text", [(0, "0 s"), (59, "59 s"), (60, "1 min"), (3599, "59 min"), (7200, "2 h"), (3 * 86400, "3 d")]
)
def test_llm_age_is_given_in_its_largest_unit(seconds, text):
    from glances.outputs import glances_curses as tui_mod

    assert tui_mod._llm_age(seconds) == text


def _painted(win) -> str:
    return " ".join(str(call) for call in win.addstr.call_args_list + win.addnstr.call_args_list)


def test_the_window_is_a_box_over_the_stats(monkeypatch, fake_store, fake_alerts, fake_config):
    _, tui, _ = _llm_tui(monkeypatch, fake_store, fake_alerts, fake_config, stored=dict(_IDLE_REPORT))
    stdscr = MagicMock()
    stdscr.getmaxyx.return_value = (30, 120)
    tui._paint_llm_report(stdscr)
    # Heading, cooldown, blank, two report lines: as tall as its text plus the border, 100 wide.
    stdscr.derwin.assert_called_once_with(7, 100, 11, 10)
    win = stdscr.derwin.return_value
    win.erase.assert_called_once()
    win.border.assert_called_once()
    text = _painted(win)
    assert "AI report · H/q/Esc to close" in text
    assert "A new report can be requested in 35 s." in text
    assert "Summary: The CPU is busy." in text
    assert "to scroll" not in text  # no scroll footer: it all fits


def test_the_window_wraps_and_scrolls_a_long_report(monkeypatch, fake_store, fake_alerts, fake_config):
    report = "\n".join(f"Line {i} " + "word " * 30 for i in range(20))  # 20 lines, each wider than the box
    stored = {**_IDLE_REPORT, "report": report, "available_in": 0}
    _, tui, _ = _llm_tui(monkeypatch, fake_store, fake_alerts, fake_config, stored=stored)
    stdscr = MagicMock()
    stdscr.getmaxyx.return_value = (24, 80)
    tui._llm_scroll = 1000  # clamped to the end
    tui._paint_llm_report(stdscr)
    height, width = stdscr.derwin.call_args.args[:2]
    assert (height, width) == (22, 76)
    win = stdscr.derwin.return_value
    rows = [call.args for call in win.addstr.call_args_list]
    assert all(len(args[2]) <= width - 4 for args in rows), "every line is wrapped to the box"
    footer = [call.args[2] for call in win.addnstr.call_args_list if "/" in call.args[2] and "↑" in call.args[2]]
    assert footer and footer[0].strip().startswith("↑ ")
    total = int(footer[0].split("/")[1])
    assert tui._llm_scroll == total - (height - 2)
    assert "Line 19" in " ".join(args[2] for args in rows)


def test_the_window_is_not_drawn_on_a_tiny_terminal(monkeypatch, fake_store, fake_alerts, fake_config):
    _, tui, _ = _llm_tui(monkeypatch, fake_store, fake_alerts, fake_config, stored=dict(_IDLE_REPORT))
    stdscr = MagicMock()
    stdscr.getmaxyx.return_value = (24, 33)
    tui._paint_llm_report(stdscr)
    stdscr.derwin.assert_not_called()


def test_the_window_neutralises_the_reports_control_characters(monkeypatch, fake_store, fake_alerts, fake_config):
    stored = {**_IDLE_REPORT, "report": "Summary: \x1b[31mred\x07 alert"}
    _, tui, _ = _llm_tui(monkeypatch, fake_store, fake_alerts, fake_config, stored=stored)
    stdscr = MagicMock()
    stdscr.getmaxyx.return_value = (30, 120)
    tui._paint_llm_report(stdscr)
    text = _painted(stdscr.derwin.return_value)
    assert "\x1b" not in text and "\x07" not in text


def test_repaint_paints_the_window_over_the_stats_frame(monkeypatch, fake_store, fake_alerts, fake_config):
    tui_mod, tui, _ = _llm_tui(monkeypatch, fake_store, fake_alerts, fake_config, stored=dict(_IDLE_REPORT))
    order = []
    monkeypatch.setattr(tui_mod.os, "write", lambda fd, data: None)
    monkeypatch.setattr(tui, "_paint", lambda stdscr, frame: order.append("stats"))
    monkeypatch.setattr(tui, "_paint_llm_report", lambda stdscr: order.append("window"))
    stdscr = MagicMock()
    stdscr.getmaxyx.return_value = (24, 80)
    tui._repaint(stdscr)
    tui._view.show_llm_report = True
    tui._repaint(stdscr)
    assert order == ["stats", "stats", "window"]


def test_prefit_budget_does_not_cap_workloads():
    """The plan never caps vms/containers (spec 4.1): a pre-fit cap would force
    a rebuild every cycle on a host with many containers."""
    from glances.outputs import glances_curses as tui_mod

    budget = tui_mod.Tui._PREFIT_ROW_BUDGET
    assert "vms" not in budget
    assert "containers" not in budget
    for name in ("processlist", "programlist", "alert"):
        assert name in budget


def test_tui_reads_left_menu_from_config_and_toggles_with_hotkey_2(fake_alerts):
    """[outputs] left_menu filters and orders the TUI left column and works with hotkey 2."""
    from glances.outputs import glances_curses as tui_mod

    store = MagicMock()
    store.as_dict.return_value = {
        "network": {"data": [{"interface_name": "eth0", "bytes_recv_rate_per_sec": 0, "bytes_sent_rate_per_sec": 0}]},
        "diskio": {"data": [{"disk_name": "nvme0n1", "read_bytes_rate_per_sec": 0, "write_bytes_rate_per_sec": 0}]},
        "sensors": {"data": [{"label": "cpu_thermal", "value": 45, "unit": "C", "type": "temperature_core"}]},
    }
    cfg = MagicMock()
    cfg.get.side_effect = lambda section, key, default=None: (
        ["sensors", "diskio"] if (section, key) == ("outputs", "left_menu") else default
    )
    registry = [("network", True), ("diskio", True), ("sensors", True)]
    fields = {name: {} for name, _ in registry}

    tui = tui_mod.Tui(
        store=store,
        alerts=fake_alerts,
        config=cfg,
        registry=registry,
        fields_by_plugin=fields,
        refresh_interval=0.01,
    )
    assert [b.name for b in tui._build_frame().left] == ["sensors", "diskio"]

    # Pressing 'n' (omitted from left_menu) must not invert hotkey '2' on the configured sidebar.
    tui._handle_key(ord("n"))
    tui._handle_key(ord("2"))
    assert tui._build_frame().left == []

    # Pressing '2' again restores the configured left sidebar in its configured order.
    tui._handle_key(ord("2"))
    assert [b.name for b in tui._build_frame().left] == ["sensors", "diskio"]


def test_tui_hotkey_2_safe_when_left_menu_has_no_left_plugins(fake_store, fake_alerts):
    """A left_menu naming only non-left or unknown plugins ignores hotkey 2 cleanly."""
    from glances.outputs import glances_curses as tui_mod

    for value in (["cpu"], ["nonexistent"]):
        cfg = MagicMock()
        cfg.get.side_effect = lambda section, key, default=None, v=value: (
            v if (section, key) == ("outputs", "left_menu") else default
        )
        tui = tui_mod.Tui(
            store=fake_store,
            alerts=fake_alerts,
            config=cfg,
            registry=[],
            fields_by_plugin={},
            refresh_interval=0.01,
        )
        assert tui._handle_key(ord("2")) == "ignored"
        assert tui._view.hidden_plugins == set()


def test_tui_hotkey_2_ignores_leading_unknown_or_disabled_left_menu_entries(fake_alerts):
    """Leading unknown or disabled left_menu names must not stall hotkey 2 after -2 + s."""
    from glances.outputs import glances_curses as tui_mod

    store = MagicMock()
    store.as_dict.return_value = {
        "sensors": {"data": [{"label": "cpu_thermal", "value": 45, "unit": "C", "type": "temperature_core"}]},
    }
    cfg = MagicMock()
    cfg.get.side_effect = lambda section, key, default=None: (
        ["typo", "wifi", "sensors"] if (section, key) == ("outputs", "left_menu") else default
    )
    # Neither `typo` nor disabled `wifi` is in `registry`.
    registry = [("sensors", True)]
    fields = {"sensors": {}}

    tui = tui_mod.Tui(
        store=store,
        alerts=fake_alerts,
        config=cfg,
        registry=registry,
        fields_by_plugin=fields,
        refresh_interval=0.01,
        startup_hidden_flags={"disable_left_sidebar"},
    )
    assert tui._view.hidden_plugins == {"sensors"}
    assert tui._build_frame().left == []

    # Unhide sensors via 's', then pressing '2' once must hide sensors immediately.
    tui._handle_key(ord("s"))
    assert [b.name for b in tui._build_frame().left] == ["sensors"]
    assert tui._handle_key(ord("2")) == "changed"
    assert tui._build_frame().left == []
