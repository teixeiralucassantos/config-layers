# config-layers

Layered configuration — defaults, files, `.env`, environment, command line —
that validates every value and remembers which layer set it.

## Problem

Configuration arrives from five places and the bugs are always the same:

- `DEBUG=false` turns debugging **on**, because the string `"false"` is truthy.
- A timeout of `"30"` is 30 seconds in one module and 30 milliseconds in
  another.
- `MAX_UPLOAD=10MB` crashes on `int()`, or worse, silently becomes `10`.
- A typo in `APP_PRT` is ignored and the default is used, silently.
- A required setting is missing and the failure surfaces three screens later.
- A password ends up in a log because something printed the config.
- A setting is wrong in production and nobody can say **which layer set it**.

## What it provides

- **Typed settings** — string, integer, float, boolean, duration, size, list,
  path — each with a default, bounds, choices, help text and an optional
  custom validator.
- **Five source types** with explicit priorities, so the precedence is data
  rather than the order you happened to register them in.
- **Provenance**: every value knows which layer set it and what it beat.
- **Secrets that stay out of dumps, diffs and explanations.**
- **All problems at once** — three bad settings produce three messages, not a
  sequence of three deployments.
- **Unknown keys rejected, with a suggestion**, because a key the schema does
  not know is almost always a typo in the one that matters.

## Install

```bash
pip install -e ".[dev]"
```

Requires Python 3.10+. No runtime dependencies.

## Usage

Declare what exists:

```python
from config_layers import Kind, Schema, Setting

schema = Schema.of(
    Setting("port", Kind.INTEGER, default=8080, minimum=1, maximum=65535,
            help="the port to bind"),
    Setting("db.host", default="localhost"),
    Setting("db.timeout", Kind.DURATION, default="30s"),
    Setting("log.level", default="info", choices=("debug", "info", "warn", "error")),
    Setting("max.upload", Kind.SIZE, default="10MB"),
    Setting("debug", Kind.BOOLEAN, default=False),
    Setting("api.token", default="", secret=True),
    Setting("database.url"),                     # no default: required
)
```

Then stack the layers:

```python
from config_layers import *

config = ConfigLoader(schema, [
    Defaults(schema),                                        # priority 10
    JsonFile("config.json"),                                 #          30
    EnvFile(".env", prefix="APP_", schema=schema),           #          40
    Environment(schema, prefix="APP_"),                      #          50
    CommandLine(sys.argv[1:], schema=schema),                #          60
]).load()
```

```
api.token   <redacted>      [envfile]
db.host     'db.prod'       [environment]
db.timeout  45.0            [json]
debug       True            [cli]
log.level   'warn'          [json]
max.upload  50000000        [envfile]
port        7000            [cli]
```

Durations are seconds, sizes are bytes, booleans are booleans, and every line
says where it came from.

### Reading values

```python
config["db.host"]      # 'db.prod'
config.db_host         # same, as an attribute
config.get("missing", "fallback")
config.as_dict(nested=True)       # {'db': {'host': 'db.prod', ...}}
```

### Which layer set this?

The first question asked when a setting is wrong in production:

```python
print(config.explain("port"))
```

```
port = 7000  (from cli)
  overrode 8080 from defaults
  overrode 9000 from json
```

```python
config.source_of("port")      # 'cli'
config.from_source("json")    # ['db.timeout', 'log.level']
config.overridden()           # every setting more than one layer supplied
```

### Secrets

```python
config["api.token"]                   # 's3cr3t#withhash'  — the app needs it
config.dump()                         # api.token  <redacted>
config.as_dict()["api.token"]         # '<redacted>'
config.explain("api.token")           # redacted
staging.diff(production)["api.token"] # ('<redacted>', '<redacted>')
```

Redaction is for display; the value itself stays readable, because the
application needs it. `as_dict(redact=False)` is the deliberate opt-out.

### Every problem at once

```python
load(schema, DictSource({"port": 99999, "log.level": "verbose",
                         "debug": "talvez", "prot": 1}))
```

```
ValidationError: 4 configuration problem(s):
  unknown setting 'prot' from dict; did you mean 'port'?
  port: 99999 is above the maximum 65535
  log.level: 'verbose' is not one of ['debug', 'info', 'warn', 'error']
  debug: from dict: 'talvez' is not a boolean; use one of ['0', '1', 'f', ...]
```

Four problems, one run. Each names the offending source, and the typo gets a
suggestion.

### Comparing environments

```python
for name, (staging_value, production_value) in staging.diff(production).items():
    print(f"{name}: {staging_value} -> {production_value}")
```

## Decisions worth knowing

**`"false"` is `False`.** Only the listed spellings parse; anything ambiguous
raises. Python's own truthiness is how a disabled feature gets enabled.

**`None` is a value; `MISSING` is its absence.** A setting defaulting to `None`
is optional; one with no default is required. Collapsing the two makes
"required" impossible to express.

**`1KB` is 1000 bytes and `1KiB` is 1024.** Conflating them is how disk budgets
drift.

**A fractional integer is refused.** `parse_int("2.5")` raises rather than
truncating, because a timeout silently becoming 2 is worse than a failure.
`"5.0"` is accepted, since nothing is lost.

**An invalid default fails at declaration**, not on the first deployment that
reads it.

**`.env` is parsed, never executed.** A `.env` that can run shell commands is a
configuration file that can own the machine. Quotes are stripped before a
trailing comment is removed, so a password containing `#` survives.

**The environment is matched against the schema**, so a stray `PATH` or `HOME`
is not read as configuration — and `unknown_variables()` surfaces a prefixed
near-miss.

**Priority is a number on the source**, so registration order does not matter
and a custom source can slot anywhere in the stack.

## Sources

| Source | Priority | Reads |
| ------ | -------: | ----- |
| `Defaults` | 10 | The schema's own defaults |
| `DictSource` | 20 | Values passed directly — for tests and embedding |
| `JsonFile` | 30 | A JSON file, nested keys flattened to dotted names |
| `EnvFile` | 40 | A `.env` file, `KEY=value`, mapped to setting names |
| `Environment` | 50 | Process environment, matched against the schema |
| `CommandLine` | 60 | `--name value`, `--name=value`, `--flag`, `--no-flag` |

Subclass `Source`, set a `priority` and a `name`, implement `load()`, and it
joins the stack.

## Architecture

| Module       | Responsibility                                                  |
| ------------ | --------------------------------------------------------------- |
| `schema.py`  | `Setting`, `Schema`, type parsers, validation.                      |
| `sources.py` | The five sources, flattening, env-name mapping.                      |
| `config.py`  | Resolution by priority, provenance, redaction, `dump`, `diff`.       |

```
src/config_layers/
    __init__.py   schema.py   sources.py   config.py
tests/
    test_schema.py   test_sources.py   test_config.py
```

## Tests

```bash
pytest
```

173 tests. The most useful one exists because the unit tests missed a real
bug: `EnvFile` returned raw `API_TOKEN` keys while the loader expected
`api.token`, so a `.env` file was silently ignored by the whole stack. Every
`EnvFile` unit test passed, because each only checked the raw output. The
integration tests now run a file through the loader and assert the value
arrives — including a quoted secret containing `#`.

## Known limitations

- **No reload.** Configuration is resolved once; watching a file for changes
  and re-resolving is not implemented.
- **No remote sources.** Consul, etcd, AWS Parameter Store and the like are not
  included — but each is a `Source` subclass.
- **JSON only for files.** YAML and TOML would need a dependency; `JsonFile` is
  a short class to copy.
- **The CLI parser is deliberately small.** No subcommands, no short flags, no
  repeated options, no `--` terminator. Use `argparse` for the interface and
  feed the result in as a `DictSource` if you need those.
- **Secrets are redacted in this library's own output only.** Nothing stops
  your code from logging `config["api.token"]`.
- **`Kind.PATH` does not touch the filesystem.** It is a string; existence and
  permissions are not checked.
- **Lists are lists of strings.** There is no typed element coercion.

## License

MIT — see [LICENSE](LICENSE).
