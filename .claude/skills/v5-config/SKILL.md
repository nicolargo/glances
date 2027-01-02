---
name: v5-config
description: "Glances v5 configuration through GlancesConfig. Use when reading or adding configuration options."
metadata:
  author: Nicolas Hennion
  tags: [configuration]
---

# Skill: Glances v5 — Configuration (`GlancesConfig`)

## Purpose

Use the configuration loader (`glances.config.GlancesConfig`) for any code that
reads `glances.conf`.

## Prerequisites

- The dev virtualenv `.venv-uv/` (`make venv-dev`) to run the tests.

## Loading model — one config file, then env vars

v5 reads **exactly one** `glances.conf` (same model as v4, first existing file
wins — there is no cross-file merging):

1. `GlancesConfig.DEFAULTS` (class attribute) — Hardcoded baseline.
1. **One** file: `-C <path>` if given, otherwise the first existing of
   `$XDG_CONFIG_HOME/glances/glances.conf` (or `~/.config/glances/glances.conf`)
   then `/etc/glances/glances.conf` — A missing `-C` path, or a chosen file that
   cannot be read or parsed, raises `ConfigFileError` (fail closed). As root, a
   user file not owned by root or writable by others is ignored with a WARNING
   (`trusted_by_root()`).
1. `GLANCES_<SECTION>__<KEY>=value` env vars — **Highest priority.**
   Container/Kubernetes overlay.

`config.loaded_sources` lists the (at most one) file actually read. Keys keep
the case they are written with; a lookup with no exact match falls back to a
case-insensitive one.

### Environment variable rules

- Prefix: `GLANCES_`
- Separator: **double underscore `__`** between section and key
- **Section names contain no underscores** by convention (`serverlist`, not
  `server_list`). Keys may contain any number of underscores.
- Section and key are lowercased before lookup.
- An env var without `__` is silently ignored.

Examples:

```bash
GLANCES_GLOBAL__REFRESH=5
GLANCES_MEM__CRITICAL_ACTION="echo critical"
GLANCES_OUTPUTS__API_DOC=false
```

## Typed accessor

The type is inferred from the `default` argument — you never pass a type
explicitly.

```python
config = GlancesConfig()

refresh: int = config.get("global", "refresh", 2)
api_doc: bool = config.get("outputs", "api_doc", True)
hosts: list = config.get("outputs", "webui_allowed_hosts", [])
host: str = config.get("influxdb", "host", "localhost")
ratio: float = config.get("foo", "ratio", 1.0)
```

Supported types: `str`, `int`, `float`, `bool`, `list[str]`. `dict` is not
supported — complex structures belong in dedicated config sections.

### Bool parsing

Accepted truthy values (case-insensitive): `1`, `true`, `yes`, `on`. Accepted
falsy values: `0`, `false`, `no`, `off`. Anything else raises `ValueError`.

### List parsing

Comma-separated, whitespace-stripped, empty entries dropped:

```ini
[outputs]
webui_allowed_hosts = localhost, 127.0.0.1, ::1
```

→ `["localhost", "127.0.0.1", "::1"]`

### v4 compatibility alias

`get_value(section, option, default)` is preserved as a thin alias for `get()`,
and `get_bool_value(section, option, default=True)` mirrors v4's boolean
accessor, so code ported from v4 does not need to be rewritten on this front.

## Secret redaction — `as_dict_secure()`

Used by the REST API — CVE-2026-32609. `/api/5/config` serves `as_dict_secure()`
when `[outputs] password` is set, and only `as_dict_public()` (the
`PUBLIC_OPTIONS` keys) otherwise; `/api/5/args` reuses `_secure_value()`.
`as_dict_secure()` returns the same shape as `as_dict()` but replaces values of
secret-like options with `"***"`.

A key is considered secret if it contains (case-insensitive substring match) any
of `GlancesConfig.SECRET_KEYS`:

```text
password, passphrase, token, api_key, secret,
ssl_key, ssl_cert,
snmp_community, snmp_user, snmp_authkey, snmp_privkey,
username, uri
```

or is exactly (case-insensitive) one of `SECRET_KEYS_EXACT` — `user`, `login` —
so that the `user_careful` / `user_warning` thresholds stay visible. Values are
also scrubbed: URL userinfo (`scheme://user:pass@host`) is redacted in every
string value (CVE-2026-68520). The `[passwords]` section (`BLOCKED_SECTIONS`) is
left out entirely.

The match is intentionally permissive — over-redact rather than under-redact.

```python
config.as_dict()  # {"influxdb": {"password": "secret123"}}
config.as_dict_secure()  # {"influxdb": {"password": "***"}}
```

## Hot-reload

`reload()` re-runs the file resolution and the env overlay. It is a public hook
only — there is no automatic polling.

```python
config = GlancesConfig(cli_config_path="/path/to/conf")
# ... user edits the file ...
config.reload()  # picks up the changes
```

Automatic hot reload (mtime polling for safe-to-reload keys) is not implemented
in v5.0; credentials and `refresh_time` would need a restart anyway.

## Adding a new default key

Add it to `GlancesConfig.DEFAULTS`, or pass it as `default=` to `get()`, in the
same PR that introduces code reading the key, and document it (commented out) in
`conf/glances.conf`. Two rules:

1. **Every key read by the codebase must have a default** — either in
   `DEFAULTS`, or passed explicitly via `default=` to `get()`. Never rely on the
   value being present in some external config file.
1. **No silent type drift.** If a key starts as `int`, all callers must pass an
   `int` default. Mixing types across call sites breaks the type inference
   contract.

## Testing

Test stack: `pytest` + `pytest-asyncio` (`asyncio_mode = "auto"`) +
`unittest.mock` (architecture decision §9). Style: pytest-native top-level
functions with fixtures and `assert` statements — no `unittest.TestCase`.

The test file `tests/test_config.py` provides an `env` fixture that isolates
each test in its own `tmp_path` and patches:

- `os.environ` (cleared via `monkeypatch.delenv`)
- `XDG_CONFIG_HOME` (pointed at the tmp dir)
- `HOME` (pointed at the tmp dir)
- `GlancesConfig.SYSTEM_CONFIG_PATH` (pointed at the tmp dir)

Reuse this fixture for any test that needs a controlled config environment.

## Limitations

- No cross-file merging, no `dict` type, no automatic hot reload.
- An env var cannot target a section whose name contains `__`.

## Troubleshooting

- **`ConfigFileError`**: the `-C` file does not exist, or the chosen file cannot
  be read or parsed. Glances stops rather than run without `password`.
- **A user file is ignored as root**: it must be owned by root and not writable
  by others.
- **An env var has no effect**: the separator is a double underscore.
- **`Cannot interpret … as boolean`**: see Bool parsing for the accepted values.

## Module path

```text
glances/config.py        # implementation
tests/test_config.py     # unit tests (pytest-native)
```
