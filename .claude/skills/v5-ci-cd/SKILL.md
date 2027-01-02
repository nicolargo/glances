---
name: v5-ci-cd
description: "Glances v5 CI/CD pipelines and branch model. Use when changing workflows, releases or branches."
metadata:
  author: Nicolas Hennion
  tags: [ci-cd, github-actions, release]
---

# Skill: Glances v5 — CI/CD and branch model

## Purpose

Use this skill when working on GitHub Actions, branch strategy, release tagging,
or any infrastructure that affects how `develop` (Glances v5) and
`support/glancesv4` (Glances v4) are built, tested, and released.

## Prerequisites

- Maintainer rights to tag a release; nothing special to edit a workflow.
- The dev virtualenv `.venv-uv/` (`make venv-dev`) for `make pre-commit`, which
  validates the workflow files.

## Branch model (architecture §10)

```text
master             ──── v5.0.0 (2026-12-05) → v5.0.0.1 ──────► tagged stable releases
support/glancesv4  ──────────────────────────────────────────► v4 maintenance (4.5.x)
develop            ──── 5.0.1_dev1 ──────────────────────────► v5 development
```

Glances v5.0.0 shipped on 2026-12-05 (`develop` merged into `master`, tagged on
`master`). The `v5.0.0.1` hotfix was committed and tagged on `master` directly;
such a fix must also reach `develop` (merge or cherry-pick) or the next release
regresses.

- **`master`** — Purpose: Tagged stable releases only — never merge directly
- **`develop`** — Purpose: Glances v5 development — PR target: **v5 PRs**
- **`support/glancesv4`** — Purpose: Glances v4 maintenance: 4.5.x bugfixes and
  security fixes only — PR target: v4 PRs

**Cutover (maintainer, 2026-10-10):** the former `develop` (v4) was branched to
`support/glancesv4`, then `develop-v5` was merged into `develop` and deleted.
The weekly `develop → develop-v5` merge job was deleted with it.

## PR routing rule

| Type of change                                      | Target branch       |
| --------------------------------------------------- | ------------------- |
| v5 work (feature, bugfix, plugin, exporter, action) | `develop`           |
| v5 security fix                                     | `develop`           |
| Documentation change for v5                         | `develop`           |
| v4 bugfix (4.5.x)                                   | `support/glancesv4` |
| v4 security fix                                     | `support/glancesv4` |
| Documentation change for v4                         | `support/glancesv4` |

Nothing propagates automatically between the two branches. A fix that applies to
both v4 and v5 is two PRs, one per branch, each written against that branch's
code.

## Release tagging

- **Pre-release (beta / rc)** — Tag format: `v5.1.0b1`, `v5.1.0rc1`, … — Source
  branch: `develop` — PyPI: Yes — PyPI pre-release
- **Final** — Tag format: `v5.x.y` — Source branch: `master` (after merging
  `develop`) — PyPI: Yes
- **v5 hotfix** — Tag format: `v5.0.0.1`-style — Source branch: `master`, then
  back to `develop` — PyPI: Yes
- **v4 security / bugfix** — Tag format: `v4.5.x` — Source branch:
  `support/glancesv4` — PyPI: Yes

Bump `glances/__init__.py::__version__`, `snap/snapcraft.yaml` (`version`, and
`source-branch: master` for a stable build, `develop` for `build00`) and
`NEWS.rst` for every release.

`build.yml` publishes to PyPI on any tag (a pre-release tag such as `v5.0.0b1`
publishes a PyPI pre-release) and to TestPyPI on every push to `develop`. A
pre-release tag (`a`, `b` or `rc` suffix) never moves the Docker `latest` /
`latest-full` tags.

## GitHub Actions guards — known pitfalls

### `build_docker.yml` — empty matrix is a silent failure

The `build_docker` job of `ci.yml` combines branch exclusion **and** event type
(and `build_docker.yml` skips its build job when the tag list is `[]`). A
dynamic matrix with zero entries fails silently without this guard:

```yaml
if: >
  github.event_name != 'pull_request' && (github.ref == 'refs/heads/develop' ||
  startsWith(github.ref, 'refs/tags/'))
```

The `master` branch does not trigger a Docker build. Without the condition
above, an empty matrix evaluates to "no job ran" and CI reports green — which is
**wrong**. Always combine exclusion conditions with `&&` rather than cascading
them.

### General workflow rules

- **Be explicit about the trigger branch and event type** in the `if:` clause.
- **Guard-clause every job that depends on a dynamic matrix** — an empty matrix
  is a failure, not a no-op.
- **Combine exclusion conditions with `&&`**, not in cascade.

## Test execution

One suite: `tests/test_*.py` (pytest, `pytest-asyncio` auto mode — see
`pyproject.toml` `[tool.pytest.ini_options]`), plus the WebUI JavaScript tests
`tests/js/*.mjs` (`make test-js`, run by `tests/test_webui_js.py`).
`.github/workflows/test.yml` runs:

- **Linux** — the whole suite (`python -m pytest tests/`) on every supported
  Python, including the JavaScript tests and the WebUI browser tests
  (`tests/test_webui_browser*.py`, Playwright + Chromium);
- **Windows, macOS, FreeBSD** — the whole suite; the tests specific to Linux
  (curses TUI, `/proc`) are skipped there.

`tests/test_imports.py` fails when any code or test imports a `glances` module
that does not exist (the deleted v4 modules included).

A v5 release is not valid if any migrated v4 test fails or has been silently
dropped (architecture §9).

## Linting and formatting

```bash
make pre-commit  # every pre-commit hook (ruff, gitleaks, shellcheck, …)
make lint        # ruff check
make format      # ruff format
```

`make pre-commit` must be green before merge (it supersedes
`make lint && make format`; hooks in `.pre-commit-config.yaml`). CI runs
`ruff check` in `test.yml` (`source-code-checks`).

## Container builds

- **`build_docker.yml`** — Trigger: `develop` push (`dev` image) or tag —
  Output: Docker images (Glances v5) on Docker Hub / GHCR; a pre-release tag
  never moves `latest`
- **`build.yml`** — Trigger: Pushes to `develop` / `master` and tags — Output:
  Wheels and source dist; PyPI on tags, TestPyPI on `develop`
- **`webui.yml`** — Trigger: `develop` push — Output: Rebuilds the Vue.js bundle
  and **fails** if the committed `public/glances.js` / `public/browser.js`
  differ (it never pushes, audit S-8)

Refer to `.claude/docs/commands.md` for the canonical list of `make` targets and
local development commands.

## Snapcraft (system packaging)

- **Strict confinement** blocks host file access at the `open()` stage, not at
  `read()`. Wrap `open()` calls in `try/except`, not just the body of the `with`
  block (project CLAUDE.md, Snap section).
- Prefer auto-approved plugs to avoid manual store review.

## Dependencies

- Python deps are locked in `uv.lock`; the `*requirements.txt` files are
  exported from it with hashes (`--require-hashes`). Regenerate with the
  `make requirements*` targets, never by hand.
- `deps_update.yml` (weekly, Monday 04:00 UTC) upgrades `uv.lock`, the
  requirements files, the npm deps and the WebUI bundle, runs the tests and
  opens one PR against `develop` — it never pushes to `develop`.
- `cyber.yml` runs Trivy and `pip-audit` on the pinned requirements.
- uv keeps **one universal lock**: a pin required by a dev-group tool leaks into
  the runtime requirement files (2026-12: semgrep pinned a vulnerable `mcp`, PR
  #3957). Run such tools with `uv tool run` instead of adding them to the dev
  group.

## Limitations

- **Helm chart for v5** — none ships in this repository yet.

## Troubleshooting

- **`webui.yml` is red on `develop`**: the committed bundle is stale — run
  `make webui` and commit the result.
- **CI is green but no image was published**: empty matrix, see above.

## Module path

This skill is documentation-only. Workflows live in:

```text
.github/workflows/ci.yml                 # Entry: PRs, develop/master, v* tags
.github/workflows/deps_update.yml        # Weekly dependency refresh PR
.github/workflows/build_docker.yml       # Docker — empty-matrix guard above
.github/workflows/build.yml              # Wheels / sdist, PyPI + TestPyPI
.github/workflows/test.yml               # Test matrix (Linux, Windows, macOS, FreeBSD)
.github/workflows/quality.yml            # Code quality
.github/workflows/webui.yml              # WebUI bundle
.github/workflows/cyber.yml              # Trivy + pip-audit
.github/workflows/inactive_issues.yml    # Daily: label inactive issues
.github/workflows/needs_contributor.yml  # Comment on the "needs contributor" label
```
