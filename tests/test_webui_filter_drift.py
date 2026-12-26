#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Glances v5: a process filter selects the same processes in both surfaces.

The terminal applies `GlancesFilter` (glances/filter.py); the browser keeps a
copy in js/process_filter.js. The same patterns are run by both here, so they
cannot come to mean different things.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from glances.filter import GlancesFilter

_MODULE = Path(__file__).resolve().parent.parent / "glances" / "outputs" / "static" / "js" / "process_filter.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")

_PROCESSES = [
    {"pid": 1, "name": "systemd", "username": "root", "nice": 0, "cmdline": ["/sbin/init", "splash"]},
    {"pid": 20, "name": "python3", "username": "alice", "nice": 0, "cmdline": ["/usr/bin/python3", "app.py", "-v"]},
    {"pid": 21, "name": "python3", "username": "bob", "nice": -5, "cmdline": ["python3"]},
    {"pid": 30, "name": "a:b", "username": "root2", "nice": 10, "cmdline": ["C:\\Program Files\\a.exe", ""]},
    {"pid": 40, "name": "kworker/0:1", "username": "root", "nice": 0, "cmdline": []},
    # Access denied, and a program: no pid, fields missing.
    {"pid": 50, "name": "hidden", "username": None, "nice": None, "cmdline": None},
    {"name": "bash", "username": "alice", "cmdline": ["-bash"]},
]

_PATTERNS = [
    "python3",
    "python",
    ".*python.*",
    "PYTHON3",
    "/usr/bin/python3",
    "/usr/bin/python3 app.py -v",
    ".*app\\.py",
    "username:root",
    "username:^root",
    "username:root.*",
    "username:(?!root$).*",
    "username:alice|bob",
    "user:root",
    "username:",
    ":root",
    "name:a:b",
    "a:b",
    "kworker/0:1",
    "pid:2.",
    "nice:-5",
    "cmdline:C:\\\\Program Files.*",
    "cmdline:\\/usr\\/bin.*",
    ".*",
    "",
    # Invalid in both.
    "(",
    "*python",
    "a)(b",
    "username:[",
]


def _python_selection(pattern: str) -> list[int] | None:
    """The indexes of the selected processes, None when the pattern is rejected."""
    process_filter = GlancesFilter()
    # A blank prompt is no filter (`Tui._edit_filter`).
    process_filter.filter = pattern or None
    if process_filter.filter is None:
        return None if pattern else list(range(len(_PROCESSES)))
    return [i for i, process in enumerate(_PROCESSES) if process_filter.is_filtered(process)]


def _js_selections() -> list[list[int] | None]:
    script = f"""
    import('{_MODULE.as_uri()}').then((m) => {{
        const processes = {json.dumps(_PROCESSES)};
        const select = (pattern) => {{
            let filter;
            try {{ filter = m.parseFilter(pattern); }} catch {{ return null; }}
            return [...processes.keys()].filter((i) => !filter || m.matchesFilter(filter, processes[i]));
        }};
        process.stdout.write(JSON.stringify({json.dumps(_PATTERNS)}.map(select)));
    }});
    """
    result = subprocess.run(
        ["node", "--no-warnings", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_every_pattern_selects_the_same_processes_in_both_surfaces():
    js = dict(zip(_PATTERNS, _js_selections()))
    assert js == {pattern: _python_selection(pattern) for pattern in _PATTERNS}


def test_the_cases_are_not_vacuous():
    """Guard: most patterns select some processes, and not all of them."""
    selections = [_python_selection(pattern) for pattern in _PATTERNS]
    assert sum(1 for s in selections if s and len(s) < len(_PROCESSES)) >= 12
    assert selections.count(None) == 4
