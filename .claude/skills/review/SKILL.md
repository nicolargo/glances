---
name: review
description: "Review code changes against project guidelines"
---

# Skill: Review Code Changes

Review the current changes (staged or unstaged) against Glances project
guidelines.

## Instructions

1. Get the diff to review:
   - If the user provides a PR number, fetch it with `gh pr diff <number>`
   - Otherwise, use `git diff` (unstaged) and `git diff --cached` (staged)
   - If a branch is specified, use `git diff <base>...<branch>`

1. Check each item on this checklist:

### Correctness

- [ ] No dead code introduced (unused functions, imports, variables)
- [ ] Exception handling wraps the right operation (e.g., `open()` not `read()`
      for Snap confinement)
- [ ] No silent exception swallowing (`except: pass` or bare `except`)
- [ ] No O(n²) patterns where O(n) is possible (linear search in a loop → use
      dict/set)
- [ ] No `list.pop(0)` for queues → suggest `collections.deque(maxlen=N)`

### Security

- [ ] No credentials/secrets exposed in plain text
- [ ] Security-sensitive change checked against
      `.claude/skills/v5-security/SKILL.md`
- [ ] No new endpoints without considering auth implications
- [ ] Sensitive config keys filtered from API responses
- [ ] No command injection, XSS, or SQL injection vectors

### Compatibility

- [ ] Default behaviour unchanged (or breaking change explicitly documented)
- [ ] Cross-platform considerations (Linux/macOS/Windows)
- [ ] Configuration keys documented in `conf/glances.conf`
- [ ] PR targets the right branch: `develop` for Glances v5, `support/glancesv4`
      for a v4 bugfix or security fix

### Style

- [ ] Code passes `make pre-commit` (supersedes `make format && make lint`)
- [ ] No unnecessary comments, docstrings, or type annotations on unchanged code
- [ ] Plugin/export conventions followed (class naming, auto-discovery,
      fields_description)
- [ ] A WebUI source change ships the rebuilt bundle (`make webui`); no bundle
      change without a source change
- [ ] New behaviour covered by pytest tests; `NEWS.rst` entry for a user-visible
      change

### Reporting

Report findings grouped by severity:

- **Blocking** — must fix before merge
- **Suggestion** — improvement, not required
- **Nit** — style/cosmetic, optional

Use the tone from CLAUDE.md: acknowledge quality, label problems as "blocking
concern", invite collaboration.
