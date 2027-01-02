---
name: lint
description: "Format and lint the codebase with Ruff. Use when cleaning up code before a commit."
metadata:
  author: Nicolas Hennion
  tags: [lint, ruff]
---

# Skill: Lint and Format

## Purpose

Run code formatting and linting on the Glances codebase.

## Prerequisites

- The dev virtualenv `.venv-uv/` (`make venv-dev`).

## Instructions

1. Run formatting first, then linting:
   ```bash
   make format && make lint
   ```
2. If there are remaining issues that `--fix` could not resolve, list them and suggest manual fixes.
3. Optionally, if the user asks for a full check, run all pre-commit hooks:
   ```bash
   make pre-commit
   ```

## Tools used

- **Ruff** for both formatting and linting (configured in `pyproject.toml`)
- **Pre-commit hooks** include: ruff, gitleaks (secret detection), shellcheck,
  and others

## Notes

- Never change ruff configuration without explicit approval — linting rules are
  shared across all contributors.

## Limitations

- Ruff covers Python only. The other checks (gitleaks, shellcheck, workflow
  validation) run with `make pre-commit`.

## Troubleshooting

- **`make lint` still reports errors**: `--fix` only applies safe fixes; correct
  the rest by hand.
- **`make pre-commit` fails but the files look fixed**: the hooks modified them;
  review, stage and run it again.
