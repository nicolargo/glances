---
name: test
description: "Run the appropriate test suite based on changed files. Use when verifying a change."
metadata:
  author: Nicolas Hennion
  tags: [testing, pytest]
---

# Skill: Run Tests

## Purpose

Run the appropriate Glances test suite based on the current changes or user
request.

## Prerequisites

- The dev virtualenv `.venv-uv/` (`make venv-dev`).
- Node.js for `make test-js`; Playwright's Chromium (installed by
  `make venv-dev`) for the browser tests; Docker for `make test-exports`.

## Instructions

1. First, check which files have been modified using `git diff --name-only`
   (staged + unstaged).
1. Determine which test suite(s) to run based on the changed files:
   - Changes in `glances/plugins/` → `make test-plugins` and/or specific
     `pytest tests/test_plugin_<name>.py`
   - Changes in `glances/webserver.py` or `glances/routes.py` →
     `make test-restful`
   - Changes in `glances/outputs/glances_mcp.py` or
     `glances/outputs/mcp_adapter.py` → `pytest tests/test_mcp_adapter.py` (and
     `tests/test_webserver.py -k mcp` for the mount)
   - Changes in `glances/plugins/llm_reporter/` →
     `pytest tests/test_plugin_llm_reporter.py`
   - Changes in `glances/history.py` → `pytest tests/test_history.py`;
     `glances/theme.py` → `pytest tests/test_theme.py`
   - Changes in `glances/config.py` → `pytest tests/test_config.py`;
     `glances/actions/` or `glances/alerts.py` →
     `pytest tests/test_action_*.py tests/test_alerts.py`
   - Changes in `glances/outputs/static/` → `make test-js` and `make test-webui`
   - Changes in `glances/exports/` → `pytest tests/test_export_*.py`;
     `make test-exports` for the integration scripts (requires Docker)
   - Changes in `glances/client.py` → `pytest tests/test_client.py`
   - Changes in core files (`glances/*.py`) → the matching
     `tests/test_<module>.py`, then `make test`
   - If unsure or broad changes → `make test` (runs all tests)
1. If the user specifies a test target (e.g., "run core tests"), use that
   directly.
1. Run the tests using the Makefile targets.
1. If tests fail, analyze the output and suggest fixes.

## Available test commands

```bash
make test              # All tests
make test-core         # Core unit tests
make test-plugins      # Plugin tests
make test-api          # Python API (glances/api.py) tests
make test-restful      # REST API tests (routes + webserver)
make test-webui        # WebUI tests (browser tests need Playwright + Chromium)
make test-js           # WebUI JavaScript unit tests (Node.js)
make test-exports      # All export integration tests (needs Docker)
make memory-leak       # Memory leak profiling

# Single test file or specific test:
.venv-uv/bin/uv run pytest tests/test_core.py
.venv-uv/bin/uv run pytest tests/test_core.py::test_subsample_returns_requested_number_of_points
```

## Limitations

- The mapping above is a shortcut: only `make test` shows that nothing else
  broke.
- Tests specific to Linux (curses TUI, `/proc`) are skipped on other systems.

## Troubleshooting

- **A test fails only in the full run**: run it alone before diagnosing; some
  tests depend on timing.
- **Browser tests fail to start**: Chromium is missing — run `make venv-dev`.
