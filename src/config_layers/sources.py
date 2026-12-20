"""Where configuration values come from."""

from __future__ import annotations

import json
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .schema import Schema

_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


def flatten(data: Mapping, *, prefix: str = "", separator: str = ".") -> dict[str, Any]:
    """Flatten nested mappings into dotted keys.

    ``{"db": {"host": "x"}}`` becomes ``{"db.host": "x"}``, so a nested file
    and a flat environment variable name the same setting.
    """
    flat: dict[str, Any] = {}
    for key, value in data.items():
        path = f"{prefix}{separator}{key}" if prefix else str(key)
        if isinstance(value, Mapping) and value:
            flat.update(flatten(value, prefix=path, separator=separator))
        else:
            flat[path] = value
    return flat


def unflatten(data: Mapping[str, Any], *, separator: str = ".") -> dict[str, Any]:
    """The inverse of :func:`flatten`."""
    nested: dict[str, Any] = {}
    for key, value in data.items():
        parts = key.split(separator)
        cursor = nested
        for part in parts[:-1]:
            existing = cursor.get(part)
            if not isinstance(existing, dict):
                existing = {}
                cursor[part] = existing
            cursor = existing
        cursor[parts[-1]] = value
    return nested


class Source(ABC):
    """One layer of configuration."""

    #: Higher wins. Spelled out so the order is data, not a list position.
    priority: int = 0
    name: str = "source"

    @abstractmethod
    def load(self) -> dict[str, Any]:
        """The values this source provides, by dotted name."""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{type(self).__name__} {self.name!r} priority={self.priority}>"


@dataclass
class Defaults(Source):
    """The schema's own defaults: the bottom layer."""

    schema: Schema
    priority: int = 10
    name: str = "defaults"

    def load(self) -> dict[str, Any]:
        return {
            setting.name: setting.default
            for setting in self.schema
            if not setting.required
        }


@dataclass
class DictSource(Source):
    """Values supplied directly, for tests and embedding."""

    values: Mapping[str, Any] = field(default_factory=dict)
    priority: int = 20
    name: str = "dict"

    def load(self) -> dict[str, Any]:
        return flatten(self.values)


@dataclass
class JsonFile(Source):
    """A JSON configuration file, optionally absent."""

    path: str | Path
    priority: int = 30
    name: str = "json"
    required: bool = False

    def load(self) -> dict[str, Any]:
        path = Path(self.path)
        if not path.is_file():
            if self.required:
                raise FileNotFoundError(f"configuration file not found: {path}")
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            # Name the file: "line 12" alone is useless when five files load.
            raise ValueError(f"{path}: invalid JSON: {error}") from None
        if not isinstance(payload, Mapping):
            raise ValueError(f"{path}: top level must be an object")
        return flatten(payload)


@dataclass
class EnvFile(Source):
    """A ``.env`` file: ``KEY=value`` lines, ``#`` comments.

    Parsed rather than executed. A ``.env`` that can run shell commands is a
    configuration file that can own the machine.

    Given a ``schema``, ``KEY`` names are translated to setting names, so
    ``APP_API_TOKEN`` sets ``api.token``. Without one the raw keys are
    returned, which is only useful to a caller doing its own mapping.
    """

    path: str | Path
    priority: int = 40
    name: str = "envfile"
    required: bool = False
    prefix: str = ""
    schema: Schema | None = None

    def load(self) -> dict[str, Any]:
        path = Path(self.path)
        if not path.is_file():
            if self.required:
                raise FileNotFoundError(f"env file not found: {path}")
            return {}

        values: dict[str, Any] = {}
        for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            match = _ENV_LINE.match(line)
            if not match:
                raise ValueError(f"{path}:{number}: cannot parse {raw!r}")
            key, value = match.group(1), match.group(2).strip()

            # Strip one layer of matching quotes, and only then drop a trailing
            # comment, so a '#' inside a quoted value survives.
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            elif "#" in value:
                value = value.split("#", 1)[0].strip()

            if self.prefix and not key.startswith(self.prefix):
                continue
            values[key[len(self.prefix):] if self.prefix else key] = value

        if self.schema is None:
            return values

        wanted = self.schema.by_env_name()
        return {
            wanted[key].name if key in wanted else key: value
            for key, value in values.items()
        }

    def unknown_variables(self) -> list[str]:
        """Keys in the file that match no setting — usually a typo."""
        if self.schema is None:
            return []
        wanted = set(self.schema.by_env_name())
        source = EnvFile(
            self.path, prefix=self.prefix, required=self.required, schema=None
        ).load()
        return sorted(key for key in source if key not in wanted)


@dataclass
class Environment(Source):
    """Process environment variables, matched against the schema."""

    schema: Schema | None = None
    prefix: str = ""
    priority: int = 50
    name: str = "environment"
    environ: Mapping[str, str] | None = None

    def load(self) -> dict[str, Any]:
        source = os.environ if self.environ is None else self.environ
        if self.schema is None:
            return {
                key[len(self.prefix):].lower().replace("_", "."): value
                for key, value in source.items()
                if key.startswith(self.prefix)
            }

        # Matching known names avoids a stray PATH or HOME being read as
        # configuration, and makes a near-miss detectable.
        wanted = self.schema.by_env_name()
        found: dict[str, Any] = {}
        for env_name, setting in wanted.items():
            key = f"{self.prefix}{env_name}"
            if key in source:
                found[setting.name] = source[key]
        return found

    def unknown_variables(self) -> list[str]:
        """Prefixed variables that match no setting — usually a typo."""
        if self.schema is None or not self.prefix:
            return []
        source = os.environ if self.environ is None else self.environ
        wanted = {f"{self.prefix}{name}" for name in self.schema.by_env_name()}
        return sorted(k for k in source if k.startswith(self.prefix) and k not in wanted)


@dataclass
class CommandLine(Source):
    """Parsed command-line arguments: the top layer.

    Accepts ``--name value``, ``--name=value`` and ``--flag`` / ``--no-flag``.
    """

    argv: Sequence[str] = field(default_factory=list)
    schema: Schema | None = None
    priority: int = 60
    name: str = "cli"

    def load(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        index = 0
        argv = list(self.argv)

        while index < len(argv):
            token = argv[index]
            if not token.startswith("--"):
                index += 1
                continue

            body = token[2:]
            if "=" in body:
                key, value = body.split("=", 1)
                values[self._key(key)] = value
                index += 1
                continue

            if body.startswith("no-"):
                values[self._key(body[3:])] = "false"
                index += 1
                continue

            follows = argv[index + 1] if index + 1 < len(argv) else None
            if follows is not None and not follows.startswith("--"):
                values[self._key(body)] = follows
                index += 2
            else:
                # A bare --flag is a boolean set to true.
                values[self._key(body)] = "true"
                index += 1

        return values

    def _key(self, token: str) -> str:
        name = token.replace("-", "_")
        if self.schema is not None:
            # Prefer a declared name so --log-level maps to log.level when the
            # schema spells it that way.
            for setting in self.schema:
                if setting.name.replace(".", "_").replace("-", "_") == name:
                    return setting.name
        return name.replace("_", ".")
